# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Site connection test: success, bad credentials, disabled, timeout, bad configuration, permissions."""

import frappe

from sanvidhi_pos.integrations.connection_service import test_connection
from sanvidhi_pos.integrations.site_registry import get_connection
from sanvidhi_pos.tests.utils import ASFSL, SAI, SanvidhiTestCase
from sanvidhi_pos.utils.exceptions import SiteUnavailableError


def _check(result, key):
	return next((c for c in result["checks"] if c["key"] == key), None)


class TestConnections(SanvidhiTestCase):
	connect_sites = False

	def test_successful_connection(self):
		result = test_connection(ASFSL)
		self.assertTrue(result["ok"], result)
		conn = frappe.get_doc("Sanvidhi Site Connection", ASFSL)
		self.assertEqual(conn.connection_status, "Connected")
		self.assertEqual(conn.verified_host, "asfsl-erp.example.test")
		self.assertEqual(conn.currency, "INR")
		self.assertTrue(conn.last_connection_test)
		for key in ("transport", "auth", "api", "company", "read_permissions", "warehouse", "price_list", "walk_in"):
			self.assertTrue(_check(result, key)["ok"], key)

	def test_creates_nothing_on_the_site(self):
		test_connection(ASFSL)
		writes = [c for c in self.asfsl.calls if c[0] in ("frappe.client.insert", "frappe.client.submit", "frappe.client.delete")]
		self.assertEqual(writes, [])
		self.assertEqual(self.asfsl.invoices(), [])

	def test_invalid_credentials(self):
		self.asfsl.api_secret = "changed-on-the-site"
		result = test_connection(ASFSL)
		self.assertFalse(result["ok"])
		self.assertEqual(frappe.db.get_value("Sanvidhi Site Connection", ASFSL, "connection_status"), "Failed")
		self.assertIn("rejected", _check(result, "stopped")["message"])

	def test_timeout(self):
		self.asfsl.fail("frappe.auth.get_logged_user", "timeout")
		result = test_connection(ASFSL)
		self.assertFalse(result["ok"])
		self.assertIn("No response", _check(result, "stopped")["message"])

	def test_unreachable(self):
		self.asfsl.down = True
		result = test_connection(ASFSL)
		self.assertFalse(result["ok"])

	def test_wrong_company_and_warehouse(self):
		frappe.db.set_value("Sanvidhi Site Connection", ASFSL, "company", "No Such Company")
		result = test_connection(ASFSL)
		self.assertFalse(result["ok"])
		self.assertFalse(_check(result, "company")["ok"])

		frappe.db.set_value("Sanvidhi Site Connection", ASFSL, {"company": self.asfsl.company, "default_warehouse": "Nowhere"})
		result = test_connection(ASFSL)
		self.assertFalse(_check(result, "warehouse")["ok"])

	def test_missing_read_permission(self):
		self.asfsl.denied_doctypes.add("Bin")
		result = test_connection(ASFSL)
		self.assertFalse(result["ok"])
		self.assertIn("Bin", _check(result, "read_permissions")["message"])

	def test_missing_draft_delete_permission(self):
		"""Unconfirmed POS drafts are deleted on the business site, so the integration user needs delete."""
		self.asfsl.tables["Sales Invoice"].append({"name": "SINV-EXISTING", "company": self.asfsl.company, "docstatus": 1})
		self.assertTrue(test_connection(ASFSL)["ok"])
		self.asfsl.invoice_permissions["delete"] = 0
		result = test_connection(ASFSL)
		self.assertFalse(result["ok"])
		self.assertIn("delete", _check(result, "invoice_permissions")["message"])

	def test_administrator_account_warns(self):
		self.asfsl.user = "Administrator"
		result = test_connection(ASFSL)
		self.assertTrue(result["ok"])
		self.assertTrue(_check(result, "least_privilege")["warning"])

	def test_disabled_and_untested_sites_refused_for_invoices(self):
		with self.assertRaises(SiteUnavailableError):
			get_connection(ASFSL, purpose="invoice")  # never tested
		test_connection(ASFSL)
		get_connection(ASFSL, purpose="invoice")
		frappe.db.set_value("Sanvidhi Site Connection", ASFSL, "enabled", 0)
		with self.assertRaises(SiteUnavailableError):
			get_connection(ASFSL)
		frappe.db.set_value("Sanvidhi Site Connection", SAI, "invoice_creation_enabled", 0)
		test_connection(SAI)
		with self.assertRaises(SiteUnavailableError):
			get_connection(SAI, purpose="invoice")

	def test_operation_log_written(self):
		test_connection(ASFSL)
		self.assertTrue(frappe.db.exists("Sanvidhi Operation Log", {"operation": "Connection Test", "site_connection": ASFSL}))

	def test_settings_change_resets_status(self):
		test_connection(ASFSL)
		conn = frappe.get_doc("Sanvidhi Site Connection", ASFSL)
		conn.company = "Another Company"
		conn.save(ignore_permissions=True)
		self.assertEqual(conn.connection_status, "Not Tested")
