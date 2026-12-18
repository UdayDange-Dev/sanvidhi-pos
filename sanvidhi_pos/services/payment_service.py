# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Payments received (and refunds paid out) at the counter.

The cashier enters what the customer paid ("tenders": 300 cash, 200 UPI) and, if that is less than the invoices,
confirms the remaining due. The server shares the money between the businesses (allocation_service) and keeps one
row per tender and business; each row can become one Payment Entry. Due is what is left, never a payment.

status          Pending   started, the money is not confirmed yet (the sale cannot be confirmed);
                Recorded  received at the counter;
                Settled   a manager verified that the money reached the business;
                Failed    the attempt failed, never counted;
                Reversed  replaced by a manager's correction, kept for the record, never counted.
posting_status  whether a Payment Entry exists on the business site (posting_service). It never changes `status`.

Cash received goes into the cashier's open counter session (see counter_service), whatever business it is for.
Payments recorded before statuses existed keep "Recorded (Not Settled)".
"""

import uuid

import frappe
from frappe import _
from frappe.utils import flt, getdate, now_datetime, today

from sanvidhi_pos.services import allocation_service as alloc
from sanvidhi_pos.services import balance_service, posting_service
from sanvidhi_pos.utils import payment_methods
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError
from sanvidhi_pos.utils.permissions import MANAGE_ROLES, is_manager, require_roles
from sanvidhi_pos.utils.validators import clean_text

PAYMENT = "Sanvidhi POS Payment"
TXN = balance_service.TXN
DUE = balance_service.DUE
PENDING, RECORDED, SETTLED, FAILED, REVERSED = "Pending", "Recorded", "Settled", "Failed", "Reversed"
LEGACY_RECORDED = "Recorded (Not Settled)"
NOT_RECEIVED = (PENDING, FAILED, REVERSED)
NOT_POSTED = "Not Posted"
RECORDABLE_STATUSES = ("Pending", "Completed", "Partially Completed")
INVOICED_STATUSES = ("Completed", "Partially Completed")
TOLERANCE = 0.005
MAX_ROWS = 20
MAX_AMOUNT = 10**9


def status_label(status: str | None) -> str | None:
	"""The current name of a stored status."""
	return RECORDED if status == LEGACY_RECORDED else status


def is_received(row) -> bool:
	return row.get("status") not in NOT_RECEIVED


def is_final(row) -> bool:
	"""Settled, or a Payment Entry exists or may exist: the row can no longer be reversed here."""
	return is_received(row) and (row.get("status") == SETTLED or (row.get("posting_status") or NOT_POSTED) != NOT_POSTED or bool(row.get("posting_attempts")))


def refuse_final(row, name: str) -> None:
	if is_final(row):
		raise InvalidStateError(_("A payment of {0} is already settled or posted to the business; it can no longer be changed here.").format(name))


def mark_reversed(rows) -> None:
	for r in rows:
		if is_received(r):
			r.update({"status": REVERSED, "reversed_by": frappe.session.user, "reversed_on": now_datetime()})


def amounts_due(txn) -> dict[str, dict]:
	"""By site: the invoice to be paid or, on a return, the credit note and what may be paid back for it."""
	from sanvidhi_pos.integrations.site_registry import site_names_map
	from sanvidhi_pos.services import invoice_service

	if txn.is_return:
		rows = balance_service.refundable(txn)
		names = site_names_map(rows)
		return {site: {"site_connection": site, "site_name": names.get(site, site), "amount": r["refundable"], "credit": r["credit"],
			"refunded": r["refunded"], "currency": r["currency"]} for site, r in rows.items()}
	batches = invoice_service.batches_of(txn.name)
	names = site_names_map({b.site_connection for b in batches})
	return {b.site_connection: {
		"site_connection": b.site_connection,
		"site_name": names.get(b.site_connection, b.site_connection),
		"amount": balance_service.invoice_total(b),
		"currency": b.currency,
	} for b in batches}


def payment_rows(doc) -> list[dict]:
	"""Allocated payments as the browser shows them, one per tender, business and invoice."""
	fields = ("name", "mode_of_payment", "amount", "reference_no", "intended_site", "recorded_by", "recorded_on", "counter_session", "is_cash",
		"settled_by", "settled_on", "settlement_reference", "tender_no", "allocation_method", "outstanding_before", "outstanding_after",
		"remote_invoice", "reversed_by", "reversed_on", "posting_due", "remote_payment_entry", "posting_attempts", "posting_error", "posted_on",
		"posting_verified_on", "remote_outstanding_after")
	return [{**{k: p.get(k) for k in fields}, "status": status_label(p.status), "posting_status": p.posting_status or NOT_POSTED}
		for p in doc.get("payments") or []]


def tenders_of(rows) -> list[dict]:
	"""What the customer handed over: the rows of one tender added up again."""
	out: dict = {}
	for p in rows or []:
		if p.get("status") == REVERSED:
			continue
		key = p.get("tender_no") or p.get("name") or id(p)
		t = out.setdefault(key, {"mode_of_payment": p.get("mode_of_payment"), "reference_no": p.get("reference_no"), "is_cash": p.get("is_cash"),
			"status": status_label(p.get("status")), "amount": 0.0})
		t["amount"] = flt(t["amount"] + flt(p.get("amount")), 3)
	return list(out.values())


def summary_status(rows, due: float = 0) -> str:
	received = [status_label(r.get("status")) for r in rows if is_received(r)]
	if due > TOLERANCE:
		return "Partly Paid" if received else "Unpaid"
	if not received:
		return "Not Recorded"
	settled = received.count(SETTLED)
	if not settled:
		return RECORDED
	return SETTLED if settled == len(received) else "Partly Settled"


# ------------------------------------------------------------------------------------ reading what was entered


def parse(payments) -> list[dict]:
	if isinstance(payments, str):
		payments = frappe.parse_json(payments)
	if not isinstance(payments, list) or len(payments) > MAX_ROWS or not all(isinstance(p, dict) for p in payments):
		raise SanvidhiPOSError(_("Invalid payments."))
	return payments


def build_tenders(payments, first_no: int = 1) -> list[dict]:
	"""Validate what the cashier entered: method, amount, status, transaction ID."""
	methods = {m["name"]: m for m in payment_methods.active()}
	out = []
	for no, p in enumerate(parse(payments), start=first_no):
		mode = clean_text(p.get("mode_of_payment"))
		method = methods.get(mode)
		if not method:
			raise SanvidhiPOSError(_("{0} is not a payment method of this POS.").format(mode or _("The payment method")))
		status = status_label(p.get("status") or RECORDED)
		if status not in (PENDING, RECORDED, FAILED):
			raise SanvidhiPOSError(_("A payment cannot be recorded as {0}.").format(status))
		amount = alloc.to_decimal(p.get("amount"))
		if amount <= 0 or amount > MAX_AMOUNT:
			raise SanvidhiPOSError(_("Payment amounts must be greater than zero."))
		reference = clean_text(p.get("reference_no"), 140) or None
		if status == RECORDED and method["require_reference"] and not reference:
			raise SanvidhiPOSError(_("Enter the transaction ID of the {0} payment.").format(mode))
		out.append({"tender_no": no, "mode_of_payment": mode, "amount": amount, "reference_no": reference, "status": status,
			"is_cash": 1 if method["is_cash"] else 0, "site": clean_text(p.get("intended_site")) or None})
	return out


def _check_precision(tenders, digits: int) -> None:
	for t in tenders:
		if alloc.from_units(alloc.to_units(t["amount"], digits), digits) != t["amount"]:
			raise SanvidhiPOSError(_("{0} has more decimals than the currency allows.").format(t["amount"]))


def check_drawer(tenders, session: str | None, terminal: str | None, pos_profile: str | None, currency: str | None) -> None:
	from sanvidhi_pos.services import counter_service

	if not any(t["is_cash"] and t["status"] == RECORDED for t in tenders):
		return
	if not session and counter_service.terminal_requires_session(terminal, pos_profile):
		raise InvalidStateError(_("Open a counter session before recording cash on POS counter {0}.").format(terminal or ""))
	drawer = frappe.db.get_value(counter_service.SESSION, session, "currency") if session else None
	if drawer and currency and drawer != currency:
		raise SanvidhiPOSError(_("This drawer holds {0}; the invoice is in {1}. Record it with a non-cash method.").format(drawer, currency))


def row_of(tender: dict, site: str | None, session: str | None, post: bool) -> dict:
	"""A new payment row. Its key identifies the Payment Entry it may become; it never changes."""
	received = tender["status"] == RECORDED
	return {
		"tender_no": tender["tender_no"], "mode_of_payment": tender["mode_of_payment"], "amount": float(tender["amount"]),
		"reference_no": tender["reference_no"], "intended_site": site, "status": tender["status"], "is_cash": tender["is_cash"],
		"recorded_by": frappe.session.user, "recorded_on": now_datetime(), "counter_session": session if received else None,
		"posting_status": NOT_POSTED, "posting_due": 1 if received and post else 0,
		"allocation_method": alloc.METHOD if received and site else None,
		"idempotency_key": str(uuid.uuid4()) if received else None,
	}


# ------------------------------------------------------------------------------------ sharing


def share_sale(txn, payments, first_no: int = 1) -> dict:
	"""How the received tenders of a sale are shared between its invoices. Saves nothing."""
	due = amounts_due(txn)
	tenders = build_tenders(payments, first_no)
	received = [t for t in tenders if t["status"] == RECORDED]
	currencies = {d["currency"] for d in due.values() if d["currency"]}
	if len(currencies) > 1 and received:
		raise SanvidhiPOSError(_("These invoices are in different currencies ({0}), so one payment cannot be shared between them. Check out each business separately.").format(", ".join(sorted(currencies))))
	currency = next(iter(currencies), None)
	digits = alloc.digits_of(currency)
	_check_precision(tenders, digits)
	result = alloc.allocate(sum((t["amount"] for t in received), alloc.Decimal(0)), {s: d["amount"] for s, d in due.items()}, digits)
	got = {r["key"]: r["allocated"] for r in result["rows"]}
	return {"due": due, "tenders": tenders, "received": received, "currency": currency, "digits": digits, "result": result, "allocated": got}


def preview_sale(txn, payments) -> dict:
	s = share_sale(txn, payments)
	r = s["result"]
	return {
		"currency": s["currency"], "method": r["method"], "total": float(r["total_outstanding"]), "collected": float(r["collected"]),
		"excess": float(r["unallocated"]), "remaining_due": float(r["remaining_due"]), "needs_customer": bool(r["remaining_due"]) and not txn.customer,
		"pending": float(sum((t["amount"] for t in s["tenders"] if t["status"] == PENDING), alloc.Decimal(0))),
		"businesses": [{"site_connection": x["key"], "site_name": s["due"][x["key"]]["site_name"], "amount": float(x["outstanding"]),
			"allocated": float(x["allocated"]), "remaining": float(x["remaining"])} for x in r["rows"]],
	}


def _drawer(txn) -> str | None:
	"""The drawer the money is in: a correction stays in the session that received it."""
	from sanvidhi_pos.services import counter_service

	if txn.status != "Pending":
		for row in txn.get("payments") or []:
			if row.counter_session and is_received(row):
				return counter_service.hold_open(row.counter_session)
	return counter_service.session_for_payment(txn)


def build_rows(txn, payments, *, final: bool, due_amount=None) -> list[dict]:
	"""The new payment rows of a transaction (nothing is saved). final: nothing may be pending, and what was not
	paid must have been confirmed as due by the cashier."""
	first_no = max([int(r.get("tender_no") or 0) for r in txn.get("payments") or []] or [0]) + 1 if txn.status != "Pending" else 1
	session = _drawer(txn) if parse(payments) else None
	if txn.is_return:
		rows = _refund_rows(txn, payments, first_no, session)
	else:
		rows = _sale_rows(txn, payments, first_no, session, final, due_amount)
	if final and any(r["status"] == PENDING for r in rows):
		raise SanvidhiPOSError(_("A payment is still pending. Mark it received or failed first."))
	return rows


def _sale_rows(txn, payments, first_no: int, session: str | None, final: bool, due_amount) -> list[dict]:
	s = share_sale(txn, payments, first_no)
	result = s["result"]
	if result["unallocated"]:
		raise SanvidhiPOSError(_("The payments are {0} more than the invoices ({1}). Give the difference back as change and enter only what is kept.").format(
			result["unallocated"], result["total_outstanding"]))
	if final:
		_check_due(txn, result["remaining_due"], due_amount, s["digits"])
	check_drawer(s["tenders"], session, txn.terminal, txn.pos_profile, s["currency"])
	paid = {k: v for k, v in s["allocated"].items() if v}
	if final:
		posting_service.require_ready(paid, {t["mode_of_payment"] for t in s["received"]})
	posting = posting_service.posting_sites(paid) if final else set()
	parts = iter(alloc.split_tenders([t["amount"] for t in s["received"]], paid, s["digits"]))
	left = {site: alloc.to_decimal(d["amount"]) for site, d in s["due"].items()}
	rows = []
	for t in s["tenders"]:
		if t["status"] != RECORDED:
			rows.append(row_of(t, None, session, False))
			continue
		for site, amount in next(parts).items():
			rows.append({**row_of(t, site, session, site in posting), "amount": float(amount), "outstanding_before": float(left[site]),
				"outstanding_after": float(left[site] - amount)})
			left[site] -= amount
	return rows


def _check_due(txn, remaining, confirmed, digits: int) -> None:
	if not remaining:
		return
	if confirmed in (None, "") or alloc.to_units(confirmed, digits) != alloc.to_units(remaining, digits):
		raise SanvidhiPOSError(_("{0} of the invoices is not paid. Confirm it as due, or add the missing payment.").format(remaining))
	if not txn.customer:
		raise SanvidhiPOSError(_("Select a customer before leaving an amount due. A walk-in sale must be paid in full."))


def _refund_rows(txn, payments, first_no: int, session: str | None) -> list[dict]:
	"""Refunds are paid per business: each returns its own money, against its own credit note."""
	due = amounts_due(txn)
	tenders = build_tenders(payments, first_no)
	rows, totals = [], dict.fromkeys(due, alloc.Decimal(0))
	received = [t for t in tenders if t["status"] == RECORDED]
	for t in tenders:
		t["site"] = t["site"] or (next(iter(due)) if len(due) == 1 else None)
		if not t["site"]:
			raise SanvidhiPOSError(_("Choose the business for every refund."))
		if t["site"] not in due:
			raise SanvidhiPOSError(_("{0} has no credit note in this return.").format(t["site"]))
		_check_precision([t], alloc.digits_of(due[t["site"]]["currency"]))
		check_drawer([t], session, txn.terminal, txn.pos_profile, due[t["site"]]["currency"])
		if t["status"] == RECORDED:
			totals[t["site"]] += t["amount"]
	for site, total in totals.items():
		if total > alloc.to_decimal(due[site]["amount"]) + alloc.to_decimal(TOLERANCE):
			raise SanvidhiPOSError(_("At most {0} can be refunded for {1}: the credit note is {2}, and only money that was received and is no longer owed is paid back.").format(
				due[site]["amount"], due[site]["site_name"], due[site]["credit"]))
		if total:
			posting_service.require_ready([site], {t["mode_of_payment"] for t in received if t["site"] == site})
	posting = posting_service.posting_sites(due)
	notes = {site: r["credit_note"] for site, r in balance_service.refundable(txn).items()}
	for t in tenders:
		rows.append({**row_of(t, t["site"], session, t["site"] in posting), "remote_invoice": notes[t["site"]], "allocation_method": None})
	return rows


# ------------------------------------------------------------------------------------ saving


def apply_confirmed(txn, payments=None, due_amount=None) -> None:
	"""Set the payments of a sale being confirmed; the caller saves them together with the confirmation.
	Without `payments`, the ones saved during the review are used."""
	rows = build_rows(txn, tenders_of(txn.get("payments")) if payments is None else payments, final=True, due_amount=due_amount)
	txn.set("payments", rows)
	collected = flt(sum(r["amount"] for r in rows if is_received(r)), 3)
	txn.collected_amount = collected
	txn.due_amount = max(flt(sum(d["amount"] for d in amounts_due(txn).values()) - collected, 3), 0)
	txn.payment_status = summary_status(rows, txn.due_amount)


def record_payments(txn, payments, due_amount=None) -> list[dict]:
	"""Save the payments of a checkout under review (may be incomplete), correct those of a sale (managers; the old
	rows stay as Reversed), or record the refunds paid on a return."""
	if txn.is_return:
		if txn.status not in INVOICED_STATUSES:
			raise InvalidStateError(_("A refund can be recorded only after the credit notes were created ({0} is {1}).").format(txn.name, txn.status))
	elif txn.status not in RECORDABLE_STATUSES:
		raise InvalidStateError(_("Payments can be recorded only for a checkout under review or invoiced ({0} is {1}).").format(txn.name, txn.status))
	name = txn.name
	frappe.db.get_value(TXN, name, "name", for_update=True)
	txn = frappe.get_doc(TXN, name)  # as it is now, under the lock

	before = [r for r in txn.get("payments") or [] if is_received(r)]
	described = _describe(txn.get("payments") or [])
	if txn.status == "Pending":
		txn.set("payments", build_rows(txn, payments, final=False))
	else:
		_check_correction(txn, before)
		rows = build_rows(txn, payments, final=True, due_amount=due_amount)  # before reversing: it needs their drawer
		if not txn.is_return:
			_refuse_unclear(txn, before, rows)
		mark_reversed(before)
		for r in rows:
			txn.append("payments", r)
		if not txn.is_return:
			_stamp_invoices(txn)
			txn.collected_amount = flt(sum(flt(r.amount) for r in txn.payments if is_received(r)), 3)
	txn.payment_status = summary_status(txn.payments)
	txn.flags.ignore_permissions = True
	txn.save()
	if not txn.is_return and txn.status != "Pending":
		balance_service.refresh_due(txn.name)
	elif txn.is_return:
		balance_service.refresh_due(txn.return_against)
	new = [r for r in txn.payments if r.status != REVERSED]
	log_operation("Payments Corrected" if described else "Payments Recorded", "Info", transaction=txn.name,
		message=f"{described} -> {_describe(new)}" if described else _describe(new))
	if txn.status != "Pending":
		posting_service.enqueue(TXN, txn.name)
	return payment_rows(txn)


def _check_correction(txn, before) -> None:
	from sanvidhi_pos.services import counter_service

	if not before:
		return
	if not is_manager():
		frappe.throw(_("Only a POS Manager can correct payments that were already recorded."), frappe.PermissionError)
	for r in before:
		refuse_final(r, txn.name)
	closed = {r.counter_session for r in before if r.counter_session
		and frappe.db.get_value(counter_service.SESSION, r.counter_session, "status") == "Closed"}
	if closed:
		raise InvalidStateError(_("These payments are part of closed counter session {0}. A manager must record an adjustment instead.").format(", ".join(sorted(closed))))
	if txn.is_return:
		return
	if any(b["later"] for b in balance_service.sale_balances(txn)):
		raise InvalidStateError(_("Dues of {0} were collected later. Reverse that collection first.").format(txn.name))
	if frappe.db.exists(TXN, {"return_against": txn.name, "is_return": 1, "status": ["in", ["Pending", "Processing", *INVOICED_STATUSES]]}):
		raise InvalidStateError(_("{0} has a return, so its payments can no longer be corrected.").format(txn.name))


def _refuse_unclear(txn, before, rows) -> None:
	"""No more money for an invoice whose payments must be reconciled first. Lowering a wrong amount stays possible."""
	for b in balance_service.sale_balances(txn):
		if b["allocation_status"] != "Reconciliation Required":
			continue
		was, now = (sum(flt(r.get("amount")) for r in some if r.get("intended_site") == b["site_connection"] and r.get("status") == RECORDED) for some in (before, rows))
		if now > was:
			raise InvalidStateError(_("The payments of invoice {0} must be reconciled first (Invoice Recovery).").format(b["invoice"]))


def _stamp_invoices(txn) -> None:
	"""Link each received payment to its invoice once that exists. Until then it waits, visibly unallocated."""
	invoices = dict(frappe.get_all(balance_service.BATCH, filters={"transaction": txn.name, "status": "Submitted"}, fields=["site_connection", "remote_invoice"], as_list=True))
	for r in txn.payments:
		if is_received(r) and not r.remote_invoice and r.intended_site in invoices:
			r.remote_invoice = invoices[r.intended_site]


def after_invoicing(txn) -> None:
	"""Called when the result of the invoices is known; the caller saves."""
	_stamp_invoices(txn)
	rows = balance_service.sale_balances(txn)
	txn.collected_amount = flt(sum(flt(r.amount) for r in txn.payments if is_received(r)), 3)
	txn.due_amount = flt(sum(r["remaining"] for r in rows), 3) if len({r["currency"] for r in rows}) == 1 else 0
	txn.payment_status = summary_status(txn.payments, txn.due_amount)


def _describe(rows) -> str:
	return "; ".join(f"{r.get('mode_of_payment')} {flt(r.get('amount'))} {status_label(r.get('status'))} [{r.get('intended_site') or '-'}]"
		+ (f" ref {r.get('reference_no')}" if r.get("reference_no") else "") for r in rows if r.get("status") != REVERSED)


def duplicate_references(transaction: str | None, payments) -> list[dict]:
	"""Transaction IDs already used for the same method, here, on another transaction or a due collection.
	A warning only."""
	cash = {m["name"] for m in payment_methods.active() if m["is_cash"]}
	seen, out = set(), []
	for p in parse(payments):
		mode, ref = clean_text(p.get("mode_of_payment")), clean_text(p.get("reference_no"), 140)
		if not ref or mode in cash or p.get("status") == FAILED:
			continue
		if (mode, ref.lower()) in seen:
			out.append({"mode_of_payment": mode, "reference_no": ref, "transaction": transaction})
			continue
		seen.add((mode, ref.lower()))
		parents = frappe.get_all(PAYMENT, filters={"mode_of_payment": mode, "reference_no": ref, "parent": ["!=", transaction or ""],
			"status": ["not in", [FAILED, REVERSED]]}, pluck="parent", limit=20)
		out += [{"mode_of_payment": mode, "reference_no": ref, "transaction": parent} for parent in sorted(set(parents))]
	return out


# ------------------------------------------------------------------------------------ settlement


def settle(transaction: str, payment: str, reference: str | None = None, settled_on: str | None = None, parenttype: str = TXN):
	"""A manager confirms that a recorded payment reached the business. Nothing is sent to any site.

	Cash: only once its counter session is closed (the drawer was counted) and reviewed by a manager.
	Other methods: the bank or settlement report reference is required."""
	from sanvidhi_pos.services import checkout_service, counter_service
	from sanvidhi_pos.utils.locks import transaction_guard

	require_roles(MANAGE_ROLES)
	with transaction_guard(transaction):
		if parenttype not in (TXN, DUE):
			raise SanvidhiPOSError(_("Invalid payment."))
		frappe.db.get_value(parenttype, transaction, "name", for_update=True)
		txn = frappe.get_doc(parenttype, transaction)
		sale = parenttype == TXN
		row = next((r for r in txn.payments if r.name == payment), None)
		if not row:
			raise SanvidhiPOSError(_("This payment does not exist any more. Reload the transaction."))
		if sale and txn.status not in INVOICED_STATUSES:
			raise InvalidStateError(_("Transaction {0} is {1}; only payments of an invoiced transaction can be settled.").format(txn.name, txn.status))
		if status_label(row.status) != RECORDED:
			raise InvalidStateError(_("This payment is {0}; only a recorded payment can be settled.").format(row.status))
		if sale and row.intended_site:
			batch = checkout_service.invoice_service.batch_name(txn.name, row.intended_site)
			if frappe.db.get_value(checkout_service.BATCH, batch, "status") != "Submitted":
				raise InvalidStateError(_("{0} has not issued its invoice yet, so its payment cannot be settled.").format(row.intended_site))

		reference = clean_text(reference, 140) or None
		if row.is_cash:
			session = row.counter_session and frappe.db.get_value(counter_service.SESSION, row.counter_session,
				["status", "review_status"], as_dict=True)
			if not session or session.status != "Closed" or session.review_status != "Reviewed":
				raise InvalidStateError(_("Cash is settled after its counter session was closed with a count and reviewed by a manager ({0}).").format(
					row.counter_session or _("no counter session")))
			reference = reference or row.counter_session
		elif not reference:
			raise SanvidhiPOSError(_("Enter the bank or settlement report reference."))
		day = getdate(settled_on or today())
		if day > getdate(today()) or (row.recorded_on and day < getdate(row.recorded_on)):
			raise SanvidhiPOSError(_("The settlement date must be between the payment date and today."))

		row.status = SETTLED
		row.settled_by = frappe.session.user
		row.settled_on = day
		row.settlement_reference = reference
		if sale:
			txn.payment_status = summary_status(txn.payments, 0 if txn.is_return else flt(txn.due_amount))
		txn.flags.from_due_service = not sale
		txn.flags.ignore_permissions = True
		txn.save()
		log_operation("Payment Settled", "Info", transaction=txn.name, site=row.intended_site or None,
			message=f"{row.mode_of_payment} {flt(row.amount)} ref {reference} on {day}")
		commit()
	return txn
