# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from sanvidhi_pos.utils.idempotency import new_transaction_uuid


def on_doctype_update():
	"""Composite indexes (applied by bench migrate; see docs/developer-guide.md#indexes)."""
	# Dashboard: transactions confirmed today, by status.
	frappe.db.add_index("Sanvidhi POS Transaction", ["status", "confirmed_on"], "status_confirmed_on_index")
	# Invoice Recovery, stuck-checkout and stale-preview jobs: transactions by status, by last change.
	frappe.db.add_index("Sanvidhi POS Transaction", ["status", "modified"], "status_modified_index")
	# A cashier's held carts.
	frappe.db.add_index("Sanvidhi POS Transaction", ["cashier", "status"], "cashier_status_index")


class SanvidhiPOSTransaction(Document):
	"""One checkout (sale or return). Changed only through sanvidhi_pos.services."""

	def before_insert(self):
		if not self.transaction_uuid:
			self.transaction_uuid = new_transaction_uuid()
		self.naming_series = "SPOS-RET-.YYYY.-" if self.is_return else "SPOS-.YYYY.-"

	def validate(self):
		if self.is_return and not self.return_against:
			frappe.throw(_("A return must reference the original transaction."))

	def on_trash(self):
		if self.status != "Draft" or frappe.db.exists("Sanvidhi Invoice Batch", {"transaction": self.name}):
			frappe.throw(_("Only a draft cart that never reached checkout can be deleted."))

	def get_receipt_data(self) -> dict:
		"""Used by the "Sanvidhi POS Receipt" print format."""
		from sanvidhi_pos.services.receipt_service import get_receipt

		return get_receipt(self)
