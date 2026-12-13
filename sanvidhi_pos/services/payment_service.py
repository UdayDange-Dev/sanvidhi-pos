# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Payments: recorded, never settled.

How money is collected for each business and settled between companies has not been approved.
Until it is, this module only *records* what the cashier received. It does not:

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


class SettlementProvider:
	"""Interface for an approved settlement method (not implemented by design)."""

	name = "abstract"

	def settle(self, transaction, payments) -> None:
		raise NotImplementedError(
			"Payment settlement between businesses has not been approved. See docs/architecture.md, section 7."
		)


SETTLEMENT_PROVIDERS: dict[str, SettlementProvider] = {}


def record_payments(txn, payments: list[dict]) -> list[dict]:
	"""Replace the recorded payments of a transaction. Informational only."""
	if txn.is_return:
		raise SanvidhiPOSError(_("Refunds are not recorded in Sanvidhi POS until a settlement method is approved."))
	if txn.status not in RECORDABLE_STATUSES:
		raise InvalidStateError(_("Payments can be recorded only for a checkout under review or invoiced ({0} is {1}).").format(txn.name, txn.status))
	if isinstance(payments, str):
		payments = frappe.parse_json(payments)
	if not isinstance(payments, list) or len(payments) > 20:
		raise SanvidhiPOSError(_("Invalid payments."))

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
		rows.append({
			"mode_of_payment": mode,
			"amount": amount,
			"reference_no": clean_text(p.get("reference_no"), 140) or None,
			"intended_site": site,
			"status": RECORDED,
			"recorded_by": frappe.session.user,
			"recorded_on": now_datetime(),
		})

	txn.set("payments", rows)
	txn.payment_status = RECORDED if rows else "Not Recorded"
	txn.flags.ignore_permissions = True
	txn.save()
	return rows
