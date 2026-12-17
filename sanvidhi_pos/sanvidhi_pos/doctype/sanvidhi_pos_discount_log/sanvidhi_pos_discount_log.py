# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class SanvidhiPOSDiscountLog(Document):
	"""Written once by the server when a checkout is confirmed. Never edited or deleted."""

	def validate(self):
		if not self.is_new():
			frappe.throw(_("Discount records cannot be changed."), frappe.PermissionError)

	def on_trash(self):
		frappe.throw(_("Discount records cannot be deleted."), frappe.PermissionError)
