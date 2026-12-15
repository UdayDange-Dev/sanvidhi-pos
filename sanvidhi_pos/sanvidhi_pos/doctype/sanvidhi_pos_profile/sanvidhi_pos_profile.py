# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt


class SanvidhiPOSProfile(Document):
	def validate(self):
		sites = [row.site_connection for row in self.sites]
		if len(sites) != len(set(sites)):
			frappe.throw(_("Each business site can be listed only once."))
		users = [row.user for row in self.users]
		if len(users) != len(set(users)):
			frappe.throw(_("Each cashier can be listed only once."))
		if self.allow_discount:
			if not (0 < flt(self.max_discount_percentage) <= 100):
				frappe.throw(_("Set a maximum discount between 0 and 100%."))
		else:
			self.max_discount_percentage = 0
