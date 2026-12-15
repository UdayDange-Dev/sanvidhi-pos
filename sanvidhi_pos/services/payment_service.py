# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Payments received (and refunds paid out) at the counter.

A sale is confirmed only with its payments: for every business, what was received equals that business's
invoice. Each payment has two independent facts:

status          Pending   started, the money is not confirmed yet (the sale cannot be confirmed);
                Recorded  received at the counter;
                Settled   a manager verified that the money reached the business;
                Failed    the attempt failed, never counted.
posting_status  whether a Payment Entry exists on the business site. Nothing posts yet, so it is always
                "Not Posted", and it never changes `status`.

Cash received goes into the cashier's open counter session (see counter_service). No payment is split or
moved between businesses. Payments recorded before statuses existed keep "Recorded (Not Settled)".
"""

import frappe
from frappe import _
from frappe.utils import flt, getdate, now_datetime, today

from sanvidhi_pos.utils import payment_methods
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError
from sanvidhi_pos.utils.permissions import MANAGE_ROLES, require_roles
from sanvidhi_pos.utils.validators import clean_text

PAYMENT = "Sanvidhi POS Payment"
PENDING, RECORDED, SETTLED, FAILED = "Pending", "Recorded", "Settled", "Failed"
LEGACY_RECORDED = "Recorded (Not Settled)"
NOT_RECEIVED = (PENDING, FAILED)
NOT_POSTED = "Not Posted"
RECORDABLE_STATUSES = ("Pending", "Completed", "Partially Completed")
INVOICED_STATUSES = ("Completed", "Partially Completed")
TOLERANCE = 0.005
MAX_ROWS = 20


def status_label(status: str | None) -> str | None:
	"""The current name of a stored status."""
	return RECORDED if status == LEGACY_RECORDED else status


def is_received(row) -> bool:
	return row.get("status") not in NOT_RECEIVED


def is_locked(row) -> bool:
	return row.get("status") == SETTLED or row.get("posting_status") == "Posted"


def amounts_due(txn) -> dict[str, dict]:
	"""What each business's invoice (or, on a return, credit note) comes to, by site."""
	from sanvidhi_pos.integrations.site_registry import site_names_map
	from sanvidhi_pos.services import invoice_service

	batches = [b for b in invoice_service.batches_of(txn.name) if not txn.is_return or b.status == "Submitted"]
	names = site_names_map({b.site_connection for b in batches})
	return {b.site_connection: {
		"site_connection": b.site_connection,
		"site_name": names.get(b.site_connection, b.site_connection),
		"amount": abs(flt(b.rounded_total or b.grand_total, 2)),
		"currency": b.currency,
	} for b in batches}


def payment_rows(txn) -> list[dict]:
	"""Payments as the browser shows them."""
	fields = ("name", "mode_of_payment", "amount", "reference_no", "intended_site", "recorded_on", "counter_session", "is_cash",
		"settled_by", "settled_on", "settlement_reference")
	return [{**{k: p.get(k) for k in fields}, "status": status_label(p.status), "posting_status": p.posting_status or NOT_POSTED}
		for p in txn.get("payments") or []]


def summary_status(rows) -> str:
	received = [status_label(r.get("status")) for r in rows if is_received(r)]
	if not received:
		return "Not Recorded"
	settled = received.count(SETTLED)
	if not settled:
		return RECORDED
	return SETTLED if settled == len(received) else "Partly Settled"


# ------------------------------------------------------------------------------------ recording


def _parse(payments) -> list[dict]:
	if isinstance(payments, str):
		payments = frappe.parse_json(payments)
	if not isinstance(payments, list) or len(payments) > MAX_ROWS or not all(isinstance(p, dict) for p in payments):
		raise SanvidhiPOSError(_("Invalid payments."))
	return payments


def _drawer(txn) -> str | None:
	"""The drawer the money is in: a correction stays in the session that received it."""
	from sanvidhi_pos.services import counter_service

	if txn.status != "Pending":
		for row in txn.get("payments") or []:
			if row.counter_session and is_received(row):
				return counter_service.hold_open(row.counter_session)
	return counter_service.session_for_payment(txn)


