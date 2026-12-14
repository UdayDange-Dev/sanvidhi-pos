# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""A cashier's session on one terminal: opening float, then closing count.

Open = draft (docstatus 0), Closed = submitted (docstatus 1). Every change goes through
`sanvidhi_pos.services.counter_service`; once closed the summary is frozen by Frappe's submit
rules. Only the review fields and post-closing adjustment totals (allow on submit) change later.
"""

import frappe
from frappe import _
from frappe.model.document import Document


class SanvidhiPOSCounterSession(Document):
	def validate(self):
		if not self.flags.from_counter_service:
			frappe.throw(_("Counter sessions are opened and closed from the POS Counter or POS Counter Management page."), frappe.PermissionError)

	def before_submit(self):
		if self.status != "Closed":
			frappe.throw(_("A counter session is submitted only when it is closed."))

	def before_update_after_submit(self):
		if not self.flags.from_counter_service:
			frappe.throw(_("A closed counter session cannot be edited. Record an adjustment instead."), frappe.PermissionError)

	def before_cancel(self):
		frappe.throw(_("A closed counter session cannot be cancelled. Record an adjustment instead."))

	def on_trash(self):
		frappe.throw(_("Counter sessions cannot be deleted."))
