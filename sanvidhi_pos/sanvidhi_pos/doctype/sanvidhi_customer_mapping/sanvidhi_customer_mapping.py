# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime


class SanvidhiCustomerMapping(Document):
	def validate(self):
		self.remote_customer = (self.remote_customer or "").strip()
		duplicate = frappe.db.get_value(
			self.doctype,
			{"customer": self.customer, "site_connection": self.site_connection, "name": ["!=", self.name]},
			"name",
		)
		if duplicate:
			frappe.throw(_("{0} already has a mapping for {1}: {2}").format(self.customer, self.site_connection, duplicate))

		if (self.is_new() or self.has_value_changed("remote_customer")) and not self.flags.remote_verified:
			self._verify_remote()

	def _verify_remote(self):
		"""A mapping typed in the form is checked against the business site before it is saved."""
		from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
		from sanvidhi_pos.integrations.site_registry import get_connection

		conn = get_connection(self.site_connection, purpose="customers")
		found = SiteClient(conn).get_list("Customer", fields=["name", "customer_name", "disabled"],
			filters={"name": self.remote_customer}, limit=1, operation="Customer Lookup")
		if not found or found[0].get("disabled"):
			frappe.throw(_("Customer {0} does not exist on {1} or is disabled.").format(self.remote_customer, conn.site_name))
		self.remote_customer_name = found[0].get("customer_name")
		self.verified_on = now_datetime()


def on_doctype_update():
	frappe.db.add_unique("Sanvidhi Customer Mapping", ["customer", "site_connection"], constraint_name="unique_customer_site")