def _refuse_locked(txn) -> None:
	from sanvidhi_pos.services import counter_service

	rows = txn.get("payments") or []
	if any(is_locked(r) for r in rows):
		raise InvalidStateError(_("A payment of {0} is already settled or posted to the business; its payments can no longer be replaced.").format(txn.name))
	if txn.status == "Pending":
		return  # not a sale yet: whatever was noted during an earlier review is replaced
	closed = {r.counter_session for r in rows if r.counter_session
		and frappe.db.get_value(counter_service.SESSION, r.counter_session, "status") == "Closed"}
	if closed:
		raise InvalidStateError(_("These payments are part of closed counter session {0}. A manager must record an adjustment instead.").format(", ".join(sorted(closed))))


def build_rows(txn, payments, *, final: bool) -> list[dict]:
	"""Validate the payments of a transaction and return its rows (nothing is saved).

	final: nothing may be pending, and every business of a sale is paid exactly. A refund may be less than
	the credit note, never more."""
	from sanvidhi_pos.services import counter_service

	payments = _parse(payments)
	_refuse_locked(txn)
	methods = {m["name"]: m for m in payment_methods.active()}
	due = amounts_due(txn)
	session = _drawer(txn) if payments else None
	currency = frappe.db.get_value(counter_service.SESSION, session, "currency") if session else None

	rows = []
	for p in payments:
		mode = clean_text(p.get("mode_of_payment"))
		method = methods.get(mode)
		if not method:
			raise SanvidhiPOSError(_("{0} is not a payment method of this POS.").format(mode or _("The payment method")))
		status = status_label(p.get("status") or RECORDED)
		if status not in (PENDING, RECORDED, FAILED):
			raise SanvidhiPOSError(_("A payment cannot be recorded as {0}.").format(status))
		received = status == RECORDED
		amount = flt(p.get("amount"), 2)
		if amount <= 0:
			raise SanvidhiPOSError(_("Payment amounts must be greater than zero."))
		site = clean_text(p.get("intended_site")) or (next(iter(due)) if len(due) == 1 else None)
		if not site:
			raise SanvidhiPOSError(_("Choose the business for every payment. A payment covering several businesses must be split."))
		if site not in due:
			raise SanvidhiPOSError(_("{0} has no invoice in this transaction.").format(site))
		reference = clean_text(p.get("reference_no"), 140) or None
		if received and method["require_reference"] and not reference:
			raise SanvidhiPOSError(_("Enter the transaction ID of the {0} payment.").format(mode))
		if received and method["is_cash"]:
			if not session and counter_service.terminal_requires_session(txn.terminal, txn.pos_profile):
				raise InvalidStateError(_("Open a counter session before recording cash on POS counter {0}.").format(txn.terminal or ""))
			if session and due[site]["currency"] and currency and due[site]["currency"] != currency:
				raise SanvidhiPOSError(_("This drawer holds {0}; the invoice is in {1}. Record it with a non-cash method.").format(currency, due[site]["currency"]))
		rows.append({
			"mode_of_payment": mode,
			"amount": amount,
			"reference_no": reference,
			"intended_site": site,
			"status": status,
			"posting_status": NOT_POSTED,
			"recorded_by": frappe.session.user,
			"recorded_on": now_datetime(),
			"counter_session": session if received else None,
			"is_cash": 1 if method["is_cash"] else 0,
		})

	if final:
		_check_totals(txn, rows, due)
	return rows


def _check_totals(txn, rows, due) -> None:
	if any(r["status"] == PENDING for r in rows):
		raise SanvidhiPOSError(_("A payment is still pending. Mark it received or failed first."))
	for site, d in due.items():
		paid = flt(sum(r["amount"] for r in rows if r["intended_site"] == site and is_received(r)), 2)
		if txn.is_return:
			if paid > d["amount"] + TOLERANCE:
				raise SanvidhiPOSError(_("Refunds for {0} cannot exceed its credit note ({1}).").format(d["site_name"], d["amount"]))
		elif abs(paid - d["amount"]) > TOLERANCE:
			raise SanvidhiPOSError(_("Payments for {0} come to {1}, but its invoice is {2}. They must be equal.").format(d["site_name"], paid, d["amount"]))


