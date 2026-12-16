# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class SanvidhiPaymentReconciliation(Document):
	"""One invoice whose payments on the site and in the POS had to be compared. Written only by reconciliation_service."""

	def validate(self):
		if not self.flags.from_reconciliation:
			frappe.throw(_("Payments are reconciled with Review Payments on Collect Dues or Invoice Recovery."), frappe.PermissionError)

	def on_trash(self):
		frappe.throw(_("A reconciliation is an audit record and cannot be deleted."))


def on_doctype_update():
	"""Composite index (applied by bench migrate; see docs/developer-guide.md#indexes)."""
	frappe.db.add_index("Sanvidhi Payment Reconciliation", ["status", "modified"], "status_modified_index")
