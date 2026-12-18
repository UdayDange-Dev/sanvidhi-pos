# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""What was received, refunded, credited and is still owed per invoice, from the POS's own records.

The business site is authoritative for an invoice's outstanding amount. The POS adds what the site cannot know:
payments and refunds recorded here that have no Payment Entry there yet.

    due = outstanding on the site + open credit notes (negative) - received, not posted + refunded, not posted

No network access in this module.
"""

import frappe
from frappe.utils import flt

TXN = "Sanvidhi POS Transaction"
BATCH = "Sanvidhi Invoice Batch"
PAYMENT = "Sanvidhi POS Payment"
DUE = "Sanvidhi Due Collection"
RECONCILIATION = "Sanvidhi Payment Reconciliation"
NOT_COUNTED = ("Pending", "Failed", "Reversed")


def invoice_total(batch) -> float:
	return abs(flt(batch.rounded_total or batch.grand_total, 3))


def ledger(site: str, invoices: list[str]) -> dict[str, dict]:
	"""{invoice: received_at_sale / received_later / refunded, how much of it has a Payment Entry, and the payment rows}."""
	out = {name: frappe._dict(at_sale=0.0, later=0.0, refunded=0.0, posted=0.0, refund_posted=0.0, rows=[]) for name in invoices}
	if not invoices:
		return out
	# A payment recorded before businesses were mandatory belongs to the only business of its sale.
	mine = """(p.intended_site = b.site_connection or (ifnull(p.intended_site, '') = '' and
		(select count(*) from `tabSanvidhi Invoice Batch` o where o.transaction = b.transaction and o.status != 'Discarded') = 1))"""
	fields = """p.name as payment, p.parent, p.parenttype, p.mode_of_payment, p.amount, p.reference_no, p.recorded_on, p.status, p.posting_status,
		p.posting_due, p.posted_on, p.remote_payment_entry, p.idempotency_key"""
	rows = frappe.db.sql(f"""
		select b.remote_invoice as invoice, b.remote_invoice as document, 'at_sale' as kind, {fields}
		from `tabSanvidhi Invoice Batch` b join `tabSanvidhi POS Payment` p on p.parent = b.transaction and p.parenttype = %(txn)s
		where b.site_connection = %(site)s and b.batch_type = 'Sale' and b.status = 'Submitted' and b.remote_invoice in %(invoices)s
			and {mine} and p.status not in %(skip)s
		union all
		select b.return_against_invoice, b.remote_invoice, 'refunded', {fields}
		from `tabSanvidhi Invoice Batch` b join `tabSanvidhi POS Payment` p on p.parent = b.transaction and p.parenttype = %(txn)s
		where b.site_connection = %(site)s and b.batch_type = 'Return' and b.status = 'Submitted' and b.return_against_invoice in %(invoices)s
			and {mine} and p.status not in %(skip)s
		union all
		select p.remote_invoice, p.remote_invoice, 'later', {fields}
		from `tabSanvidhi POS Payment` p
		where p.parenttype = %(due)s and p.intended_site = %(site)s and p.remote_invoice in %(invoices)s and p.status not in %(skip)s
		""", {"txn": TXN, "due": DUE, "site": site, "invoices": tuple(invoices), "skip": NOT_COUNTED}, as_dict=True)  # nosemgrep
	for r in rows:
		entry = out[r.invoice]
		entry.rows.append(r)
		entry[r.kind] = flt(entry[r.kind] + flt(r.amount), 3)
		if r.posting_status == "Posted":
			key = "refund_posted" if r.kind == "refunded" else "posted"
			entry[key] = flt(entry[key] + flt(r.amount), 3)
	return out


def credited(site: str, invoice: str) -> float:
	"""Credit notes the POS issued against an invoice."""
	return flt(sum(invoice_total(b) for b in frappe.get_all(BATCH, filters={"site_connection": site, "batch_type": "Return",
		"status": "Submitted", "return_against_invoice": invoice}, fields=["rounded_total", "grand_total"])), 3)


def allocation_status(batch_status: str, rows: list) -> str | None:
	"""Where the money shared to one business stands. Derived, never stored."""
	rows = [r for r in rows if r.status not in NOT_COUNTED]
	if not rows:
		return None
	if batch_status != "Submitted":
		return "Recovery Required" if batch_status == "Failed" else "Pending"
	if any(r.posting_status in ("Failed", "Outcome Unknown", "Verification Failed") for r in rows):
		return "Recovery Required"
	if all(r.status == "Settled" for r in rows):
		return "Reconciled"
	posted = [r for r in rows if r.posting_due and r.posting_status == "Posted"]
	marked = [r for r in rows if r.posting_due]
	if marked and len(posted) < len(marked):
		return "Partially Completed" if posted else "Pending"
	return "Confirmed"


def sale_balances(txn) -> list[dict]:
	"""Per business of a sale: invoice, collected, credited, refunded and remaining due."""
	from sanvidhi_pos.integrations.site_registry import site_names_map

	batches = frappe.get_all(BATCH, filters={"transaction": txn.name, "status": ["!=", "Discarded"]},
		fields=["site_connection", "status", "remote_invoice", "currency", "rounded_total", "grand_total"], order_by="creation asc")
	names = site_names_map({b.site_connection for b in batches})
	unclear = set(frappe.get_all(RECONCILIATION, filters={"status": "Reconciliation Required",
		"remote_invoice": ["in", [b.remote_invoice for b in batches if b.remote_invoice] or [""]]}, fields=["site_connection", "remote_invoice"], as_list=True))
	out = []
	for b in batches:
		invoiced = b.status == "Submitted" and bool(b.remote_invoice)
		total = invoice_total(b)
		row = {"site_connection": b.site_connection, "site_name": names.get(b.site_connection, b.site_connection), "status": b.status,
			"invoice": b.remote_invoice if invoiced else None, "currency": b.currency, "total": total, "invoiced": invoiced,
			"later": 0.0, "credited": 0.0, "refunded": 0.0}
		if invoiced:
			e = ledger(b.site_connection, [b.remote_invoice])[b.remote_invoice]
			row.update(at_sale=e.at_sale, later=e.later, refunded=e.refunded, credited=credited(b.site_connection, b.remote_invoice))
		else:  # received for an invoice that does not exist yet
			row["at_sale"] = flt(sum(flt(p.amount) for p in txn.get("payments") or []
				if p.intended_site == b.site_connection and p.status not in NOT_COUNTED), 3)
		row["allocation_status"] = allocation_status(b.status, [p for p in txn.get("payments") or [] if p.intended_site == b.site_connection])
		if (b.site_connection, b.remote_invoice) in unclear:
			row["allocation_status"] = "Reconciliation Required"
		row["collected"] = flt(row["at_sale"] + row["later"], 3)
		row["remaining"] = max(flt(total - row["credited"] - row["collected"] + row["refunded"], 3), 0)
		out.append(row)
	return out


def refundable(ret) -> dict[str, dict]:
	"""Per business of a return: its credit note and the most that may be paid back for it.

	Only money that was received and is no longer needed for the invoice is paid back:
	received - refunds of other returns - (invoice - all credit notes), at most this credit note."""
	out = {}
	batches = frappe.get_all(BATCH, filters={"transaction": ret.name, "status": "Submitted", "batch_type": "Return"},
		fields=["site_connection", "remote_invoice", "return_against_invoice", "currency", "rounded_total", "grand_total"], order_by="creation asc")
	for b in batches:
		original = frappe.db.get_value(BATCH, {"site_connection": b.site_connection, "batch_type": "Sale", "status": "Submitted",
			"remote_invoice": b.return_against_invoice}, ["rounded_total", "grand_total"], as_dict=True)
		e = ledger(b.site_connection, [b.return_against_invoice])[b.return_against_invoice]
		own = flt(sum(flt(p.amount) for p in ret.get("payments") or [] if p.intended_site == b.site_connection and p.status not in NOT_COUNTED), 3)
		payable = max(flt((invoice_total(original) if original else 0) - credited(b.site_connection, b.return_against_invoice), 3), 0)
		free = flt(e.at_sale + e.later - (e.refunded - own) - payable, 3)
		out[b.site_connection] = {"credit_note": b.remote_invoice, "credit": invoice_total(b), "currency": b.currency,
			"refundable": max(min(free, invoice_total(b)), 0), "refunded": own}
	return out


def refresh_due(transaction: str) -> None:
	"""Update what a sale shows as collected, due and paid. Derived figures only."""
	from sanvidhi_pos.services import payment_service

	txn = frappe.get_doc(TXN, transaction)
	if txn.is_return or txn.status not in payment_service.INVOICED_STATUSES:
		return
	rows = sale_balances(txn)
	due = flt(sum(r["remaining"] for r in rows), 3) if len({r["currency"] for r in rows}) == 1 else 0
	frappe.db.set_value(TXN, txn.name, {"due_amount": due, "payment_status": payment_service.summary_status(txn.payments, due)}, update_modified=True)


def sales_of(site: str, invoices: list[str]) -> list[str]:
	"""The POS sales behind these invoices."""
	if not invoices:
		return []
	return sorted(set(frappe.get_all(BATCH, filters={"site_connection": site, "batch_type": "Sale", "remote_invoice": ["in", invoices]}, pluck="transaction")))


def waiting_to_post(site: str, invoice: str) -> bool:
	"""A payment of this invoice still has to reach the business site (posting is on for it)."""
	sales = sales_of(site, [invoice])
	common = {"posting_due": 1, "posting_status": ["!=", "Posted"], "status": ["not in", NOT_COUNTED], "intended_site": site}
	return bool(frappe.db.exists(PAYMENT, {**common, "parenttype": DUE, "remote_invoice": invoice})
		or (sales and frappe.db.exists(PAYMENT, {**common, "parenttype": TXN, "parent": ["in", sales]})))
