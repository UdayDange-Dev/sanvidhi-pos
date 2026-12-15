# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""SSRF guard, credential protection, roles and API authorisation."""

import json

import frappe

from sanvidhi_pos.integrations.site_registry import SAFE_FIELDS, get_enabled_sites
from sanvidhi_pos.tests.utils import ASFSL, AUDITOR, CASHIER, NOBODY, OTHER_CASHIER, PROFILE, SanvidhiTestCase
from sanvidhi_pos.utils import validators
from sanvidhi_pos.utils.audit import sanitize_message
from sanvidhi_pos.utils.exceptions import UnsafeDestinationError


class TestURLValidation(SanvidhiTestCase):
	connect_sites = False

	def test_accepts_plain_https_host(self):
		self.assertEqual(validators.parse_base_url("https://ERP.Example.com/")[0], "https://erp.example.com")
		self.assertEqual(validators.parse_base_url("https://erp.example.com:8443")[0], "https://erp.example.com:8443")

	def test_rejects_smuggling_patterns(self):
		for url in (
			"ftp://erp.example.com",
			"https://user:pass@erp.example.com",
			"https://erp.example.com@169.254.169.254",
			"https://erp.example.com/api",
			"https://erp.example.com?x=1",
			"https://erp.example.com#frag",
			"https://erp example.com",
			"https://erp.example.com\\@evil.test",
			"https://",
			"",
			"javascript:alert(1)",
			"https://erp.example.com:99999",
		):
			with self.subTest(url=url), self.assertRaises(UnsafeDestinationError):
				validators.parse_base_url(url)

	def test_http_refused_unless_trusted_dev_host(self):
		with self.assertRaises(UnsafeDestinationError):
			validators.check_destination("http://erp.example.com")

	def test_private_and_reserved_addresses_blocked(self):
		for ip in ("127.0.0.1", "10.1.2.3", "192.168.1.5", "172.16.0.9", "169.254.169.254", "0.0.0.0", "::1", "fc00::1",
			"::ffff:127.0.0.1", "100.64.0.1"):
			with self.subTest(ip=ip):
				previous = validators._resolver
				validators._resolver = lambda host, port, *a, _ip=ip, **k: [(2, 1, 6, "", (_ip, port))]
				try:
					with self.assertRaises(UnsafeDestinationError):
						validators.check_destination("https://internal.example.test")
				finally:
					validators._resolver = previous

	def test_ip_literals_checked(self):
		previous = validators._resolver
		validators._resolver = lambda host, port, *a, **k: [(2, 1, 6, "", (host, port))]
		try:
			with self.assertRaises(UnsafeDestinationError):
				validators.check_destination("https://127.0.0.1")
		finally:
			validators._resolver = previous

	def test_unresolvable_host(self):
		import socket

		previous = validators._resolver

		def fail(*a, **k):
			raise socket.gaierror("nope")

		validators._resolver = fail
		try:
			with self.assertRaises(UnsafeDestinationError):
				validators.check_destination("https://nowhere.example.test")
		finally:
			validators._resolver = previous

	def test_trusted_host_skips_address_check_but_http_needs_flag(self):
		settings = frappe.get_single("Sanvidhi POS Settings")
		settings.append("trusted_hosts", {"host": "erp.lan.test"})
		settings.save(ignore_permissions=True)
		previous = validators._resolver
		validators._resolver = lambda host, port, *a, **k: [(2, 1, 6, "", ("10.0.0.2", port))]
		try:
			self.assertEqual(validators.check_destination("https://erp.lan.test"), "https://erp.lan.test")
			with self.assertRaises(UnsafeDestinationError):
				validators.check_destination("http://erp.lan.test")
		finally:
			validators._resolver = previous

	def test_trusted_host_entry_must_be_bare_hostname(self):
		settings = frappe.get_single("Sanvidhi POS Settings")
		settings.append("trusted_hosts", {"host": "https://erp.lan.test/"})
		with self.assertRaises(frappe.ValidationError):
			settings.save(ignore_permissions=True)

	def test_connection_with_private_url_cannot_be_saved(self):
		from sanvidhi_pos.tests.utils import make_connection

		previous = validators._resolver
		validators._resolver = lambda host, port, *a, **k: [(2, 1, 6, "", ("10.0.0.2", port))]
		try:
			with self.assertRaises(frappe.ValidationError):
				make_connection("PRIV", "Private", "private.example.test", self.asfsl)
		finally:
			validators._resolver = previous

	def test_dns_rebinding_caught_at_request_time(self):
		"""A host that was public at save time but resolves privately later is refused per request."""
		from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
		from sanvidhi_pos.utils.exceptions import RemoteConnectionError

		previous = validators._resolver
		validators._resolver = lambda host, port, *a, **k: [(2, 1, 6, "", ("127.0.0.1", port))]
		try:
			with self.assertRaises(RemoteConnectionError):
				SiteClient(ASFSL).call("frappe.auth.get_logged_user")
		finally:
			validators._resolver = previous
		self.assertEqual(self.net.requests, [])

	def test_input_validators(self):
		from sanvidhi_pos.utils.exceptions import SanvidhiPOSError

		for bad in (0, -1, "x", None, float("nan"), 10_000_000):
			with self.subTest(qty=bad), self.assertRaises(SanvidhiPOSError):
				validators.validate_qty(bad)
		for bad in (-1, 11, "x"):
			with self.subTest(pct=bad), self.assertRaises(SanvidhiPOSError):
				validators.validate_percentage(bad, maximum=10)
		with self.assertRaises(SanvidhiPOSError):
			validators.validate_site_code("bad code!")
		self.assertEqual(validators.validate_site_code(" asfsl "), "ASFSL")


