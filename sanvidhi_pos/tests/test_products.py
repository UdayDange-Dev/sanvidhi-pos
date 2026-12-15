# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Product aggregation from several sites, identity, price, stock, pagination, unavailable sites."""

import frappe

from sanvidhi_pos.services import product_service
from sanvidhi_pos.tests.utils import ASFSL, SAI, SanvidhiTestCase
from sanvidhi_pos.utils.exceptions import RemoteSiteError

CACHE = "Sanvidhi Product Cache"


class TestProducts(SanvidhiTestCase):
	def test_aggregates_both_sites(self):
		result = product_service.search_products([ASFSL, SAI], page_length=100)
		keys = {(r.site_connection, r.item_code) for r in result["items"]}
		self.assertIn((ASFSL, "SEED-001"), keys)
		self.assertIn((SAI, "TOOL-001"), keys)
		self.assertEqual(len(keys), 6)

	def test_same_item_code_is_two_products(self):
		rows = frappe.get_all(CACHE, filters={"item_code": "SEED-001"}, fields=["site_connection", "item_name", "selling_rate"])
		by_site = {r.site_connection: r for r in rows}
		self.assertEqual(set(by_site), {ASFSL, SAI})
		self.assertEqual(by_site[ASFSL].item_name, "Tomato Seed")
		self.assertEqual(by_site[SAI].item_name, "Chilli Seed")
		self.assertEqual(by_site[ASFSL].selling_rate, 100)
		self.assertEqual(by_site[SAI].selling_rate, 80)

	def test_price_and_stock_come_from_the_site(self):
		row = frappe.db.get_value(CACHE, {"site_connection": SAI, "item_code": "TOOL-001"},
			["selling_rate", "has_price", "stock_qty", "warehouse", "currency", "image_url"], as_dict=True)
		self.assertEqual((row.selling_rate, row.has_price, row.stock_qty), (1200, 1, 5))
		self.assertEqual(row.warehouse, self.sai.warehouse)
		self.assertEqual(row.image_url, "https://sai-erp.example.test/files/TOOL-001.png")

	def test_missing_price_is_not_invented(self):
		row = frappe.db.get_value(CACHE, {"site_connection": SAI, "item_code": "NOPRICE-1"}, ["selling_rate", "has_price"], as_dict=True)
		self.assertEqual((row.selling_rate, row.has_price), (0, 0))

	def test_search_filters_and_pagination(self):
		found = product_service.search_products([ASFSL, SAI], query="seed")["items"]
		self.assertEqual({r.site_connection for r in found}, {ASFSL, SAI})
		only_sai = product_service.search_products([ASFSL, SAI], site=SAI)["items"]
		self.assertTrue(all(r.site_connection == SAI for r in only_sai))
		page1 = product_service.search_products([ASFSL, SAI], page_length=2)
		page2 = product_service.search_products([ASFSL, SAI], page_length=2, start=2)
		self.assertTrue(page1["has_more"])
		self.assertFalse({(r.site_connection, r.item_code) for r in page1["items"]} & {(r.site_connection, r.item_code) for r in page2["items"]})
		in_stock = product_service.search_products([ASFSL, SAI], in_stock_only=True, page_length=100)["items"]
		self.assertNotIn("FERT-000", [r.item_code for r in in_stock])

	def test_search_limited_to_permitted_sites(self):
		self.assertEqual(product_service.search_products([ASFSL], site=SAI)["items"], [])
		self.assertTrue(all(r.site_connection == ASFSL for r in product_service.search_products([ASFSL])["items"]))

	def test_barcode_lookup(self):
		matches = product_service.find_by_barcode([ASFSL, SAI], "890000000002")
		self.assertEqual([(m.site_connection, m.item_code) for m in matches], [(SAI, "SEED-001")])

	def test_resync_updates_and_disables(self):
		self.asfsl.set_price("SEED-001", 110)
		self.asfsl.tables["Item"] = [i for i in self.asfsl.tables["Item"] if i["name"] != "FERT-001"]
		stats = product_service.sync_site_products(ASFSL)
		self.assertEqual(stats["disabled"], 1)
		self.assertEqual(frappe.db.get_value(CACHE, {"site_connection": ASFSL, "item_code": "SEED-001"}, "selling_rate"), 110)
		self.assertEqual(frappe.db.get_value(CACHE, {"site_connection": ASFSL, "item_code": "FERT-001"}, "disabled"), 1)

	def test_refresh_items_reads_live_values(self):
		self.sai.set_price("TOOL-001", 1300)
		self.sai.set_stock("TOOL-001", 2)
		out = product_service.refresh_items(SAI, ["TOOL-001"])
		self.assertEqual(out["TOOL-001"]["selling_rate"], 1300)
		self.assertEqual(out["TOOL-001"]["stock_qty"], 2)

	def test_unavailable_site_does_not_break_other_sites(self):
		self.sai.down = True
		with self.assertRaises(RemoteSiteError):
			product_service.sync_site_products(SAI)
		product_service.sync_site_products(ASFSL)
		self.assertTrue(product_service.search_products([ASFSL, SAI], site=SAI)["items"])  # cached rows stay
		self.assertTrue(frappe.db.exists("Sanvidhi Operation Log", {"operation": "Product Sync", "status": "Failed", "site_connection": SAI}))

	def test_sync_pagination(self):
		for n in range(45):
			self.asfsl.add_item(f"BULK-{n:03d}", 10, stock=1)
		settings = frappe.get_single("Sanvidhi POS Settings")
		settings.sync_page_size = 20
		settings.save(ignore_permissions=True)
		stats = product_service.sync_site_products(ASFSL)
		self.assertEqual(stats["items"], 48)
