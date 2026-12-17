# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Promotional schemes (ERPNext Pricing Rules) of the business sites: offers, cart preview, free items, discount
conflicts, warehouses, GST, returns and permissions.

Business sites are fakes whose pricing engine follows what ERPNext v16.63 was seen to do on a real bench (see
docs/promotional-schemes.md), except in TestSchemesOnRealERPNext, which runs ERPNext itself on this site and rolls back.
"""

import frappe
from frappe.utils import flt, today

from sanvidhi_pos.integrations import remote_invoice_service as remote
from sanvidhi_pos.integrations.connection_service import test_connection
from sanvidhi_pos.services import checkout_service, discount_service, return_service, scheme_service
from sanvidhi_pos.services.cart_service import save_cart
from sanvidhi_pos.services.product_service import search_products, sync_site_products
from sanvidhi_pos.services.receipt_service import get_receipt
from sanvidhi_pos.tests.test_discounts import DiscountTestCase, off, pct
from sanvidhi_pos.tests.utils import ASFSL, PROFILE, SAI, SanvidhiTestCase, confirm
from sanvidhi_pos.utils.exceptions import SanvidhiPOSError

LOG = "Sanvidhi POS Discount Log"
BATCH = "Sanvidhi Invoice Batch"


class SchemeTestCase(DiscountTestCase):
	def setUp(self):
		super().setUp()
		self.asfsl.add_item("BAG-10", 100, stock=500, name="Fertiliser Bag")
		self.asfsl.add_item("GIFT-X", 50, stock=100, name="Gift Trowel")
		self.asfsl.add_group("Seeds")
		self.asfsl.add_group("Hybrid Seeds", parent="Seeds")
		self.asfsl.add_item("HYB-1", 200, stock=100, name="Hybrid Tomato", group="Hybrid Seeds")
		self.asfsl.add_item("BR-1", 150, stock=100, name="AgroMax Spray", brand="AgroMax")
		self.sai.add_item("BAG-10", 100, stock=500, name="Fertiliser Bag (SAI)")
		sync_site_products(ASFSL)
		sync_site_products(SAI)

	def buy_get(self, site, name="PRLE-0001", item="BAG-10", min_qty=10, free_qty=1, **extra):
		extra.setdefault("title", "Buy 10 Get 1 Bag")
		return site.add_rule(name, items=[item], price_or_product_discount="Product", min_qty=min_qty, free_qty=free_qty,
			same_item=0 if extra.get("free_item") else 1, **extra)

	def percent(self, site, name="PRLE-0002", item="BAG-10", value=5, **extra):
		extra.setdefault("title", "Bag 5% Off")
		return site.add_rule(name, items=[item], rate_or_discount="Discount Percentage", discount_percentage=value, **extra)

	def bill_scheme(self, site, name="PRLE-0009", value=2, min_amt=1000, **extra):
		extra.setdefault("title", "Big Bill 2%")
		return site.add_rule(name, apply_on="Transaction", rate_or_discount="Discount Percentage", discount_percentage=value,
			min_amt=min_amt, **extra)

	def complete(self, lines, bill=None, customer=None):
		txn = self.sale(lines, bill, customer)
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		confirm(txn.name, preview["preview_hash"])
		txn = frappe.get_doc("Sanvidhi POS Transaction", txn.name)
		self.assertEqual(txn.status, "Completed", txn.last_error)
		return txn, preview

	def returned(self, sale, picks):
		"""picks: {item_code or ('free', item_code): qty}"""
		lines = return_service.returnable_lines(sale.name)
		chosen = []
		for key, qty in picks.items():
			free = isinstance(key, tuple)
			code = key[1] if free else key
			line = next(l for l in lines if l["item_code"] == code and bool(l["is_free_item"]) == free)
			chosen.append({"original_item": line["original_item"], "qty": qty})
		return return_service.create_return(sale.name, chosen)

	def free_rows(self, site, docstatus=None):
		return [i for inv in site.invoices(docstatus=docstatus, is_return=0) for i in inv["items"] if i.get("is_free_item")]


class TestFreeItems(SchemeTestCase):
	def test_buy_x_get_y_is_read_from_the_site_recorded_and_shown(self):
		self.buy_get(self.asfsl, promotional_scheme="Monsoon Bags")
		txn = self.sale([self.line(ASFSL, "BAG-10", 10)])
		preview = scheme_service.preview(txn)
		line = preview["lines"][0]
		self.assertEqual((line["rules"], [f["qty"] for f in line["free"]], line["manual_discount_blocked"], line["schemes"][0]["title"]),
			(["PRLE-0001"], [1], True, "Buy 10 Get 1 Bag"))
		self.assertEqual(self.asfsl.invoices(), [])  # the preview creates nothing on the site

		review = checkout_service.prepare(txn.name)
		self.assertTrue(review["ready"], review)
		site = self.sites(review)[ASFSL]
		self.assertEqual([(f["item_code"], f["qty"], f["amount"], f["schemes"][0]["title"]) for f in site["free_items"]],
			[("BAG-10", 1, 0, "Buy 10 Get 1 Bag")])
		self.assertEqual((site["gross_total"], site["scheme_item_discount_total"], site["item_discount_total"], site["net_total"], site["grand_total"]),
			(1000, 0, 0, 1000, 1180))
		self.assertEqual(review["discounts"]["free_item_count"], 1)
		self.assertEqual(site["items"][0]["schemes"][0]["rule"], "PRLE-0001")

		confirm(txn.name, review["preview_hash"])
		self.assertEqual(frappe.db.get_value("Sanvidhi POS Transaction", txn.name, "status"), "Completed")
		# Paid and free units both left the counter's warehouse, in one stock movement as ERPNext books them.
		self.assertEqual(self.asfsl.stock_moves, [("BAG-10", self.asfsl.warehouse, -11)])
		self.assertEqual(self.asfsl.stock("BAG-10"), 489)
		receipt = get_receipt(frappe.get_doc("Sanvidhi POS Transaction", txn.name))
		business = receipt["businesses"][0]
		self.assertEqual([(f["item_name"], f["qty"]) for f in business["free_items"]], [("Fertiliser Bag", 1)])
		self.assertEqual(business["items"][0]["schemes"][0]["title"], "Buy 10 Get 1 Bag")
		log = frappe.get_all(LOG, filters={"transaction": txn.name, "discount_scope": "Scheme"}, fields=["item_code", "qty", "pricing_rule",
			"promotional_scheme", "reason", "discount_amount", "remote_invoice"])
		self.assertEqual([(r.item_code, r.qty, r.pricing_rule, r.promotional_scheme, r.reason, r.discount_amount) for r in log],
			[("BAG-10", 1, "PRLE-0001", "Monsoon Bags", "Buy 10 Get 1 Bag", 0)])
		self.assertTrue(log[0].remote_invoice)

	def test_free_item_of_another_product(self):
		self.buy_get(self.asfsl, min_qty=5, free_item="GIFT-X", title="5 Bags get a Trowel")
		txn, review = self.complete([self.line(ASFSL, "BAG-10", 5)])
		self.assertEqual([(f["item_code"], f["qty"]) for f in self.sites(review)[ASFSL]["free_items"]], [("GIFT-X", 1)])
		self.assertEqual((self.asfsl.stock("BAG-10"), self.asfsl.stock("GIFT-X")), (495, 99))
		self.assertEqual(self.sites(review)[ASFSL]["grand_total"], 590)  # the trowel is free and carries no tax

	def test_recursive_scheme_and_a_threshold_hint_confirmed_by_the_site(self):
		self.buy_get(self.asfsl, is_recursive=1, recurse_for=10, round_free_qty=1)
		txn = self.sale([self.line(ASFSL, "BAG-10", 18)])
		line = scheme_service.preview(txn)["lines"][0]
		self.assertEqual([f["qty"] for f in line["free"]], [1])
		self.assertEqual((line["hint"]["add_qty"], line["hint"]["text"]), (2, "Add 2 more to get 1 free"))
		asked = [c["args"]["items"][0]["qty"] for c in self.asfsl.pricing_api_calls]
		self.assertEqual(asked, [18, 20])  # the hint was asked of the site, not worked out here

		txn = save_cart(PROFILE, [self.line(ASFSL, "BAG-10", 22)], transaction=txn.name)
		review = checkout_service.prepare(txn.name)
		self.assertEqual([f["qty"] for f in self.sites(review)[ASFSL]["free_items"]], [2])

	def test_no_hint_when_the_site_does_not_confirm_it(self):
		# The rule's own figures suggest 10, but it is for another customer: the site says no, so no hint is shown.
		self.buy_get(self.asfsl, applicable_for="Customer", customer="CUST-ASF-01")
		line = scheme_service.preview(self.sale([self.line(ASFSL, "BAG-10", 5)]))["lines"][0]
		self.assertEqual((line["rules"], line["hint"]), ([], None))
		self.assertEqual([c["args"]["items"][0]["qty"] for c in self.asfsl.pricing_api_calls], [5, 10])  # it was asked

	def test_preparing_again_never_duplicates_free_rows(self):
		self.buy_get(self.asfsl)
		txn = self.sale([self.line(ASFSL, "BAG-10", 10)])
		for _attempt in range(3):
			review = checkout_service.prepare(txn.name)
			self.assertTrue(review["ready"], review)
		batch = frappe.get_doc(BATCH, f"{txn.name}-{ASFSL}")
		self.assertEqual([(f.item_code, f.qty) for f in batch.free_items], [("BAG-10", 1)])
		drafts = self.asfsl.invoices(docstatus=0)
		self.assertEqual((len(drafts), len(self.free_rows(self.asfsl, 0))), (1, 1))

	def test_free_row_in_another_warehouse_blocks_the_checkout(self):
		self.buy_get(self.asfsl)
		self.asfsl.free_row_warehouse = "Stores - DEFAULT"
		review = checkout_service.prepare(self.sale([self.line(ASFSL, "BAG-10", 10)]).name)
		self.assertFalse(review["ready"])
		self.assertIn("instead of " + self.asfsl.warehouse, self.sites(review)[ASFSL]["error"])
		self.assertIn("BAG-10 (free)", self.sites(review)[ASFSL]["error"])

	def test_free_items_changed_after_confirmation_stop_submission(self):
		rule = self.buy_get(self.asfsl)
		txn = self.sale([self.line(ASFSL, "BAG-10", 10)])
		review = checkout_service.prepare(txn.name)
		# The draft disappears and the scheme changes before submission: the recreated invoice gives 2 free.
		self.asfsl.tables["Sales Invoice"].clear()
		rule["free_qty"] = 2
		confirm(txn.name, review["preview_hash"])
		batch = frappe.get_doc(BATCH, f"{txn.name}-{ASFSL}")
		self.assertEqual((batch.status, batch.error_type), ("Failed", "Scheme Changed"))
		self.assertIn("confirmed: 1 Nos BAG-10", batch.last_error)
		self.assertEqual(self.asfsl.invoices(docstatus=1), [])


class TestEligibility(SchemeTestCase):
	def applied(self, lines, customer=None):
		review = checkout_service.prepare(self.sale(lines, customer=customer).name)
		self.assertTrue(review["ready"], review)
		site = self.sites(review)[ASFSL]
		return [r["rule"] for i in site["items"] for r in i["schemes"]], site

	def test_threshold_expiry_customer_group_brand_and_warehouse(self):
		self.buy_get(self.asfsl)
		self.assertEqual(self.applied([self.line(ASFSL, "BAG-10", 9)])[0], [])
		self.assertEqual(self.applied([self.line(ASFSL, "BAG-10", 10)])[0], ["PRLE-0001"])

		self.asfsl.add_rule("PRLE-OLD", items=["GIFT-X"], discount_percentage=10, valid_upto="2026-12-01", title="Expired offer")
		self.assertEqual(self.applied([self.line(ASFSL, "GIFT-X", 1)])[0], [])
		offers = {r["item_code"]: r["offers"] for r in search_products([ASFSL], "GIFT")["items"]}
		self.assertEqual(offers["GIFT-X"], [])

		self.asfsl.add_rule("PRLE-C1", items=["FERT-001"], discount_percentage=10, applicable_for="Customer", customer="CUST-ASF-01", title="Loyal customer")
		self.assertEqual(self.applied([self.line(ASFSL, "FERT-001", 1)])[0], [])  # walk-in
		self.map_customer()
		rules, site = self.applied([self.line(ASFSL, "FERT-001", 1)], customer=self.customer)
		self.assertEqual((rules, site["scheme_item_discount_total"]), (["PRLE-C1"], 25))

		self.asfsl.add_rule("PRLE-G", groups=["Seeds"], discount_percentage=7, title="Seeds 7%")
		self.assertEqual(self.applied([self.line(ASFSL, "HYB-1", 1)])[0], ["PRLE-G"])  # a rule on the parent group
		self.asfsl.add_rule("PRLE-B", brands=["AgroMax"], discount_percentage=3, title="AgroMax 3%")
		self.assertEqual(self.applied([self.line(ASFSL, "BR-1", 1)])[0], ["PRLE-B"])

		self.asfsl.add_rule("PRLE-W", items=["SEED-001"], discount_percentage=4, warehouse="Other Store", title="Other store only")
		self.assertEqual(self.applied([self.line(ASFSL, "SEED-001", 1)])[0], [])
		self.asfsl.tables["Pricing Rule"][-1]["warehouse"] = self.asfsl.warehouse
		self.assertEqual(self.applied([self.line(ASFSL, "SEED-001", 1)])[0], ["PRLE-W"])

	def test_offers_on_products(self):
		self.buy_get(self.asfsl)
		self.asfsl.add_rule("PRLE-G", groups=["Seeds"], discount_percentage=7, title="Seeds 7%")
		self.asfsl.add_rule("PRLE-C1", items=["FERT-001"], discount_percentage=10, applicable_for="Customer", customer="CUST-ASF-01", title="Loyal")
		rows = {(r["site_connection"], r["item_code"]): r for r in search_products([ASFSL, SAI], None, page_length=100)["items"]}
		self.assertEqual([(o["title"], o["text"]) for o in rows[(ASFSL, "BAG-10")]["offers"]], [("Buy 10 Get 1 Bag", "Buy 10, get 1 free")])
		self.assertEqual([o["title"] for o in rows[(ASFSL, "HYB-1")]["offers"]], ["Seeds 7%"])
		self.assertEqual([(o["title"], o["restricted"]) for o in rows[(ASFSL, "FERT-001")]["offers"]], [("Loyal", True)])
		self.assertEqual(rows[(SAI, "BAG-10")]["offers"], [])  # the same code at another business: its own rules only
		self.assertEqual(rows[(ASFSL, "BR-1")]["brand"], "AgroMax")

	def test_two_rules_of_equal_priority_block_with_the_sites_reason(self):
		self.percent(self.asfsl, "PRLE-A", value=3, title="Three")
		self.percent(self.asfsl, "PRLE-B", value=4, title="Four")
		txn = self.sale([self.line(ASFSL, "BAG-10", 1)])
		preview = scheme_service.preview(txn)
		self.assertEqual(preview["sites"][0]["status"], "unavailable")
		self.assertIn("Multiple Price Rules", preview["sites"][0]["message"])
		review = checkout_service.prepare(txn.name)
		self.assertFalse(review["ready"])
		self.assertIn("Multiple Price Rules", self.sites(review)[ASFSL]["error"])
		self.asfsl.tables["Pricing Rule"][-1]["priority"] = 2
		rules, site = self.applied([self.line(ASFSL, "BAG-10", 1)])
		self.assertEqual((rules, site["scheme_item_discount_total"]), (["PRLE-B"], 4))

	def test_businesses_are_independent(self):
		self.buy_get(self.asfsl)
		txn = self.sale([self.line(ASFSL, "BAG-10", 6), self.line(SAI, "BAG-10", 6)])
		preview = scheme_service.preview(txn)
		self.assertEqual([(l["site_connection"], l["rules"]) for l in preview["lines"]], [(ASFSL, []), (SAI, [])])
		sai_args = self.sai.pricing_api_calls[0]["args"]
		self.assertEqual(([(i["item_code"], i["qty"], i["warehouse"]) for i in sai_args["items"]], sai_args["customer"], sai_args["company"]),
			([("BAG-10", 6, self.sai.warehouse)], "Walk-in SAI", self.sai.company))
		review = checkout_service.prepare(txn.name)
		self.assertEqual([len(s["free_items"]) for s in review["sites"]], [0, 0])

		txn = self.sale([self.line(ASFSL, "BAG-10", 10), self.line(SAI, "BAG-10", 10)])
		review = checkout_service.prepare(txn.name)
		self.assertEqual({s["site_connection"]: len(s["free_items"]) for s in review["sites"]}, {ASFSL: 1, SAI: 0})


class TestDiscountConflicts(SchemeTestCase):
	def test_manual_item_discount_on_a_scheme_line_is_refused_with_the_scheme_name(self):
		self.percent(self.asfsl)
		txn = self.sale([self.line(ASFSL, "BAG-10", 10)])
		scheme_service.preview(txn)
		with self.assertRaises(SanvidhiPOSError) as cm:
			save_cart(PROFILE, [self.line(ASFSL, "BAG-10", 10, pct(10))], transaction=txn.name)
		self.assertIn("'Bag 5% Off'", str(cm.exception))
		self.assertFalse(frappe.get_doc("Sanvidhi POS Transaction", txn.name).items[0].discount_type)  # nothing changed

		# A cart that was never previewed is caught at checkout; the scheme is not removed for the cashier.
		name, review = self.prepared([self.line(ASFSL, "BAG-10", 10, off(20))])
		self.assertFalse(review["ready"])
		self.assertIn("'Bag 5% Off'", self.sites(review)[ASFSL]["error"])
		self.assertIn("pricing rule", self.sites(review)[ASFSL]["error"])

		review = checkout_service.prepare(txn.name)
		site = self.sites(review)[ASFSL]
		self.assertEqual((site["scheme_item_discount_total"], site["item_discount_total"], site["net_total"]), (50, 0, 950))
		self.assertEqual(site["items"][0]["scheme_discount"], 50)

	def test_no_false_block_for_a_line_without_a_scheme(self):
		self.percent(self.asfsl)
		txn = self.sale([self.line(ASFSL, "BAG-10", 10), self.line(ASFSL, "FERT-001", 2)])
		scheme_service.preview(txn)
		txn = save_cart(PROFILE, [self.line(ASFSL, "BAG-10", 10), self.line(ASFSL, "FERT-001", 2, pct(10))], transaction=txn.name)
		review = checkout_service.prepare(txn.name)
		self.assertTrue(review["ready"], review)
		site = self.sites(review)[ASFSL]
		self.assertEqual((site["scheme_item_discount_total"], site["item_discount_total"]), (50, 50))

	def test_manual_bill_discount_with_an_item_scheme_is_shown_separately(self):
		self.percent(self.asfsl)
		txn, review = self.complete([self.line(ASFSL, "BAG-10", 10), self.line(ASFSL, "FERT-001", 1)], bill=dict(pct(10), reason="Festival"))
		site = self.sites(review)[ASFSL]
		self.assertEqual((site["scheme_item_discount_total"], site["eligible_total"], site["bill_discount_amount"], site["scheme_discount_amount"], site["net_total"]),
			(50, 1200, 120, 0, 1080))
		scopes = sorted((r.discount_scope, r.discount_amount) for r in frappe.get_all(LOG, filters={"transaction": txn.name}, fields=["discount_scope", "discount_amount"]))
		self.assertEqual(scopes, [("Bill", 120), ("Scheme", 50)])

	def test_bill_level_scheme_refuses_a_manual_bill_discount(self):
		self.bill_scheme(self.asfsl)
		txn = self.sale([self.line(ASFSL, "BAG-10", 12)], bill=pct(5))
		review = checkout_service.prepare(txn.name)
		self.assertFalse(review["ready"])
		error = self.sites(review)[ASFSL]["error"]
		self.assertIn("'Big Bill 2%'", error)
		self.assertIn("Remove the bill discount", error)
		invoice = self.asfsl.invoices(docstatus=0)[0]
		self.assertEqual(invoice["discount_amount"], 24)  # the scheme stays; the manual discount was never sent

		checkout_service.back_to_cart(txn.name)
		txn = save_cart(PROFILE, [self.line(ASFSL, "BAG-10", 12)], transaction=txn.name, bill_discount={})
		review = checkout_service.prepare(txn.name)
		self.assertTrue(review["ready"], review)
		confirm(txn.name, review["preview_hash"])
		txn = frappe.get_doc("Sanvidhi POS Transaction", txn.name)
		self.assertEqual(txn.status, "Completed", txn.last_error)
		site = self.sites(review)[ASFSL]
		self.assertEqual((site["scheme_discount_amount"], site["bill_discount_amount"], site["net_total"], [b["title"] for b in site["bill_schemes"]]),
			(24, 0, 1176, ["Big Bill 2%"]))
		self.assertEqual(review["discounts"]["scheme_discount_amount"], 24)
		log = frappe.get_all(LOG, filters={"transaction": txn.name}, fields=["discount_scope", "discount_amount", "pricing_rule", "reason"])
		self.assertEqual([(r.discount_scope, r.discount_amount, r.pricing_rule, r.reason) for r in log], [("Scheme", 24, "PRLE-0009", "Big Bill 2%")])
		receipt = get_receipt(txn)
		self.assertEqual((receipt["scheme_savings"], receipt["discount_total"]), (24, 0))

	def test_bill_scheme_on_one_business_does_not_change_the_other(self):
		self.bill_scheme(self.asfsl)
		txn, review = self.complete([self.line(ASFSL, "BAG-10", 12), self.line(SAI, "BAG-10", 12)])
		by = self.sites(review)
		self.assertEqual((by[ASFSL]["scheme_discount_amount"], by[SAI]["scheme_discount_amount"], by[SAI]["net_total"]), (24, 0, 1200))


class TestSchemeGST(SchemeTestCase):
	def test_free_rows_carry_no_tax_with_cgst_sgst_igst_exempt_and_mixed_rates(self):
		self.buy_get(self.asfsl)
		for mode, expected in (("intra", (90, 90, 0)), ("inter", (0, 0, 180))):
			with self.subTest(mode=mode):
				self.asfsl.gst_mode = mode
				site = self.sites(checkout_service.prepare(self.sale([self.line(ASFSL, "BAG-10", 10)]).name))[ASFSL]
				self.assertEqual((site["cgst"], site["sgst"], site["igst"], site["net_total"]), (*expected, 1000))
		self.asfsl.gst_mode = "intra"
		self.asfsl.item_tax_rates.update({"EXEMPT-1": 0, "BAG-10": 5, "FERT-001": 12})
		site = self.sites(checkout_service.prepare(self.sale([self.line(ASFSL, "BAG-10", 10), self.line(ASFSL, "EXEMPT-1", 1),
			self.line(ASFSL, "FERT-001", 2)]).name))[ASFSL]
		self.assertEqual((site["net_total"], site["cgst"], site["sgst"], site["total_taxes"]), (1800, 55, 55, 110))  # 50 + 60, exempt and free: 0


class TestSchemeReturns(SchemeTestCase):
	def test_partial_paid_return_keeping_free_items_is_blocked_free_only_and_full_returns_allowed(self):
		self.buy_get(self.asfsl)
		sale, _review = self.complete([self.line(ASFSL, "BAG-10", 10), self.line(ASFSL, "FERT-001", 2)])
		lines = return_service.returnable_lines(sale.name)
		free = next(l for l in lines if l["is_free_item"])
		self.assertEqual((free["item_code"], free["returnable_qty"], free["rate"], free["scheme_titles"]), ("BAG-10", 1, 0, ["Buy 10 Get 1 Bag"]))

		for picks in ({"BAG-10": 4}, {"BAG-10": 10}):
			with self.assertRaises(SanvidhiPOSError) as cm:
				self.returned(sale, picks)
			self.assertIn("earned free 1 Nos Fertiliser Bag", str(cm.exception))

		# An item without a scheme still returns in part, as before.
		ret = self.returned(sale, {"FERT-001": 1})
		review = checkout_service.prepare(ret.name)
		self.assertTrue(review["ready"], review)
		confirm(ret.name, review["preview_hash"])

		# The free item alone: credited at its invoiced value (nil), stock back.
		ret = self.returned(sale, {("free", "BAG-10"): 1})
		review = checkout_service.prepare(ret.name)
		self.assertTrue(review["ready"], review)
		self.assertEqual(self.sites(review)[ASFSL]["grand_total"], 0)
		note = self.asfsl.invoices(docstatus=0, is_return=1)[0]
		self.assertEqual([(i["item_code"], i["qty"], i["is_free_item"], i["rate"]) for i in note["items"]], [("BAG-10", -1, 1, 0)])
		self.assertEqual(note["return_against"], frappe.db.get_value(BATCH, f"{sale.name}-{ASFSL}", "remote_invoice"))
		confirm(ret.name, review["preview_hash"])
		self.assertEqual(self.asfsl.stock("BAG-10"), 500 - 11 + 1)

		# With the free item back, part of the paid quantity may return, at the rate paid.
		ret = self.returned(sale, {"BAG-10": 4})
		review = checkout_service.prepare(ret.name)
		self.assertEqual(self.sites(review)[ASFSL]["grand_total"], -472)
		confirm(ret.name, review["preview_hash"])
		left = {(l["item_code"], l["is_free_item"]): l["returnable_qty"] for l in return_service.returnable_lines(sale.name)}
		self.assertEqual(left, {("BAG-10", 0): 6, ("FERT-001", 0): 1, ("BAG-10", 1): 0})
		with self.assertRaises(SanvidhiPOSError):
			self.returned(sale, {("free", "BAG-10"): 1})  # never twice

	def test_full_return_of_paid_and_free_together(self):
		self.buy_get(self.asfsl, min_qty=5, free_item="GIFT-X", title="5 Bags get a Trowel")
		sale, _review = self.complete([self.line(ASFSL, "BAG-10", 5)])
		ret = self.returned(sale, {"BAG-10": 5, ("free", "GIFT-X"): 1})
		review = checkout_service.prepare(ret.name)
		self.assertTrue(review["ready"], review)
		self.assertEqual(self.sites(review)[ASFSL]["grand_total"], -590)  # never more than was collected
		note = self.asfsl.invoices(docstatus=0, is_return=1)[0]
		original = self.asfsl.invoices(docstatus=1, is_return=0)[0]
		self.assertEqual((note["return_against"], note["company"]), (original["name"], self.asfsl.company))
		self.assertEqual(sorted((i["item_code"], i["is_free_item"], i["rate"]) for i in note["items"]), [("BAG-10", 0, 100), ("GIFT-X", 1, 0)])
		confirm(ret.name, review["preview_hash"])
		self.assertEqual((self.asfsl.stock("BAG-10"), self.asfsl.stock("GIFT-X")), (500, 100))

	def test_bill_level_scheme_sale_returns_only_in_full(self):
		self.bill_scheme(self.asfsl)
		sale, _review = self.complete([self.line(ASFSL, "BAG-10", 12)])
		with self.assertRaises(SanvidhiPOSError) as cm:
			self.returned(sale, {"BAG-10": 5})
		self.assertIn("bill-level scheme discount ('Big Bill 2%')", str(cm.exception))
		ret = self.returned(sale, {"BAG-10": 12})
		review = checkout_service.prepare(ret.name)
		self.assertTrue(review["ready"], review)
		site = self.sites(review)[ASFSL]
		self.assertEqual((site["scheme_discount_amount"], site["bill_discount_amount"], site["grand_total"]), (-24, 0, -1387.68))  # (1200 - 24) x 1.18

	def test_sale_without_free_items_still_returns_in_part(self):
		self.percent(self.asfsl)
		sale, _review = self.complete([self.line(ASFSL, "BAG-10", 10)])
		ret = self.returned(sale, {"BAG-10": 3})
		review = checkout_service.prepare(ret.name)
		self.assertTrue(review["ready"], review)
		self.assertEqual(self.sites(review)[ASFSL]["grand_total"], -336.3)  # 3 x 95 x 1.18, the scheme price kept


class TestSchemePermissions(SchemeTestCase):
	def test_without_pricing_rule_access_offers_are_unavailable_and_checkout_still_applies_schemes(self):
		self.buy_get(self.asfsl)
		self.asfsl.denied_doctypes.add("Pricing Rule")
		result = test_connection(ASFSL)
		check = next(c for c in result["checks"] if c["key"] == "scheme_permissions")
		self.assertEqual((result["ok"], check["ok"], check["warning"]), (True, True, True))
		self.assertIn("read-only access", check["message"])
		row = next(r for r in search_products([ASFSL], "BAG")["items"] if r["item_code"] == "BAG-10")
		self.assertEqual((row["offers"], row["offers_status"]), ([], "unavailable"))
		preview = scheme_service.preview(self.sale([self.line(ASFSL, "BAG-10", 10)]))
		self.assertEqual(preview["sites"][0]["rules_status"], "unavailable")
		self.assertIn("read its Pricing Rules", preview["sites"][0]["rules_error"])
		self.assertEqual(preview["lines"][0]["rules"], ["PRLE-0001"])  # the site's own engine still answers
		txn, review = self.complete([self.line(ASFSL, "BAG-10", 10)])
		self.assertEqual(len(self.sites(review)[ASFSL]["free_items"]), 1)

	def test_connection_test_reports_pricing_rule_access(self):
		check = next(c for c in test_connection(ASFSL)["checks"] if c["key"] == "scheme_permissions")
		self.assertEqual((check["ok"], check["warning"]), (True, False))

	def test_preview_needs_the_cart_owner_or_a_manager(self):
		from sanvidhi_pos.api import checkout as checkout_api
		from sanvidhi_pos.tests.utils import NOBODY

		txn = self.sale([self.line(ASFSL, "BAG-10", 1)])
		frappe.set_user(NOBODY)
		with self.assertRaises(frappe.PermissionError):
			checkout_api.scheme_preview(txn.name)


class TestSchemesOnRealERPNext(SanvidhiTestCase):
	"""The scheme reading against ERPNext itself, on this site and rolled back: what the fake is built on."""

	connect_sites = False

	def setUp(self):
		super().setUp()
		company = frappe.db.get_value("Company", {"default_currency": "INR"}, ["name", "default_receivable_account"], as_dict=True)
		if not company or not company.default_receivable_account:
			self.skipTest("no configured ERPNext company on this site")
		self.company = company
		self.income = frappe.db.get_value("Account", {"company": company.name, "root_type": "Income", "is_group": 0})
		self.cost_center = frappe.db.get_value("Cost Center", {"company": company.name, "is_group": 0})
		self.price_list = frappe.db.get_value("Price List", {"selling": 1, "enabled": 1})
		group = frappe.db.get_value("Item Group", {"is_group": 0})
		for code, price in (("SPOS-SCH-A", 100), ("SPOS-SCH-B", 200)):
			frappe.get_doc({"doctype": "Item", "item_code": code, "item_group": group, "stock_uom": "Nos", "is_stock_item": 0}).insert()
			frappe.get_doc({"doctype": "Item Price", "item_code": code, "price_list": self.price_list, "price_list_rate": price}).insert()
		self.conn = frappe._dict(name="local", site_name="Local", company=company.name, selling_price_list=self.price_list, update_stock=0,
			default_warehouse=None, taxes_and_charges=None, currency="INR")

	def scheme(self, title, **kw):
		doc = frappe.get_doc({"doctype": "Promotional Scheme", "name": title, "__newname": title, "selling": 1, "company": self.company.name,
			"currency": "INR", "valid_from": today(), **kw}).insert()
		return frappe.get_all("Pricing Rule", filters={"promotional_scheme": doc.name}, pluck="name")

	class Local:
		def call(self, method, operation=None, **kwargs):
			return frappe.parse_json(frappe.as_json(frappe.get_attr(method)(**kwargs)))

	def draft(self, rows):
		batch = frappe._dict(remote_customer=self.customer, idempotency_key="spos-scheme-test")
		payload = remote.build_sale_payload(self.conn, batch, rows, "SPOS-SCHEME-TEST")
		for line in payload["items"]:
			line.update(income_account=self.income, cost_center=self.cost_center)
		payload.update(posting_date=today(), due_date=today(), debit_to=self.company.default_receivable_account)
		doc = frappe.get_doc(frappe.parse_json(frappe.as_json(payload))).insert()
		return frappe.parse_json(frappe.as_json(doc.as_dict()))

	def test_preview_arguments_free_rows_and_manual_discount_conflict(self):
		names = self.scheme("SPOS Buy 10 Get 1", apply_on="Item Code", items=[{"item_code": "SPOS-SCH-A"}],
			product_discount_slabs=[{"rule_description": "Buy 10 get 1 free", "min_qty": 10, "same_item": 1, "free_qty": 1, "is_recursive": 1,
				"recurse_for": 10, "round_free_qty": 1}])
		self.scheme("SPOS 5 pct B", apply_on="Item Code", items=[{"item_code": "SPOS-SCH-B"}],
			price_discount_slabs=[{"rule_description": "5%", "rate_or_discount": "Discount Percentage", "discount_percentage": 5}])
		rows = [frappe._dict(item_code="SPOS-SCH-A", qty=22, uom="Nos", conversion_factor=1, estimated_rate=100, discount_type=None),
			frappe._dict(item_code="SPOS-SCH-B", qty=2, uom="Nos", conversion_factor=1, estimated_rate=200, discount_type=None)]

		# The exact arguments the POS sends to apply_pricing_rule (read-only).
		before = frappe.db.count("Sales Invoice")
		answers = scheme_service._ask_site(self.Local(), self.conn, self.customer, [scheme_service._pricing_item(self.conn, r, n) for n, r in enumerate(rows)])
		self.assertEqual(frappe.db.count("Sales Invoice"), before)
		self.assertEqual(scheme_service.rules_of(answers[0]["pricing_rules"]), names)
		self.assertEqual([flt(f["qty"]) for f in answers[0]["free_item_data"]], [2])
		self.assertEqual(flt(answers[1]["discount_percentage"]), 5)

		# The draft: ERPNext adds the free row itself; the POS reads it back and splits scheme from manual discounts.
		doc = self.draft(rows)
		summary = remote.summarize(doc)
		free = [i for i in summary["items"] if i["is_free_item"]]
		self.assertEqual([(i["item_code"], flt(i["qty"]), flt(i["rate"]), scheme_service.rules_of(i["pricing_rules"])) for i in free],
			[("SPOS-SCH-A", 2, 0, names)])
		self.assertEqual(scheme_service.free_signature(summary["items"]), [("SPOS-SCH-A", 2.0, "Nos", names[0])])
		paid = [i for i in summary["items"] if not i["is_free_item"]]
		for row, item in zip(rows, paid):
			row.remote_item_row = item["name"]
		discount_service.verify_sale("Local", rows, summary["items"], summary["discount_amount"], 0)

		# A manual discount on the 5% line: ERPNext keeps its rule, and the POS refuses with the reason.
		rows[1].update(discount_type="Percentage", discount_percentage=10, discount_amount=0)
		doc = self.draft(rows)
		summary = remote.summarize(doc)
		item_b = next(i for i in summary["items"] if i["item_code"] == "SPOS-SCH-B")
		self.assertEqual(flt(item_b["discount_percentage"]), 5)
		for row, item in zip(rows, [i for i in summary["items"] if not i["is_free_item"]]):
			row.remote_item_row = item["name"]
		with self.assertRaises(SanvidhiPOSError) as cm:
			discount_service.verify_sale("Local", rows, summary["items"], summary["discount_amount"], 0)
		self.assertIn("pricing rule", str(cm.exception))

	def test_bill_level_scheme_is_recognised_and_puts_its_discount_back(self):
		import frappe.client

		names = self.scheme("SPOS 100 off bill", apply_on="Transaction",
			price_discount_slabs=[{"rule_description": "100 off from 1000", "min_amount": 1000, "rate_or_discount": "Discount Amount", "discount_amount": 100}])
		rows = [frappe._dict(item_code="SPOS-SCH-A", qty=12, uom="Nos", conversion_factor=1, discount_type=None)]
		doc = self.draft(rows)
		summary = remote.summarize(doc)
		self.assertEqual((scheme_service.transaction_rules(summary), flt(summary["discount_amount"])), (names, 100))
		# A manual bill discount set on top is replaced by the scheme's when ERPNext validates: the reason the POS refuses one.
		doc = frappe.parse_json(frappe.as_json(frappe.client.set_value("Sales Invoice", doc["name"], discount_service.bill_fields(250))))
		self.assertEqual(flt(remote.summarize(doc)["discount_amount"]), 100)
