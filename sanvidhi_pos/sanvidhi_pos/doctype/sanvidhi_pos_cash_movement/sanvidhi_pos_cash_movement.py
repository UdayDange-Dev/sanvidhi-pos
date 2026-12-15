# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""One physical cash movement in a counter drawer (Cash In, Cash Out or a manager's Adjustment).

Created and submitted in one step by `sanvidhi_pos.services.counter_service`. Submitted movements
cannot be edited, cancelled or deleted: a mistake is corrected by another (Adjustment) movement.
"""

import frappe
from frappe import _
from frappe.model.document import Document


class SanvidhiPOSCashMovement(Document):
	def validate(self):
		if not self.flags.from_counter_service:
			frappe.throw(_("Cash movements are recorded from the POS Counter or POS Counter Management page."), frappe.PermissionError)

	def before_cancel(self):
		frappe.throw(_("A cash movement cannot be cancelled. Record an adjustment instead."))

	def on_trash(self):
		frappe.throw(_("Cash movements cannot be deleted."))
