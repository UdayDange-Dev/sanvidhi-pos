# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Is money entered on a business site the same money the POS received? Nobody may guess.

The site is authoritative for what is open on an invoice. The POS subtracts what it received and has not posted. If
someone enters that money in ERPNext by hand, the site has already subtracted it, and subtracting it again would make
the customer owe too little.

review()  Compares, per invoice, what lowered the outstanding amount on the site with what the POS knows about:

    not identified = total - outstanding - posted by the POS - credit notes used - confirmed as separate

  When something is not identified while the POS still holds money it has not posted, the two may be the same. The
  invoice is then "Reconciliation Required": its due is unknown, nothing is collected for it and nothing is posted.

A manager decides, with a reason, and every decision is verified on the site and kept:

    Linked             this Payment Entry is that POS payment (posting_service.link_entry)
    Independent        this entry is other money; it lowers the due in addition to the POS payment
    Released           a linked Payment Entry no longer pays the invoice, or was linked by mistake
    Before Collection  written by the POS: the entry existed before it received its first money for the invoice

Amount, date and method help the manager to find an entry. They never prove anything, so they decide nothing here.
Corrections of the accounts themselves are made in the business's ERPNext.
"""

import frappe
from frappe import _
from frappe.utils import flt, getdate, now_datetime

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.integrations.site_registry import get_connection
from sanvidhi_pos.services import balance_service
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit, rollback
from sanvidhi_pos.utils.exceptions import InvalidStateError, RemoteNotFoundError, SanvidhiPOSError
from sanvidhi_pos.utils.idempotency import marker
from sanvidhi_pos.utils.permissions import MANAGE_ROLES, require_roles
from sanvidhi_pos.utils.validators import clean_text

CASE = balance_service.RECONCILIATION
DECISION = "Sanvidhi Payment Reconciliation Decision"
MAPPING = "Sanvidhi Customer Mapping"
REQUIRED, RECONCILED = "Reconciliation Required", "Reconciled"
TOLERANCE = 0.005
PAYMENT_ENTRY, JOURNAL_ENTRY = "Payment Entry", "Journal Entry"
REFERENCE = "Payment Entry Reference"
MAX_ENTRIES = 2000


# ------------------------------------------------------------------------------------ reading the site


def _chunks(names, size: int = 100):
	names = sorted(set(names))
	return (names[i:i + size] for i in range(0, len(names), size))


def read_credits(client, conn, invoices: list[str], operation: str = "Dues Lookup") -> dict[str, list[dict]]:
	"""{invoice: its submitted credit notes}"""
	out: dict[str, list[dict]] = {}
	for names in _chunks(invoices):
		for c in client.get_all_pages("Sales Invoice", fields=["name", "return_against", "grand_total", "rounded_total", "outstanding_amount"],
			filters=[["company", "=", conn.company], ["docstatus", "=", 1], ["is_return", "=", 1], ["return_against", "in", names]],
			order_by="name asc", operation=operation):
			out.setdefault(c["return_against"], []).append(c)
	return out


def _entries(client, conn, documents) -> dict[str, dict[str, dict]]:
	"""{invoice or credit note: {Payment Entry: what it pays of that document}}, submitted entries only."""
	out: dict[str, dict[str, dict]] = {}
	for names in _chunks(documents):
		rows = client.get_all_pages(PAYMENT_ENTRY, fields=["name", "posting_date", "mode_of_payment", "reference_no", "remarks", "payment_type", "party",
			f"`tab{REFERENCE}`.reference_name", f"`tab{REFERENCE}`.allocated_amount"],
			filters=[[PAYMENT_ENTRY, "company", "=", conn.company], [PAYMENT_ENTRY, "docstatus", "=", 1],
				[REFERENCE, "reference_doctype", "=", "Sales Invoice"], [REFERENCE, "reference_name", "in", names]],
			order_by=f"`tab{PAYMENT_ENTRY}`.name asc, `tab{REFERENCE}`.idx asc", max_rows=MAX_ENTRIES, operation="Payment Reconcile")
		if len(rows) >= MAX_ENTRIES:
			raise SanvidhiPOSError(_("Too many Payment Entries to compare on {0}. Collect for this customer in ERPNext.").format(conn.site_name))
		for r in rows:
			entry = out.setdefault(r["reference_name"], {}).setdefault(r["name"], {**r, "amount": 0.0})
			entry["amount"] = flt(entry["amount"] + abs(flt(r["allocated_amount"])), 3)
	return out


def _live_journals(client, conn, names) -> set[str]:
	live = set()
	for part in _chunks(names):
		live |= {r["name"] for r in client.get_all_pages(JOURNAL_ENTRY, fields=["name"], filters=[["company", "=", conn.company], ["docstatus", "=", 1], ["name", "in", part]],
			order_by="name asc", operation="Payment Reconcile")}
	return live


# ------------------------------------------------------------------------------------ comparing


def _decided(site: str, invoices: list[str]) -> dict[str, list[dict]]:
	out: dict[str, list[dict]] = {}
	if invoices:
		for d in frappe.db.sql("""select c.remote_invoice, d.action, d.amount, d.voucher_type, d.voucher, d.document
			from `tabSanvidhi Payment Reconciliation` c join `tabSanvidhi Payment Reconciliation Decision` d on d.parent = c.name
			where c.site_connection = %s and c.remote_invoice in %s and d.action in ('Independent', 'Before Collection')""", (site, tuple(invoices)), as_dict=True):
			out.setdefault(d.remote_invoice, []).append(d)
	return out


def review(client, conn, invoices: list[dict], credits: dict, ledger: dict) -> dict[str, dict]:
	"""Per invoice: what is due, what is not identified, and whether a person has to decide first.

	Payment Entries are read only for invoices whose outstanding amount is not explained by what the POS knows."""
	out, look = {}, set()
	decided = _decided(conn.name, [i["name"] for i in invoices])
	for inv in invoices:
		e, notes = ledger[inv["name"]], credits.get(inv["name"], [])
		total, outstanding = flt(inv.get("rounded_total") or inv.get("grand_total"), 3), flt(inv["outstanding_amount"], 3)
		used = sum(abs(flt(c.get("rounded_total") or c.get("grand_total"))) - abs(flt(c["outstanding_amount"])) for c in notes)
		r = out[inv["name"]] = frappe._dict(total=total, outstanding=outstanding, open_credit=flt(sum(abs(flt(c["outstanding_amount"])) for c in notes), 3),
			unposted=flt(e.at_sale + e.later - e.posted, 3), refund_unposted=flt(e.refunded - e.refund_posted, 3), rows=e.rows,
			external=flt(total - outstanding - e.posted - max(used - e.refund_posted, 0), 2), candidates=[], missing=[],
			credit_notes=[c["name"] for c in notes], decided=decided.get(inv["name"], []))
		if r.external > TOLERANCE or (r.external < -TOLERANCE and e.posted) or (e.refunded and used > TOLERANCE):
			look.add(inv["name"])
	live, journals = {}, set()
	if look:
		live = _entries(client, conn, look | {c for n in look for c in out[n].credit_notes})
		journals = _live_journals(client, conn, {d.voucher for n in look for d in out[n].decided if d.voucher_type == JOURNAL_ENTRY})
	for name, r in out.items():
		if name in look:
			_compare(name, r, live, journals)
		_judge(r)
	return out


def _compare(name: str, r, live: dict, journals: set) -> None:
	"""Match the entries found on the site with linked payments and earlier decisions."""
	linked: dict[tuple, float] = {}
	for p in r.rows:
		if p.posting_status == "Posted":
			key = (p.document, p.remote_payment_entry)
			linked[key] = flt(linked.get(key, 0) + flt(p.amount), 3)
			if p.remote_payment_entry not in live.get(p.document, {}):
				r.missing.append(p)
	confirmed, separate = 0.0, {}
	for d in r.decided:
		key = (d.document or name, d.voucher)
		if d.voucher_type == PAYMENT_ENTRY:
			separate[key] = flt(separate.get(key, 0) + flt(d.amount), 3)
		elif d.voucher_type != JOURNAL_ENTRY or d.voucher in journals:
			confirmed += flt(d.amount)
	open_refund = 0.0
	for document in (name, *r.credit_notes):
		for voucher, entry in live.get(document, {}).items():
			key = (document, voucher)
			room = max(entry["amount"] - linked.get(key, 0), 0)
			known = min(separate.get(key, 0), room)
			left = flt(room - known, 3)
			if document == name:
				confirmed += known
			else:
				open_refund += left
			if left > TOLERANCE:
				r.candidates.append({**entry, "voucher": voucher, "document": document, "left": left})
	r.external = flt(r.external + sum(flt(p.amount) for p in r.missing if p.kind != "refunded"), 3)
	r.confirmed, r.open_refund = flt(confirmed, 3), flt(open_refund, 3)


def _judge(r) -> None:
	r.unexplained = max(flt(r.external - flt(r.confirmed), 2), 0)
	r.open_refund = flt(r.open_refund)
	same, same_refund = min(r.unposted, r.unexplained), min(r.refund_unposted, r.open_refund)
	r.required = same > TOLERANCE or same_refund > TOLERANCE or bool(r.missing)
	base = flt(r.outstanding - r.open_credit - r.unposted + r.refund_unposted, 3)
	# the most the customer can owe, however the open question is answered
	most = base + max(same, 0) + sum(flt(p.amount) for p in r.missing if p.kind == "refunded")
	r.blocks = r.required and most > TOLERANCE
	r.due = 0.0 if r.required else max(base, 0.0)
	r.problem = None
	if r.missing:
		r.problem = _("Payment Entry {0} is linked to a POS payment but no longer pays this document on the site. A manager must review it.").format(
			", ".join(sorted({p.remote_payment_entry or "?" for p in r.missing})))
	elif r.required:
		r.problem = _("{0} was entered in ERPNext, and {1} received at the POS is not linked to it. It may be the same money. A manager must review it.").format(
			flt(r.unexplained if same > TOLERANCE else r.open_refund, 2), flt(r.unposted if same > TOLERANCE else r.refund_unposted, 2))


class PostingMustWait(SanvidhiPOSError):
	"""Another payment of the same invoice has no clear outcome yet."""


def check_before_posting(client, conn, invoice: dict, refund: bool, payment: str) -> None:
	"""Refuse to create a Payment Entry while the site shows money for this document that nobody has identified."""
	name = invoice["name"]
	original = invoice.get("return_against") if refund else name
	ledger = balance_service.ledger(conn.name, [original])
	if refund:
		r = frappe._dict(rows=ledger[original].rows, decided=_decided(conn.name, [original]).get(original, []), missing=[], candidates=[], credit_notes=[name], external=0)
		_compare(original, r, _entries(client, conn, [name]), set())
		unknown = [c["voucher"] for c in r.candidates]
	else:
		r = review(client, conn, [invoice], read_credits(client, conn, [name], "Payment Reconcile"), ledger)[name]
		unknown = ([c["voucher"] for c in r.candidates if c["document"] == name] or [name]) if r.unexplained > TOLERANCE else []
	if not unknown:
		return
	if any(p.payment != payment and p.document == name and p.posting_status in ("Posting", "Outcome Unknown") for p in ledger[original].rows):
		raise PostingMustWait(_("Another payment of {0} has no clear outcome yet. It is checked first.").format(name))
	raise SanvidhiPOSError(_("{0} on {1} has an entry the POS does not know ({2}). Review the payments of this invoice before anything is posted.").format(
		name, conn.site_name, ", ".join(unknown[:5])))


# ------------------------------------------------------------------------------------ cases


def _case(site: str, invoice: str, values: dict):
	name = frappe.db.get_value(CASE, {"site_connection": site, "remote_invoice": invoice}, "name", for_update=True)
	if name:
		doc = frappe.get_doc(CASE, name)
	else:
		doc = frappe.get_doc({"doctype": CASE, "site_connection": site, "remote_invoice": invoice, "status": RECONCILED, "detected_on": now_datetime(),
			"detected_by": frappe.session.user})
	doc.update(values)
	doc.flags.from_reconciliation = True
	return doc


def _store(doc) -> None:
	if doc.is_new():
		doc.insert(ignore_permissions=True)
	else:
		doc.save(ignore_permissions=True)


def record_cases(conn, reviews: dict, customer: str | None, remote_customer: str | None, currency: dict) -> None:
	"""Open a case for every invoice that needs a decision; close those whose figures agree again. Commits.

	The block itself comes from the figures, not from the case: if two people read the same invoice at the same
	moment, one of them writes the case and the other goes on."""
	commit()
	try:
		_record_cases(conn, reviews, customer, remote_customer, currency)
		commit()
	except (frappe.DuplicateEntryError, frappe.QueryDeadlockError):
		rollback()
		frappe.clear_last_message()


def _record_cases(conn, reviews: dict, customer: str | None, remote_customer: str | None, currency: dict) -> None:
	known = {c.remote_invoice: c for c in frappe.get_all(CASE, filters={"site_connection": conn.name, "remote_invoice": ["in", list(reviews) or [""]]},
		fields=["remote_invoice", "status", "site_outstanding", "unposted", "unexplained"])}
	for invoice, r in reviews.items():
		old = known.get(invoice)
		figures = (flt(r.outstanding, 3), flt(r.unposted + r.refund_unposted, 3), flt(r.unexplained + r.open_refund, 3))
		if r.required:
			if old and old.status == REQUIRED and (flt(old.site_outstanding, 3), flt(old.unposted, 3), flt(old.unexplained, 3)) == figures:
				continue
		elif not old or old.status != REQUIRED:
			continue
		doc = _case(conn.name, invoice, {"customer": customer, "customer_name": frappe.db.get_value("Customer", customer, "customer_name") if customer else None,
			"remote_customer": remote_customer, "source": ", ".join(dict.fromkeys(p.parent for p in r.rows))[:140], "currency": currency.get(invoice), "problem": r.problem,
			"invoice_total": r.total, "site_outstanding": figures[0], "unposted": figures[1], "unexplained": figures[2]})
		changed = (doc.status == REQUIRED) != bool(r.required)
		if changed:
			doc.status = REQUIRED if r.required else RECONCILED
			if r.required:
				doc.update({"detected_on": now_datetime(), "detected_by": frappe.session.user, "resolved_on": None, "resolved_by": None})
			else:
				doc.update({"resolved_on": now_datetime(), "resolved_by": frappe.session.user})
		_store(doc)
		if changed:
			log_operation("Reconciliation Required" if r.required else "Reconciliation Closed", "Info", site=conn.name,
				transaction=r.rows[0].parent if r.rows else None, message=f"{invoice}: outstanding {figures[0]}, not posted {figures[1]}, not identified {figures[2]}")


def record_decision(site: str, invoice: str, action: str, reason: str, *, amount: float, voucher_type: str | None = None, voucher: str | None = None,
	document: str | None = None, payment=None, outstanding: float | None = None, values: dict | None = None) -> None:
	"""Append one decision. Existing decisions are never changed."""
	doc = _case(site, invoice, values or {})
	doc.append("decisions", {"action": action, "amount": flt(amount, 3), "voucher_type": voucher_type, "voucher": voucher, "document": document or invoice,
		"payment": payment.name if payment else None, "payment_parent": payment.parent if payment else None, "site_outstanding": outstanding, "reason": reason,
		"decided_by": frappe.session.user, "decided_on": now_datetime()})
	_store(doc)
	log_operation(f"Payment {action}", "Info", site=site, transaction=payment.parent if payment else None,
		message=f"{invoice}: {voucher or '-'} {flt(amount, 3)}: {reason}")


def known_before(site: str, invoice: str, r, source: str, values: dict) -> None:
	"""The POS receives money for an invoice that others already paid in part, while it holds no unposted money for
	it. What is on the site now cannot be the new money, so it is remembered as separate."""
	values = {**values, "invoice_total": r.total, "site_outstanding": r.outstanding}
	reason = _("Was on the business site before {0} was recorded.").format(source)
	rest = r.unexplained
	for c in r.candidates:
		if c["document"] == invoice and rest > TOLERANCE:
			amount = min(c["left"], rest)
			record_decision(site, invoice, "Before Collection", reason, amount=amount, voucher_type=PAYMENT_ENTRY, voucher=c["voucher"], outstanding=r.outstanding, values=values)
			rest = flt(rest - amount, 3)
	if rest > TOLERANCE:
		record_decision(site, invoice, "Before Collection", reason, amount=rest, outstanding=r.outstanding, values=values)


# ------------------------------------------------------------------------------------ a manager's review


def _read(site: str, invoice: str):
	conn = get_connection(site, purpose="dues")
	client = SiteClient(conn)
	doc = _invoice(client, conn, invoice)
	if int(doc.get("is_return") or 0):
		doc = _invoice(client, conn, doc.get("return_against"))
	credits = read_credits(client, conn, [doc["name"]], "Payment Reconcile")
	commit()  # the POS records as they are now, not as they were before the site answered
	return conn, client, doc, review(client, conn, [doc], credits, balance_service.ledger(conn.name, [doc["name"]]))[doc["name"]]


def _invoice(client, conn, name: str) -> dict:
	name = clean_text(name, 140)
	if not name:
		raise SanvidhiPOSError(_("Choose an invoice."))
	try:
		doc = client.get_doc("Sales Invoice", name, operation="Payment Reconcile")
	except RemoteNotFoundError:
		doc = None
	if not doc or doc.get("company") != conn.company or int(doc.get("docstatus") or 0) != 1:
		raise SanvidhiPOSError(_("{0} is not a submitted invoice on {1}.").format(name, conn.site_name))
	return doc


def open_review(site: str, invoice: str) -> dict:
	"""Read one invoice from its site again and show everything needed to decide. Updates the case, nothing else."""
	require_roles(MANAGE_ROLES)
	conn, _client, doc, r = _read(site, invoice)
	name = doc["name"]
	customer = frappe.db.get_value(MAPPING, {"site_connection": conn.name, "remote_customer": doc.get("customer")}, "customer")
	record_cases(conn, {name: r}, customer, doc.get("customer"), {name: doc.get("currency")})
	case = frappe.db.get_value(CASE, {"site_connection": conn.name, "remote_invoice": name}, "name")
	modes = {a.mode_of_payment: a.remote_mode_of_payment for a in conn.payment_accounts}
	gone = {p.payment for p in r.missing}
	return {
		"site_connection": conn.name, "site_name": conn.site_name, "company": conn.company, "invoice": name, "currency": doc.get("currency"),
		"remote_customer": doc.get("customer"), "customer": customer, "posting_date": str(doc.get("posting_date") or ""),
		"total": r.total, "site_outstanding": r.outstanding, "open_credit": r.open_credit, "unposted": r.unposted, "refund_unposted": r.refund_unposted,
		"unexplained": r.unexplained, "open_refund": r.open_refund, "due": r.due, "required": r.required, "problem": r.problem, "not_an_entry": _rest(r, name),
		"payments": [{**{k: p.get(k) for k in ("payment", "parent", "parenttype", "document", "mode_of_payment", "amount", "reference_no", "posting_status",
			"remote_payment_entry")}, "recorded_on": str(p.recorded_on or ""), "refund": p.kind == "refunded", "missing": p.payment in gone} for p in r.rows],
		"candidates": [{"voucher": c["voucher"], "document": c["document"], "posting_date": str(c.get("posting_date") or ""), "mode_of_payment": c.get("mode_of_payment"),
			"reference_no": c.get("reference_no"), "payment_type": c.get("payment_type"), "amount": c["amount"], "left": c["left"],
			"signs": _signs(c, r.rows, modes)} for c in r.candidates],
		"decisions": frappe.get_all(DECISION, filters={"parent": case}, fields=["action", "amount", "voucher_type", "voucher", "payment_parent", "reason", "decided_by",
			"decided_on", "site_outstanding"], order_by="idx asc") if case else [],
	}


def _signs(entry: dict, rows: list, modes: dict) -> list[dict]:
	"""What an entry has in common with each POS payment that is not posted. Only `key` identifies a payment."""
	out = []
	text = f"{entry.get('remarks') or ''} {entry.get('reference_no') or ''}"
	for p in rows:
		if p.posting_status == "Posted" or p.document != entry["document"]:
			continue
		out.append({"payment": p.payment, "key": bool(p.idempotency_key) and marker(p.idempotency_key) in text, "source": p.parent in text,
			"reference": bool(p.reference_no) and (entry.get("reference_no") or "").strip().lower() == p.reference_no.strip().lower(),
			"method": entry.get("mode_of_payment") == modes.get(p.mode_of_payment, p.mode_of_payment), "amount": abs(entry["left"] - flt(p.amount)) < TOLERANCE,
			"date": bool(p.recorded_on and entry.get("posting_date")) and getdate(p.recorded_on) == getdate(entry["posting_date"])})
	return out


def _rest(r, name: str) -> float:
	"""The part of the difference that no Payment Entry explains, such as a Journal Entry."""
	return max(flt(r.unexplained - sum(c["left"] for c in r.candidates if c["document"] == name), 2), 0)


def confirm_independent(site: str, invoice: str, voucher_type: str, voucher: str, reason: str) -> None:
	"""A manager states that an entry on the site is not one of the POS payments. The entry is verified there."""
	require_roles(MANAGE_ROLES)
	reason, voucher = clean_text(reason, 500), clean_text(voucher, 140)
	if not reason:
		raise SanvidhiPOSError(_("Enter the reason."))
	if not voucher or voucher_type not in (PAYMENT_ENTRY, JOURNAL_ENTRY):
		raise SanvidhiPOSError(_("Choose the entry on the business site."))
	conn, client, doc, r = _read(site, invoice)
	name = doc["name"]
	if voucher_type == PAYMENT_ENTRY:
		found = next((c for c in r.candidates if c["voucher"] == voucher), None)
		if not found:
			raise InvalidStateError(_("{0} is not an open Payment Entry of invoice {1} on {2}.").format(voucher, name, conn.site_name))
		if any(s["key"] for s in _signs(found, r.rows, {})):
			raise InvalidStateError(_("{0} carries the key of a POS payment, so it is that payment. Link it instead.").format(voucher))
		amount, document = found["left"], found["document"]
	else:
		document = name
		before = sum(flt(d.amount) for d in r.decided if d.voucher == voucher)
		amount = min(flt(_journal_amount(client, conn, doc, voucher) - before, 3), _rest(r, name))
		if amount <= TOLERANCE:
			raise InvalidStateError(_("Journal Entry {0} does not explain an open difference of invoice {1}.").format(voucher, name))
	commit()
	frappe.db.get_value("Sanvidhi Site Connection", conn.name, "name", for_update=True)  # decisions of one site wait for each other
	if len(_decided(conn.name, [name]).get(name, [])) != len(r.decided):
		raise InvalidStateError(_("This invoice was just reviewed by someone else. Reload it."))
	record_decision(conn.name, name, "Independent", reason, amount=amount, voucher_type=voucher_type, voucher=voucher, document=document, outstanding=r.outstanding,
		values={"remote_customer": doc.get("customer"), "currency": doc.get("currency"), "invoice_total": r.total})
	commit()


def _journal_amount(client, conn, invoice: dict, voucher: str) -> float:
	"""What a Journal Entry pays of an invoice."""
	try:
		journal = client.get_doc(JOURNAL_ENTRY, voucher, operation="Payment Reconcile")
	except RemoteNotFoundError:
		journal = None
	if not journal or int(journal.get("docstatus") or 0) != 1 or journal.get("company") != conn.company:
		raise SanvidhiPOSError(_("{0} is not a submitted Journal Entry on {1}.").format(voucher, conn.site_name))
	return flt(sum(flt(a.get("credit_in_account_currency")) - flt(a.get("debit_in_account_currency")) for a in journal.get("accounts") or []
		if a.get("reference_type") == "Sales Invoice" and a.get("reference_name") == invoice["name"] and a.get("party") == invoice.get("customer")), 3)
