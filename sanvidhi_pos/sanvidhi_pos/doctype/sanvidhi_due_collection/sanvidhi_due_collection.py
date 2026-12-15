# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class SanvidhiDueCollection(Document):
	"""Money collected later for invoices that were left unpaid. Written only by due_service."""

	def validate(self):
		if not self.flags.from_due_service:
			frappe.throw(_("Dues are collected on the Collect Dues page."), frappe.PermissionError)

	def on_trash(self):
		frappe.throw(_("A due collection is a record of money received and cannot be deleted. A manager can reverse it."))