class TestCredentialProtection(SanvidhiTestCase):
	def test_secrets_are_encrypted_at_rest(self):
		raw = frappe.db.get_value("Sanvidhi Site Connection", ASFSL, ["api_key", "api_secret"], as_dict=True)
		self.assertNotIn("asfsl-secret", json.dumps(raw))
		self.assertNotEqual(raw.api_secret, "asfsl-secret")
		self.assertEqual(frappe.get_doc("Sanvidhi Site Connection", ASFSL).get_password("api_secret"), "asfsl-secret")

	def test_safe_fields_never_include_credentials(self):
		self.assertFalse({"api_key", "api_secret"} & set(SAFE_FIELDS))
		payload = json.dumps(get_enabled_sites(), default=str)
		self.assertNotIn("asfsl-secret", payload)
		self.assertNotIn("api_secret", payload)

	def test_credentials_only_in_authorization_header(self):
		for req in self.net.requests:
			self.assertNotIn("asfsl-secret", req["url"])
			self.assertNotIn("asfsl-secret", req["data"] or "")

	def test_secrets_not_logged(self):
		logs = frappe.get_all("Sanvidhi Operation Log", fields=["message", "endpoint"], limit=500)
		blob = json.dumps(logs, default=str)
		for secret in ("asfsl-secret", "sai-secret", "asfsl-key:"):
			self.assertNotIn(secret, blob)

	def test_sanitize_message_redacts(self):
		text = sanitize_message("failed: Authorization: token abc:def api_secret=hunter2 <b>x</b>")
		self.assertNotIn("abc:def", text)
		self.assertNotIn("hunter2", text)
		self.assertNotIn("<b>", text)

	def test_credential_rotation_and_revocation(self):
		conn = frappe.get_doc("Sanvidhi Site Connection", ASFSL)
		conn.api_secret = "rotated-secret"
		conn.save(ignore_permissions=True)
		conn.reload()
		self.assertTrue(conn.credentials_rotated_on)
		self.assertEqual(conn.connection_status, "Not Tested")
		self.assertEqual(conn.get_password("api_secret"), "rotated-secret")

		conn.revoke_credentials()
		conn.reload()
		self.assertFalse(conn.enabled)
		self.assertFalse(conn.get_password("api_secret", raise_exception=False))

	def test_url_change_requires_retest(self):
		from sanvidhi_pos.integrations.site_registry import get_connection
		from sanvidhi_pos.utils.exceptions import SiteUnavailableError

		frappe.db.set_value("Sanvidhi Site Connection", ASFSL, "base_url", "https://other.example.test")
		with self.assertRaises(SiteUnavailableError):
			get_connection(ASFSL, purpose="invoice")


