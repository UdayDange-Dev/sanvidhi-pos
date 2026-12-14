# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Payments: recorded, never settled.

How money is collected for each business and settled between companies has not been approved.
Until it is, this module only *records* what the cashier received (or, on a return, paid back), and
which counter drawer the cash went into or came out of (see counter_service). It does not:

- create Payment Entries or POS payments on any business site;
- allocate money between businesses;
- mark any invoice as paid.

Business-site invoices therefore remain outstanding on their own sites.

A future, approved method implements `SettlementProvider` and is registered in
`SETTLEMENT_PROVIDERS`. Nothing calls `settle` today.
"""

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError
from sanvidhi_pos.utils.validators import clean_text

RECORDED = "Recorded (Not Settled)"
RECORDABLE_STATUSES = ("Pending", "Processing", "Completed", "Partially Completed")
REFUNDABLE_STATUSES = ("Completed", "Partially Completed")


class SettlementProvider:
	"""Interface for an approved settlement method (not implemented by design)."""

	name = "abstract"

	def settle(self, transaction, payments) -> None:
		raise NotImplementedError(
			"Payment settlement between businesses has not been approved. See docs/architecture.md, section 7."
		)


SETTLEMENT_PROVIDERS: dict[str, SettlementProvider] = {}


def record_payments(txn, payments: list[dict]) -> list[dict]:
	"""Replace the recorded payments (or, on a return, refunds paid out) of a transaction. Informational only.

	Each row stores whether it is drawer cash (Mode of Payment type Cash) and the counter session whose
	drawer it went into. Rows already counted in a closed session cannot be replaced.
	"""
	from sanvidhi_pos.services import counter_service

	if txn.is_return:
		if txn.status not in REFUNDABLE_STATUSES:
			raise InvalidStateError(_("A refund can be recorded only after the credit notes were created ({0} is {1}).").format(txn.name, txn.status))
	elif txn.status not in RECORDABLE_STATUSES:
		raise InvalidStateError(_("Payments can be recorded only for a checkout under review or invoiced ({0} is {1}).").format(txn.name, txn.status))
	if isinstance(payments, str):
		payments = frappe.parse_json(payments)
	if not isinstance(payments, list) or len(payments) > 20:
		raise SanvidhiPOSError(_("Invalid payments."))

	closed = {row.counter_session for row in txn.get("payments") or [] if row.counter_session
		and frappe.db.get_value(counter_service.SESSION, row.counter_session, "status") == "Closed"}
	if closed:
		raise InvalidStateError(_("These payments are part of closed counter session {0}. A manager must record an adjustment instead.").format(", ".join(sorted(closed))))

	session = counter_service.session_for_payment(txn)
	session_currency = frappe.db.get_value(counter_service.SESSION, session, "currency") if session else None

	allowed_sites = {row.site_connection for row in txn.items}
	rows = []
	for p in payments:
		mode = clean_text(p.get("mode_of_payment"))
		if not frappe.db.exists("Mode of Payment", {"name": mode, "enabled": 1}):
			raise SanvidhiPOSError(_("Mode of payment {0} does not exist or is disabled.").format(mode))
		amount = flt(p.get("amount"))
		if amount <= 0:
			raise SanvidhiPOSError(_("Payment amounts must be greater than zero."))
		site = clean_text(p.get("intended_site")) or None
		if site and site not in allowed_sites:
			raise SanvidhiPOSError(_("{0} is not part of this transaction.").format(site))
		is_cash = counter_service.is_cash_mode(mode)
		if is_cash and not session and counter_service.terminal_requires_session(txn.terminal, txn.pos_profile):
			raise InvalidStateError(_("Open a counter session before recording cash on POS counter {0}.").format(txn.terminal or ""))
		if is_cash and session and txn.currency and session_currency and txn.currency != session_currency:
			raise SanvidhiPOSError(_("This drawer holds {0}; the transaction is in {1}. Record it with a non-cash mode.").format(session_currency, txn.currency))
		rows.append({
			"mode_of_payment": mode,
			"amount": amount,
			"reference_no": clean_text(p.get("reference_no"), 140) or None,
			"intended_site": site,
			"status": RECORDED,
			"recorded_by": frappe.session.user,
			"recorded_on": now_datetime(),
			"counter_session": session,
			"is_cash": 1 if is_cash else 0,
		})

	if txn.is_return:
		limit = abs(flt(txn.invoice_total))
		if sum(r["amount"] for r in rows) > limit + 0.005:
			raise SanvidhiPOSError(_("Refunds cannot exceed the credit note total ({0}).").format(limit))

	txn.set("payments", rows)
	txn.payment_status = RECORDED if rows else "Not Recorded"
	txn.flags.ignore_permissions = True
	txn.save()
	return rows
