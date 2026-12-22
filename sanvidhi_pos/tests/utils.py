# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Shared fixtures: two fake business sites (ASFSL-T and SAI-T), a profile, a customer, test users.

Every test runs inside a transaction that is rolled back afterwards, so nothing it creates stays
in the development site's database. All remote calls go to `fake_site`, never to the network.
"""

import frappe
from frappe.tests import IntegrationTestCase

from sanvidhi_pos.integrations.connection_service import test_connection
from sanvidhi_pos.services.product_service import sync_site_products
from sanvidhi_pos.tests.fake_site import FakeSite, fake_network

ASFSL = "ASFSL-T"
SAI = "SAI-T"
ASFSL_HOST = "asfsl-erp.example.test"
SAI_HOST = "sai-erp.example.test"
PROFILE = "SPOS Test Counter"
CUSTOMER_NAME = "SPOS Test Customer"
CASHIER = "spos-cashier@example.test"
OTHER_CASHIER = "spos-cashier2@example.test"
AUDITOR = "spos-auditor@example.test"
MANAGER = "spos-manager@example.test"
NOBODY = "spos-nobody@example.test"
CASH = "SPOS Test Cash"
UPI = "SPOS Test UPI"
CARD = "SPOS Test Card"


class SanvidhiTestCase(IntegrationTestCase):
	"""Sets up the fake network and baseline records for each test, and rolls them back after."""

	connect_sites = True
	sync_products = True

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.clear_cache)
		frappe.flags.sanvidhi_pos_sync = True
		self.addCleanup(setattr, frappe.flags, "sanvidhi_pos_sync", False)

		ctx = fake_network()
		self.net = ctx.__enter__()
		self.addCleanup(ctx.__exit__, None, None, None)

		self.asfsl = self.net.add(FakeSite(ASFSL_HOST, company="Agri Smart Farm Test", api_key="asfsl-key", api_secret="asfsl-secret"))
		self.sai = self.net.add(FakeSite(SAI_HOST, company="SAI Test Traders", api_key="sai-key", api_secret="sai-secret"))
		# The same item code on both sites: two different products.
		self.asfsl.add_item("SEED-001", 100, stock=50, name="Tomato Seed", barcode="890000000001", extra_uoms={"Box": 10})
		self.asfsl.add_item("FERT-001", 250, stock=20, name="Organic Fertiliser")
		self.asfsl.add_item("SVC-001", 500, stock=0, name="Soil Test", is_stock_item=0)
		self.sai.add_item("SEED-001", 80, stock=30, name="Chilli Seed", barcode="890000000002")
		self.sai.add_item("TOOL-001", 1200, stock=5, name="Hand Sprayer")
		self.sai.add_item("NOPRICE-1", None, stock=5, name="Unpriced Item")
		self.asfsl.add_customer("Walk-in ASFSL")
		self.sai.add_customer("Walk-in SAI")
		self.asfsl.add_customer("CUST-ASF-01", CUSTOMER_NAME)
		self.sai.add_customer("CUST-SAI-01", CUSTOMER_NAME)

		settings = frappe.get_single("Sanvidhi POS Settings")
		settings.trusted_hosts = []
		settings.allow_insecure_http_for_trusted_hosts = 0
		settings.draft_expiry_minutes = 30
		settings.set("payment_methods", [])
		for mode, kind in (("Cash", "Cash"), (CASH, "Cash"), (UPI, "Phone"), (CARD, "Bank")):
			if not frappe.db.exists("Mode of Payment", mode):
				frappe.get_doc({"doctype": "Mode of Payment", "mode_of_payment": mode, "type": kind, "enabled": 1}).insert(ignore_permissions=True)
			settings.append("payment_methods", {"mode_of_payment": mode, "enabled": 1, "require_reference": 0})
		settings.save(ignore_permissions=True)

		self.customer = make_customer(CUSTOMER_NAME)
		self.conn_asfsl = make_connection(ASFSL, "ASFSL Test", ASFSL_HOST, self.asfsl)
		self.conn_sai = make_connection(SAI, "SAI Test", SAI_HOST, self.sai)
		if self.connect_sites:
			for site in (ASFSL, SAI):
				result = test_connection(site)
				assert result["ok"], result
			if self.sync_products:
				sync_site_products(ASFSL)
				sync_site_products(SAI)
		make_users()
		self.profile = make_profile(PROFILE, [ASFSL, SAI], [CASHIER, OTHER_CASHIER])

	# ------------------------------------------------------------------ helpers

	def map_customer(self):
		from sanvidhi_pos.services.customer_service import map_customer

		map_customer(self.customer, ASFSL, "CUST-ASF-01")
		map_customer(self.customer, SAI, "CUST-SAI-01")

	def cart(self, lines, customer=None, transaction=None):
		from sanvidhi_pos.services.cart_service import save_cart

		return save_cart(PROFILE, lines, customer=customer, transaction=transaction)

	def mixed_cart(self):
		"""Three ASFSL lines and two SAI lines, mapped customer."""
		self.map_customer()
		return self.cart([
			{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 2},
			{"site_connection": ASFSL, "item_code": "FERT-001", "qty": 1},
			{"site_connection": ASFSL, "item_code": "SVC-001", "qty": 1},
			{"site_connection": SAI, "item_code": "SEED-001", "qty": 3},
			{"site_connection": SAI, "item_code": "TOOL-001", "qty": 1},
		], customer=self.customer)

	def checkout(self, txn_name):
		from sanvidhi_pos.services import checkout_service

		preview = checkout_service.prepare(txn_name)
		assert preview["ready"], preview
		return confirm(txn_name, preview["preview_hash"], request_id=frappe.generate_hash(length=12))

	def txn(self, name):
		return frappe.get_doc("Sanvidhi POS Transaction", name)


def confirm(name: str, preview_hash: str, request_id: str | None = None, payments=None, due_amount=None) -> dict:
	"""Confirm a checkout. A sale without payments is paid in full by UPI, which leaves the drawer alone."""
	from sanvidhi_pos.services import checkout_service, payment_service

	txn = frappe.get_doc("Sanvidhi POS Transaction", name)
	if payments is None and not txn.is_return and not txn.payments and txn.status == "Pending":
		total = sum(d["amount"] for d in payment_service.amounts_due(txn).values())
		payments = [{"mode_of_payment": UPI, "amount": total}] if total else []
	return checkout_service.confirm(name, preview_hash, request_id, payments, due_amount)


def unused_name_word() -> str:
	"""A capitalised word that no customer on this site matches in a search.

	The development site holds real customers (imported from the businesses), so a search test that types a
	common name such as "Ravi" also finds them. A test that searches by name uses this word in its own records."""
	import random
	import string

	from sanvidhi_pos.services.customer_service import search_local_customers

	while True:
		word = "Zz" + "".join(random.choices(string.ascii_lowercase, k=8))
		if not search_local_customers(word, 1):
			return word.capitalize()


def unused_mobile() -> str:
	"""A valid Indian mobile number that no customer on this site has, whose first five digits no customer's
	number, name or e-mail contains either (so a partial-number search finds only the test's records)."""
	import random

	from sanvidhi_pos.services.customer_service import search_local_customers

	while True:
		mobile = random.choice("6789") + "".join(random.choices("0123456789", k=9))
		if not search_local_customers(mobile, 1) and not search_local_customers(mobile[:5], 1):
			return mobile


def make_customer(customer_name: str) -> str:
	existing = frappe.db.get_value("Customer", {"customer_name": customer_name})
	if existing:
		return existing
	group = frappe.db.get_value("Customer Group", {"is_group": 0}) or frappe.db.get_value("Customer Group", {})
	territory = frappe.db.get_value("Territory", {"is_group": 0}) or frappe.db.get_value("Territory", {})
	doc = frappe.get_doc({"doctype": "Customer", "customer_name": customer_name, "customer_type": "Individual",
		"customer_group": group, "territory": territory})
	doc.insert(ignore_permissions=True, ignore_mandatory=True)
	return doc.name


def make_connection(code, name, host, site: FakeSite, **overrides):
	values = {
		"doctype": "Sanvidhi Site Connection",
		"site_name": name,
		"site_code": code,
		"base_url": f"https://{host}",
		"api_key": site.api_key,
		"api_secret": site.api_secret,
		"company": site.company,
		"default_warehouse": site.warehouse,
		"selling_price_list": site.price_list,
		"walk_in_customer": next(c["name"] for c in site.tables["Customer"] if c["name"].startswith("Walk-in")),
		"customer_group": "Individual",
		"territory": "India",
		"enabled": 1,
		"update_stock": 1,
		"request_timeout": 10,
		"max_retry_attempts": 3,
		"enable_automatic_retry": 0,
		"product_sync_enabled": 1,
		"customer_sync_enabled": 1,
		"invoice_creation_enabled": 1,
		"allow_customer_creation": 1,
	}
	values.update(overrides)
	doc = frappe.get_doc(values)
	doc.insert(ignore_permissions=True)
	return doc


def make_users():
	for email, roles in (
		(CASHIER, ["Sanvidhi POS Cashier"]),
		(OTHER_CASHIER, ["Sanvidhi POS Cashier"]),
		(AUDITOR, ["Sanvidhi POS Auditor"]),
		(MANAGER, ["Sanvidhi POS Manager"]),
		(NOBODY, []),
	):
		if frappe.db.exists("User", email):
			continue
		user = frappe.get_doc({"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0,
			"user_type": "System User", "roles": [{"role": r} for r in roles]})
		user.flags.no_welcome_mail = True
		user.insert(ignore_permissions=True)


def make_profile(name, sites, users, **overrides):
	doc = frappe.get_doc({
		"doctype": "Sanvidhi POS Profile",
		"profile_name": name,
		"enabled": 1,
		"allow_discount": 1,
		"max_discount_percentage": 10,
		"allow_returns": 1,
		"sites": [{"site_connection": s} for s in sites],
		"users": [{"user": u} for u in users],
		**overrides,
	})
	doc.insert(ignore_permissions=True)
	return doc