class TestRolesAndAPI(SanvidhiTestCase):
	def test_roles_exist(self):
		for role in ("Sanvidhi POS Administrator", "Sanvidhi POS Manager", "Sanvidhi POS Cashier", "Sanvidhi POS Auditor"):
			self.assertTrue(frappe.db.exists("Role", role))

	def test_cashier_cannot_read_site_connections(self):
		frappe.set_user(CASHIER)
		self.assertFalse(frappe.has_permission("Sanvidhi Site Connection", "read"))
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc("Sanvidhi Site Connection", ASFSL).check_permission("read")

	def test_service_doctypes_read_only_over_rest(self):
		"""No role may write transactions, batches or logs directly (only the services do)."""
		for user in (CASHIER, AUDITOR):
			frappe.set_user(user)
			for doctype in ("Sanvidhi POS Transaction", "Sanvidhi Invoice Batch", "Sanvidhi Operation Log"):
				for ptype in ("create", "write", "delete", "submit"):
					with self.subTest(user=user, doctype=doctype, ptype=ptype):
						self.assertFalse(frappe.has_permission(doctype, ptype))

	def test_api_role_checks(self):
		from sanvidhi_pos.api import checkout, connections, pos, transactions

		frappe.set_user(NOBODY)
		for fn, kwargs in (
			(pos.get_dashboard, {}),
			(pos.get_pos_context, {}),
			(checkout.save_cart, {"pos_profile": PROFILE, "items": "[]"}),
			(transactions.search_transactions, {}),
		):
			with self.subTest(fn=fn.__name__), self.assertRaises(frappe.PermissionError):
				fn(**kwargs)

		frappe.set_user(CASHIER)
		with self.assertRaises(frappe.PermissionError):
			connections.test_connection(ASFSL)
		with self.assertRaises(frappe.PermissionError):
			transactions.retry_failed("SPOS-NOPE")

	def test_auditor_reads_but_cannot_sell(self):
		from sanvidhi_pos.api import checkout, pos

		frappe.set_user(AUDITOR)
		data = pos.get_dashboard()
		self.assertEqual(data["scope"], "all")
		self.assertIn("transactions_today", data["local"])
		with self.assertRaises(frappe.PermissionError):
			checkout.save_cart(PROFILE, "[]")

	def test_cashier_sees_only_own_transactions(self):
		from sanvidhi_pos.api import checkout, transactions

		frappe.set_user(CASHIER)
		mine = checkout.save_cart(PROFILE, json.dumps([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}]))
		frappe.set_user(OTHER_CASHIER)
		with self.assertRaises(frappe.PermissionError):
			transactions.get_transaction(mine["name"])
		with self.assertRaises(frappe.PermissionError):
			checkout.prepare_checkout(mine["name"])
		self.assertNotIn(mine["name"], [r.name for r in transactions.search_transactions()["rows"]])
		frappe.set_user(AUDITOR)
		self.assertEqual(transactions.get_transaction(mine["name"])["doc"]["name"], mine["name"])

	def test_cashier_needs_profile_assignment(self):
		from sanvidhi_pos.api import checkout
		from sanvidhi_pos.tests.utils import make_profile

		make_profile("SPOS Other Counter", [ASFSL], [])
		frappe.set_user(CASHIER)
		with self.assertRaises(frappe.PermissionError):
			checkout.save_cart("SPOS Other Counter", "[]")

	def test_whitelisted_methods_restrict_http_verbs(self):
		from sanvidhi_pos.api import checkout, connections

		self.assertEqual(list(frappe.allowed_http_methods_for_whitelisted_func.get(checkout.confirm_checkout)), ["POST"])
		self.assertEqual(list(frappe.allowed_http_methods_for_whitelisted_func.get(connections.test_connection)), ["POST"])
