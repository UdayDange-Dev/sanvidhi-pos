# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


def on_doctype_update():
	"""Composite index (applied by bench migrate; see docs/developer-guide.md#indexes)."""
	# Scheduler and Invoice Recovery: payments waiting for, or failed at, posting.
	frappe.db.add_index("Sanvidhi POS Payment", ["posting_status", "posting_due"], "posting_index")


class SanvidhiPOSPayment(Document):
	pass
