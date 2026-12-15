# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


def on_doctype_update():
	"""Composite indexes (applied by bench migrate; see docs/developer-guide.md#indexes)."""
	# Dashboard: invoices submitted today, by status.
	frappe.db.add_index("Sanvidhi Invoice Batch", ["status", "submitted_on"], "status_submitted_on_index")
	# Invoice Recovery and automatic retry: batches by status, most recently changed first.
	frappe.db.add_index("Sanvidhi Invoice Batch", ["status", "modified"], "status_modified_index")
	# Balances: the sale and the credit notes of an invoice.
	frappe.db.add_index("Sanvidhi Invoice Batch", ["site_connection", "remote_invoice"], "site_invoice_index")
	frappe.db.add_index("Sanvidhi Invoice Batch", ["site_connection", "return_against_invoice"], "site_return_index")


class SanvidhiInvoiceBatch(Document):
	"""One business site's invoice within one transaction. Written only by invoice_service."""

	def autoname(self):
		self.name = f"{self.transaction}-{self.site_connection}"

	def on_trash(self):
		if self.status == "Submitted":
			frappe.throw(_("An invoiced batch is a record of a legal invoice and cannot be deleted."))
