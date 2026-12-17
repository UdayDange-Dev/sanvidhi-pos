# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

LINKED = "Linked"


class SanvidhiCustomerMapping(Document):
	"""One local customer on one business site. Only a Linked mapping with a customer ID is ever used on an
	invoice. The other states (Creating, Outcome Unknown, Failed, Needs Verification) hold the slot while the
	POS finds out, so a second request cannot create the customer twice (unique customer + site)."""

	def validate(self):
		from sanvidhi_pos.utils.exceptions import MappingExistsError

		self.remote_customer = (self.remote_customer or "").strip() or None
		self.status = self.status or LINKED
		duplicate = frappe.db.get_value(
			self.doctype,
			{"customer": self.customer, "site_connection": self.site_connection, "name": ["!=", self.name]},
			"name",
		)
		if duplicate:
			frappe.throw(_("{0} already has a mapping for {1}: {2}").format(self.customer, self.site_connection, duplicate), MappingExistsError)
		if self.status == LINKED and not self.remote_customer:
			frappe.throw(_("A Linked mapping needs the customer ID on the business site."))

		changed = self.is_new() or self.has_value_changed("remote_customer") or self.has_value_changed("status")
		if self.status == LINKED and changed and not self.flags.remote_verified:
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