def apply_confirmed(txn, payments=None) -> None:
	"""Set the payments of a sale being confirmed; the caller saves them together with the confirmation.
	Without `payments`, the ones saved during the review are used."""
	if payments is None:
		payments = [{k: r.get(k) for k in ("mode_of_payment", "amount", "reference_no", "intended_site", "status")}
			for r in txn.get("payments") or []]
	rows = build_rows(txn, payments, final=True)
	txn.set("payments", rows)
	txn.payment_status = summary_status(rows)


def record_payments(txn, payments) -> list[dict]:
	"""Replace the payments of a transaction: saved during the review (may be incomplete), corrected after
	the sale (must add up again), or the refunds paid on a return."""
	if txn.is_return:
		if txn.status not in INVOICED_STATUSES:
			raise InvalidStateError(_("A refund can be recorded only after the credit notes were created ({0} is {1}).").format(txn.name, txn.status))
	elif txn.status not in RECORDABLE_STATUSES:
		raise InvalidStateError(_("Payments can be recorded only for a checkout under review or invoiced ({0} is {1}).").format(txn.name, txn.status))

	before = _describe(txn.get("payments") or [])
	rows = build_rows(txn, payments, final=txn.status != "Pending")
	txn.set("payments", rows)
	txn.payment_status = summary_status(rows)
	txn.flags.ignore_permissions = True
	txn.save()
	# The replaced rows stay readable in the operation log.
	log_operation("Payments Corrected" if before else "Payments Recorded", "Info", transaction=txn.name,
		message=f"{before} -> {_describe(rows)}" if before else _describe(rows))
	return rows


def _describe(rows) -> str:
	return "; ".join(f"{r.get('mode_of_payment')} {flt(r.get('amount'))} {status_label(r.get('status'))} [{r.get('intended_site') or '-'}]"
		+ (f" ref {r.get('reference_no')}" if r.get("reference_no") else "") for r in rows)


def duplicate_references(transaction: str, payments) -> list[dict]:
	"""Transaction IDs already used for the same method, here or on another transaction. A warning only:
	one transfer may legitimately pay two businesses."""
	cash = {m["name"] for m in payment_methods.active() if m["is_cash"]}
	seen, out = set(), []
	for p in _parse(payments):
		mode, ref = clean_text(p.get("mode_of_payment")), clean_text(p.get("reference_no"), 140)
		if not ref or mode in cash or p.get("status") == FAILED:
			continue
		if (mode, ref.lower()) in seen:
			out.append({"mode_of_payment": mode, "reference_no": ref, "transaction": transaction})
			continue
		seen.add((mode, ref.lower()))
		parents = frappe.get_all(PAYMENT, filters={"mode_of_payment": mode, "reference_no": ref, "parenttype": "Sanvidhi POS Transaction",
			"parent": ["!=", transaction], "status": ["!=", FAILED]}, pluck="parent", limit=20)
		out += [{"mode_of_payment": mode, "reference_no": ref, "transaction": parent} for parent in sorted(set(parents))]
	return out


# ------------------------------------------------------------------------------------ settlement


def settle(transaction: str, payment: str, reference: str | None = None, settled_on: str | None = None):
	"""A manager confirms that a recorded payment reached the business. Nothing is sent to any site.

	Cash: only once its counter session is closed (the drawer was counted) and reviewed by a manager.
	Other methods: the bank or settlement report reference is required."""
	from sanvidhi_pos.services import checkout_service, counter_service
	from sanvidhi_pos.utils.locks import transaction_guard

	require_roles(MANAGE_ROLES)
	with transaction_guard(transaction):
		txn = checkout_service._lock_txn(transaction)
		row = next((r for r in txn.payments if r.name == payment), None)
		if not row:
			raise SanvidhiPOSError(_("This payment does not exist any more. Reload the transaction."))
		if txn.status not in INVOICED_STATUSES:
			raise InvalidStateError(_("Transaction {0} is {1}; only payments of an invoiced transaction can be settled.").format(txn.name, txn.status))
		if status_label(row.status) != RECORDED:
			raise InvalidStateError(_("This payment is {0}; only a recorded payment can be settled.").format(row.status))
		if row.intended_site:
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
		txn.payment_status = summary_status(txn.payments)
		txn.flags.ignore_permissions = True
		txn.save()
		log_operation("Payment Settled", "Info", transaction=txn.name, site=row.intended_site or None,
			message=f"{row.mode_of_payment} {flt(row.amount)} ref {reference} on {day}")
		commit()
	return txn
