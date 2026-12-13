# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""The unified cart: multi-site lines, quantities, validation, untrusted input, customers."""

import frappe

from sanvidhi_pos.services import cart_service, customer_service
from sanvidhi_pos.tests.utils import ASFSL, PROFILE, SAI, SanvidhiTestCase
from sanvidhi_pos.utils.exceptions import CustomerMappingRequired, SanvidhiPOSError


class TestCart(SanvidhiTestCase):
	def test_multi_site_cart_keeps_identity(self):
		txn = self.mixed_cart()
		self.assertEqual(txn.status, "Draft")
		self.assertEqual(txn.sites_involved, f"{ASFSL}, {SAI}")
		seeds = {r.site_connection: r for r in txn.items if r.item_code == "SEED-001"}
		self.assertEqual(seeds[ASFSL].company, self.asfsl.company)
		self.assertEqual(seeds[SAI].company, self.sai.company)
		self.assertEqual(seeds[ASFSL].warehouse, self.asfsl.warehouse)
		self.assertEqual(seeds[SAI].estimated_rate, 80)

	def test_browser_prices_are_ignored(self):
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1, "estimated_rate": 1, "rate": 1,
			"company": "Evil", "warehouse": "Evil"}])
		row = txn.items[0]
		self.assertEqual((row.estimated_rate, row.company, row.warehouse), (100, self.asfsl.company, self.asfsl.warehouse))

	def test_quantity_changes_and_merging(self):
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1},
			{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 2}])
		self.assertEqual(len(txn.items), 1)
		self.assertEqual(txn.items[0].qty, 3)
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 5}], transaction=txn.name)
		self.assertEqual(txn.total_qty, 5)
		self.assertEqual(txn.estimated_total, 500)

	def test_uom_conversion(self):
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1, "uom": "Box"}])
		self.assertEqual((txn.items[0].conversion_factor, txn.items[0].estimated_rate), (10, 1000))
		with self.assertRaises(SanvidhiPOSError):
			self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1, "uom": "Kg"}])

	def test_invalid_lines(self):
		for line in (
			{"site_connection": ASFSL, "item_code": "NOPE", "qty": 1},
			{"site_connection": "OTHER", "item_code": "SEED-001", "qty": 1},
			{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 0},
			{"site_connection": ASFSL, "item_code": "SEED-001", "qty": -3},
			{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1, "discount_percentage": 50},
		):
			with self.subTest(line=line), self.assertRaises(SanvidhiPOSError):
				self.cart([line])
		with self.assertRaises(SanvidhiPOSError):
			self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}] * 201)

	def test_discount_within_profile_limit(self):
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1, "discount_percentage": 10}])
		self.assertEqual(txn.estimated_total, 90)
		frappe.db.set_value("Sanvidhi POS Profile", PROFILE, "allow_discount", 0)
		frappe.clear_document_cache("Sanvidhi POS Profile", PROFILE)
		with self.assertRaises(SanvidhiPOSError):
			self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1, "discount_percentage": 5}])

	def test_disabled_site_refused(self):
		frappe.db.set_value("Sanvidhi Site Connection", SAI, "enabled", 0)
		with self.assertRaises(SanvidhiPOSError):
			self.cart([{"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}])

	def test_edit_only_while_draft(self):
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}])
		frappe.db.set_value("Sanvidhi POS Transaction", txn.name, "status", "Completed")
		with self.assertRaises(SanvidhiPOSError):
			self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 2}], transaction=txn.name)

	def test_hold_restore_and_discard(self):
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}])
		self.assertIn(txn.name, [h.name for h in cart_service.held_carts(PROFILE)])
		self.assertEqual(cart_service.cart_payload(frappe.get_doc("Sanvidhi POS Transaction", txn.name))["items"][0]["qty"], 1)
		cart_service.discard_cart(txn.name)
		self.assertFalse(frappe.db.exists("Sanvidhi POS Transaction", txn.name))


class TestCustomers(SanvidhiTestCase):
	def test_mapping_is_per_site_and_verified(self):
		customer_service.map_customer(self.customer, ASFSL, "CUST-ASF-01")
		rows = {r["site_connection"]: r for r in customer_service.get_mappings(self.customer, [ASFSL, SAI])}
		self.assertTrue(rows[ASFSL]["mapped"])
		self.assertFalse(rows[SAI]["mapped"])
		with self.assertRaises(SanvidhiPOSError):
			customer_service.map_customer(self.customer, SAI, "DOES-NOT-EXIST")

	def test_mapping_not_silently_replaced(self):
		customer_service.map_customer(self.customer, ASFSL, "CUST-ASF-01")
		self.asfsl.add_customer("CUST-ASF-02", "Someone Else")
		with self.assertRaises(SanvidhiPOSError):
			customer_service.map_customer(self.customer, ASFSL, "CUST-ASF-02")
		customer_service.map_customer(self.customer, ASFSL, "CUST-ASF-02", allow_replace=True)

	def test_create_remote_refuses_likely_duplicates(self):
		result = customer_service.create_remote_customer(self.customer, SAI)
		self.assertFalse(result["created"])
		self.assertEqual(result["candidates"][0]["name"], "CUST-SAI-01")
		self.assertEqual(len(self.sai.tables["Customer"]), 2)  # nothing created

	def test_create_remote_when_absent(self):
		self.sai.tables["Customer"] = [c for c in self.sai.tables["Customer"] if c["name"] != "CUST-SAI-01"]
		result = customer_service.create_remote_customer(self.customer, SAI)
		self.assertTrue(result["created"])
		self.assertEqual(customer_service.resolve_remote_customer(self.customer, self.conn_sai.reload() or frappe.get_doc("Sanvidhi Site Connection", SAI)), result["remote_customer"])

	def test_unmapped_customer_blocks_checkout_for_that_site(self):
		with self.assertRaises(CustomerMappingRequired):
			customer_service.resolve_remote_customer(self.customer, frappe.get_doc("Sanvidhi Site Connection", SAI))
		self.assertEqual(customer_service.resolve_remote_customer(None, frappe.get_doc("Sanvidhi Site Connection", SAI)), "Walk-in SAI")
