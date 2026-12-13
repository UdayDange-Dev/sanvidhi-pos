# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class SanvidhiInvoiceBatch(Document):
	"""One business site's invoice within one transaction. Written only by invoice_service."""

	def autoname(self):
		self.name = f"{self.transaction}-{self.site_connection}"

	def on_trash(self):
		if self.status == "Submitted":
			frappe.throw(_("An invoiced batch is a record of a legal invoice and cannot be deleted."))
