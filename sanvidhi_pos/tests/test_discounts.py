# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Item and bill discounts: cart rules, sharing between businesses, what each site applied, GST after the discount,
payments, returns, audit and permissions. Business sites are fakes, except in TestDiscountsOnRealERPNext."""

import copy
import json
from decimal import Decimal

import frappe
from frappe.utils import flt, today

from sanvidhi_pos.api import checkout as checkout_api
from sanvidhi_pos.integrations import remote_invoice_service as remote
from sanvidhi_pos.services import checkout_service, discount_service, payment_service, retry_service, return_service
from sanvidhi_pos.services.cart_service import save_cart
from sanvidhi_pos.services.product_service import sync_site_products
from sanvidhi_pos.services.receipt_service import get_receipt
from sanvidhi_pos.tests.test_counter import T1
from sanvidhi_pos.tests.test_payments import PaymentTestCase
from sanvidhi_pos.tests.utils import ASFSL, AUDITOR, CARD, CASH, CASHIER, NOBODY, PROFILE, SAI, UPI, SanvidhiTestCase, confirm
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError

LOG = "Sanvidhi POS Discount Log"
BATCH = "Sanvidhi Invoice Batch"


def pct(value):
	return {"discount_type": "Percentage", "discount_value": value}


def off(value):
	return {"discount_type": "Amount", "discount_value": value}


class DiscountTestCase(PaymentTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.asfsl.add_item("PIPE-A", 100, stock=500, name="Pipe A")
		self.asfsl.add_item("EXEMPT-1", 300, stock=50, name="Exempt Seed Kit")
		self.sai.add_item("CONN-B", 200, stock=500, name="Connector B")
		self.sai.add_item("LOW-5", 1000, stock=50, name="Five Percent Item")
		sync_site_products(ASFSL)
		sync_site_products(SAI)
		frappe.db.set_value("Sanvidhi POS Profile", PROFILE, "max_discount_percentage", 100)
		frappe.clear_document_cache("Sanvidhi POS Profile", PROFILE)

	def line(self, site, code, qty, discount=None, **extra):
		return {"site_connection": site, "item_code": code, "qty": qty, **(discount or {}), **extra}

	def sale(self, lines, bill=None, customer=None, terminal=None):
		return save_cart(PROFILE, lines, customer=customer, terminal=terminal, bill_discount=bill)

	def prepared(self, lines=None, bill=None, customer=None, terminal=None, user=None):
		if user:
			frappe.set_user(user)
		txn = self.sale(lines, bill, customer, terminal)
		preview = checkout_service.prepare(txn.name)
		return txn.name, preview

	def spec_cart(self, bill=None):
		"""Pipe A 10 x 100 at 10% = 900 (ASFSL); Connector B 5 x 200 less 50 = 950 (SAI)."""
		return [self.line(ASFSL, "PIPE-A", 10, pct(10)), self.line(SAI, "CONN-B", 5, off(50))], bill

	def sites(self, preview):
		return {s["site_connection"]: s for s in preview["sites"]}


class TestItemDiscounts(DiscountTestCase):
	def test_percentage_and_fixed_on_two_businesses(self):
		lines, _ = self.spec_cart()
		txn = self.sale(lines)
		rows = {r.item_code: r for r in txn.items}
		self.assertEqual((rows["PIPE-A"].discount_type, rows["PIPE-A"].discount_percentage, rows["PIPE-A"].line_discount), ("Percentage", 10, 100))
		self.assertEqual((rows["CONN-B"].discount_type, rows["CONN-B"].discount_amount, rows["CONN-B"].line_discount), ("Amount", 10, 50))
		self.assertEqual((txn.item_discount_total, txn.bill_discount_amount, txn.estimated_total), (150, 0, 1850))

		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		a, s = self.asfsl.invoices(docstatus=0)[0], self.sai.invoices(docstatus=0)[0]
		self.assertEqual((a["items"][0]["price_list_rate"], a["items"][0]["discount_percentage"], a["items"][0]["rate"], a["items"][0]["amount"]), (100, 10, 90, 900))
		self.assertEqual((s["items"][0]["price_list_rate"], s["items"][0]["discount_percentage"], s["items"][0]["discount_amount"], s["items"][0]["amount"]), (200, 0, 10, 950))
		by = self.sites(preview)
		self.assertEqual((by[ASFSL]["gross_total"], by[ASFSL]["item_discount_total"], by[ASFSL]["net_total"], by[ASFSL]["grand_total"]), (1000, 100, 900, 1062))
		self.assertEqual((by[SAI]["gross_total"], by[SAI]["item_discount_total"], by[SAI]["net_total"], by[SAI]["grand_total"]), (1000, 50, 950, 1121))
		self.assertEqual(preview["discounts"]["item_discount_total"], 150)

		status = confirm(txn.name, preview["preview_hash"])
		self.assertEqual(status["status"], "Completed")
		logs = {r.item_code: r for r in frappe.get_all(LOG, filters={"transaction": txn.name}, fields=["*"])}
		self.assertEqual(set(logs), {"PIPE-A", "CONN-B"})
		self.assertEqual((logs["PIPE-A"].discount_amount, logs["PIPE-A"].original_value, logs["PIPE-A"].discounted_value, logs["PIPE-A"].discount_percentage),
			(100, 1000, 900, 10))
		self.assertEqual((logs["CONN-B"].discount_amount, logs["CONN-B"].discount_percentage, logs["CONN-B"].discount_scope, logs["CONN-B"].cashier),
			(50, 5, "Item", "Administrator"))
		self.assertEqual(logs["CONN-B"].remote_invoice, self.sai.invoices(docstatus=1)[0]["name"])

	def test_zero_full_and_legacy_percentage(self):
		txn = self.sale([self.line(ASFSL, "PIPE-A", 2, pct(0)), self.line(ASFSL, "FERT-001", 1, pct(100)),
			self.line(SAI, "CONN-B", 1, discount_percentage=5)])
		rows = {r.item_code: r for r in txn.items}
		self.assertEqual((rows["PIPE-A"].discount_type or None, rows["PIPE-A"].line_discount), (None, 0))  # a Select is saved as ""
		self.assertEqual(rows["FERT-001"].line_discount, 250)
		self.assertEqual((rows["CONN-B"].discount_type, rows["CONN-B"].discount_percentage), ("Percentage", 5))  # an older browser
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		fert = next(i for i in self.asfsl.invoices(docstatus=0)[0]["items"] if i["item_code"] == "FERT-001")
		self.assertEqual((fert["rate"], fert["amount"]), (0, 0))
		self.assertEqual(self.sites(preview)[ASFSL]["net_total"], 200)

	def test_invalid_discounts_are_refused(self):
		for bad in (pct(101), pct(-5), {"discount_type": "Percentage", "discount_value": "abc"}, {"discount_type": "Percentage", "discount_value": "nan"},
				{"discount_type": "Bogus", "discount_value": 5}, off(150), off(-1), {"discount_type": "Amount", "discount_value": "Infinity"}):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				self.sale([self.line(ASFSL, "PIPE-A", 1, bad)])
		with self.assertRaises(SanvidhiPOSError):
			self.sale([self.line(ASFSL, "PIPE-A", 3, off(0.02))])  # less than a paisa per unit
		frappe.db.set_value("Sanvidhi POS Profile", PROFILE, "max_discount_percentage", 10)
		frappe.clear_document_cache("Sanvidhi POS Profile", PROFILE)
		self.sale([self.line(ASFSL, "PIPE-A", 1, pct(10)), self.line(ASFSL, "FERT-001", 1, off(25))])  # at the limit
		for bad in (pct(15), off(20)):
			with self.subTest(limit=bad), self.assertRaises(SanvidhiPOSError):
				self.sale([self.line(ASFSL, "PIPE-A", 1, bad)])
		with self.assertRaises(SanvidhiPOSError):
			self.sale([self.line(ASFSL, "PIPE-A", 10)], bill=pct(11))
		frappe.db.set_value("Sanvidhi POS Profile", PROFILE, "allow_discount", 0)
		frappe.clear_document_cache("Sanvidhi POS Profile", PROFILE)
		for bad in ([self.line(ASFSL, "PIPE-A", 1, pct(5))], [self.line(ASFSL, "PIPE-A", 1, off(5))]):
			with self.assertRaises(SanvidhiPOSError):
				self.sale(bad)
		with self.assertRaises(SanvidhiPOSError):
			self.sale([self.line(ASFSL, "PIPE-A", 1)], bill=off(5))
		self.sale([self.line(ASFSL, "PIPE-A", 1)])  # selling without a discount still works

	def test_fixed_amount_is_spread_per_unit_and_rounded_down(self):
		txn = self.sale([self.line(ASFSL, "PIPE-A", 3, off(50))])
		row = txn.items[0]
		self.assertEqual((row.discount_amount, row.line_discount, row.discount_value), (16.66, 49.98, 50))
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		item = self.asfsl.invoices(docstatus=0)[0]["items"][0]
		self.assertEqual((item["discount_amount"], item["rate"], item["amount"]), (16.66, 83.34, 250.02))

	def test_edit_remove_and_merge(self):
		txn = self.sale([self.line(ASFSL, "PIPE-A", 2, pct(10)), self.line(ASFSL, "FERT-001", 1, off(50), discount_reason="Damaged box")])
		self.assertEqual(txn.item_discount_total, 70)
		self.assertEqual(next(r for r in txn.items if r.item_code == "FERT-001").discount_reason, "Damaged box")
		txn = save_cart(PROFILE, [self.line(ASFSL, "PIPE-A", 2, pct(20)), self.line(ASFSL, "FERT-001", 1)], transaction=txn.name)
		rows = {r.item_code: r for r in txn.items}
		self.assertEqual((rows["PIPE-A"].discount_percentage, rows["FERT-001"].discount_type or None, rows["FERT-001"].discount_reason or None, txn.item_discount_total),
			(20, None, None, 40))
		txn = save_cart(PROFILE, [self.line(ASFSL, "PIPE-A", 1, pct(5)), self.line(ASFSL, "PIPE-A", 2, pct(5)),
			self.line(ASFSL, "FERT-001", 1, off(10)), self.line(ASFSL, "FERT-001", 1, off(10))], transaction=txn.name)
		self.assertEqual(sorted((r.item_code, r.qty) for r in txn.items), [("FERT-001", 1), ("FERT-001", 1), ("PIPE-A", 3)])

	def test_site_with_a_different_discount_blocks_the_checkout(self):
		self.sai.pricing_rules["CONN-B"] = 5
		name, preview = self.prepared([self.line(SAI, "CONN-B", 5, off(50))])
		self.assertFalse(preview["ready"])
		self.assertIn("pricing rule", self.sites(preview)[SAI]["error"])
		with self.assertRaises(InvalidStateError):
			confirm(name, preview["preview_hash"] or "x")
		# Without a POS discount the business's own pricing rule applies as before.
		name, preview = self.prepared([self.line(SAI, "CONN-B", 5)])
		self.assertTrue(preview["ready"], preview)
		self.assertEqual(self.sites(preview)[SAI]["net_total"], 950)


class TestBillDiscount(DiscountTestCase):
	def test_percentage_after_item_discounts_before_gst(self):
		"""Subtotal 10,000, item discounts 500, eligible 9,500, 5% = 475, taxable 9,025."""
		self.asfsl.gst_mode = "intra"
		txn = self.sale([self.line(ASFSL, "PIPE-A", 100, off(500))], bill=dict(pct(5), reason="Festival offer"))
		self.assertEqual((txn.item_discount_total, txn.bill_discount_amount, txn.estimated_total, txn.bill_discount_reason), (500, 475, 9025, "Festival offer"))
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		site = self.sites(preview)[ASFSL]
		self.assertEqual((site["gross_total"], site["item_discount_total"], site["eligible_total"], site["bill_discount_amount"], site["net_total"]),
			(10000, 500, 9500, 475, 9025))
		self.assertEqual((site["cgst"], site["sgst"], site["igst"], site["total_taxes"], site["grand_total"]), (812.25, 812.25, 0, 1624.5, 10649.5))
		self.assertEqual(preview["discounts"], {"bill_discount": {"discount_type": "Percentage", "discount_value": 5, "reason": "Festival offer"},
			"gross_total": 10000, "item_discount_total": 500, "bill_discount_amount": 475, "discount_total": 975,
			"scheme_item_discount_total": 0, "scheme_discount_amount": 0, "free_item_count": 0})
		invoice = self.asfsl.invoices(docstatus=0)[0]
		self.assertEqual((invoice["apply_discount_on"], invoice["discount_amount"], invoice["additional_discount_percentage"]), ("Net Total", 475, 0))
		self.assertEqual(invoice["items"][0]["price_list_rate"], 100)  # the selling price is kept
		confirm(txn.name, preview["preview_hash"])
		log = frappe.get_all(LOG, filters={"transaction": txn.name, "discount_scope": "Bill"}, fields=["*"])[0]
		self.assertEqual((log.discount_amount, log.original_value, log.discounted_value, log.discount_percentage, log.reason), (475, 9500, 9025, 5, "Festival offer"))

	def test_fixed_bill_discount_is_shared_in_proportion(self):
		lines, _ = self.spec_cart()
		name, preview = self.prepared(lines, off(100))
		self.assertTrue(preview["ready"], preview)
		by = self.sites(preview)
		# 100 x 900/1850 = 48.648.. and 100 x 950/1850 = 51.351..: largest remainder, never an equal split.
		self.assertEqual((by[ASFSL]["bill_discount_amount"], by[SAI]["bill_discount_amount"]), (48.65, 51.35))
		self.assertEqual((by[ASFSL]["net_total"], by[SAI]["net_total"]), (851.35, 898.65))
		self.assertEqual((self.asfsl.invoices(docstatus=0)[0]["discount_amount"], self.sai.invoices(docstatus=0)[0]["discount_amount"]), (48.65, 51.35))
		self.assertEqual(preview["discounts"]["bill_discount_amount"], 100)
		confirm(name, preview["preview_hash"])
		self.assertEqual(sorted(r.discount_amount for r in frappe.get_all(LOG, filters={"transaction": name, "discount_scope": "Bill"}, fields=["discount_amount"])),
			[48.65, 51.35])
		receipt = get_receipt(self.txn(name))
		self.assertEqual(receipt["discount_total"], 250)
		self.assertEqual(sorted(b["bill_discount_amount"] for b in receipt["businesses"]), [48.65, 51.35])

	def test_one_business_only_and_rounding_residual(self):
		name, preview = self.prepared([self.line(SAI, "CONN-B", 3)], off(10))
		self.assertEqual(self.sites(preview)[SAI]["bill_discount_amount"], 10)
		# A paisa between two equal bills: one site gets it, always the same one, and the total is exact.
		name, preview = self.prepared([self.line(ASFSL, "PIPE-A", 1), self.line(SAI, "CONN-B", 1, off(100))], off(0.01))
		by = self.sites(preview)
		self.assertEqual((by[ASFSL]["bill_discount_amount"], by[SAI]["bill_discount_amount"]), (0.01, 0))
		self.assertEqual(self.sai.invoices(docstatus=0)[-1].get("discount_amount"), 0)

	def test_allocation_rules(self):
		allocate = discount_service.allocate_bill
		self.assertEqual(allocate(Decimal("0.03"), {"A": 5, "B": 5, "C": 5}), {"A": Decimal("0.01"), "B": Decimal("0.01"), "C": Decimal("0.01")})
		self.assertEqual(allocate(Decimal("0.02"), {"C": 5, "B": 5, "A": 5}), {"A": Decimal("0.01"), "B": Decimal("0.01"), "C": Decimal("0.00")})
		got = allocate(Decimal("129.50"), {"A": 900, "B": 950})
		self.assertEqual((got["A"], got["B"]), (Decimal("63.00"), Decimal("66.50")))
		got = allocate(Decimal("11"), {"A": 1, "B": 10})
		self.assertEqual(sum(got.values()), 11)
		self.assertTrue(all(got[k] <= v for k, v in {"A": 1, "B": 10}.items()))
		with self.assertRaises(SanvidhiPOSError):
			allocate(Decimal("12"), {"A": 1, "B": 10})

	def test_cannot_exceed_eligible_or_apply_twice(self):
		lines, _ = self.spec_cart()
		with self.assertRaises(SanvidhiPOSError):
			self.sale(lines, off(1850.01))
		txn = self.sale(lines, off(1850))  # the whole bill after item discounts is the most
		self.assertEqual(txn.estimated_total, 0)
		txn = save_cart(PROFILE, lines, transaction=txn.name, bill_discount=off(100))
		for _ in range(2):  # reviewing again, or going back to the cart and again, never adds it twice
			preview = checkout_service.prepare(txn.name)
			self.assertEqual([self.sites(preview)[s]["bill_discount_amount"] for s in (ASFSL, SAI)], [48.65, 51.35])
		checkout_service.back_to_cart(txn.name)
		preview = checkout_service.prepare(txn.name)
		self.assertEqual(preview["discounts"]["bill_discount_amount"], 100)
		self.assertEqual([i["discount_amount"] for i in self.asfsl.invoices(docstatus=0) + self.sai.invoices(docstatus=0)], [48.65, 51.35])
		# Saving only the items keeps the cart's bill discount; an empty value removes it.
		checkout_service.back_to_cart(txn.name)
		self.assertEqual(save_cart(PROFILE, lines, transaction=txn.name).bill_discount_value, 100)
		txn = save_cart(PROFILE, lines, transaction=txn.name, bill_discount={})
		self.assertEqual((txn.bill_discount_type or None, txn.bill_discount_amount, txn.estimated_total), (None, 0, 1850))

	def test_site_prices_lower_than_the_estimate(self):
		lines, _ = self.spec_cart()
		txn = self.sale(lines, off(1500))
		self.asfsl.set_price("PIPE-A", 10)  # the site now sells it for 10: eligible 90 + 950 = 1040
		preview = checkout_service.prepare(txn.name)
		self.assertFalse(preview["ready"])
		self.assertIn("more than the bill", self.sites(preview)[ASFSL]["error"])

	def test_site_that_ignores_the_bill_discount_blocks(self):
		lines, _ = self.spec_cart()
		original = self.sai._set_value
		self.sai._set_value = lambda body: copy.deepcopy(self.sai._find_invoice(body["name"]))
		self.addCleanup(setattr, self.sai, "_set_value", original)
		name, preview = self.prepared(lines, off(100))
		self.assertFalse(preview["ready"])
		self.assertIn("bill discount: asked 51.35, site applied 0", self.sites(preview)[SAI]["error"])

	def test_site_without_write_permission_refuses_bill_discount(self):
		self.sai.invoice_permissions["write"] = 0
		lines, _ = self.spec_cart()
		name, preview = self.prepared(lines, off(100))
		self.assertFalse(preview["ready"])
		self.assertTrue(self.sites(preview)[SAI]["error"])
		name, preview = self.prepared(lines)  # a sale without a bill discount does not need it
		self.assertTrue(preview["ready"], preview)


class TestMultiBusinessGST(DiscountTestCase):
	def test_cgst_sgst_igst_multiple_rates_and_exempt(self):
		self.asfsl.gst_mode, self.asfsl.item_tax_rates = "intra", {"EXEMPT-1": 0}
		self.sai.gst_mode, self.sai.item_tax_rates = "inter", {"LOW-5": 5}
		lines = [self.line(ASFSL, "PIPE-A", 10, pct(10)), self.line(ASFSL, "EXEMPT-1", 1), self.line(SAI, "LOW-5", 2), self.line(SAI, "CONN-B", 5, off(50))]
		name, preview = self.prepared(lines, pct(10))
		self.assertTrue(preview["ready"], preview)
		a, s = self.sites(preview)[ASFSL], self.sites(preview)[SAI]
		# 415 shared on 1200 : 2950 -> 120 : 295. GST on what is left after the discount, per item rate.
		self.assertEqual((a["eligible_total"], a["bill_discount_amount"], a["net_total"], a["cgst"], a["sgst"], a["igst"], a["grand_total"]),
			(1200, 120, 1080, 72.9, 72.9, 0, 1225.8))
		self.assertEqual((s["eligible_total"], s["bill_discount_amount"], s["net_total"], s["cgst"], s["igst"], s["total_taxes"], s["grand_total"]),
			(2950, 295, 2655, 0, 243.9, 243.9, 2898.9))
		exempt = next(i for i in self.asfsl.invoices(docstatus=0)[0]["items"] if i["item_code"] == "EXEMPT-1")
		self.assertEqual((exempt["distributed_discount_amount"], exempt["net_amount"]), (30, 270))
		self.assertEqual(preview["totals_by_currency"]["INR"], 1226 + 2899)

	def test_partial_failure_and_retry_keep_the_shares(self):
		lines, _ = self.spec_cart()
		self.sai.fail("frappe.client.submit", "error417")
		name, preview = self.prepared(lines, off(100))
		status = confirm(name, preview["preview_hash"])
		self.assertEqual(status["status"], "Partially Completed")
		self.assertEqual(self.asfsl.invoices(docstatus=1)[0]["discount_amount"], 48.65)
		status = retry_service.retry_transaction(name)
		self.assertEqual(status["status"], "Completed")
		self.assertEqual([(i["discount_amount"], i["docstatus"]) for i in self.sai.invoices()], [(51.35, 1)])
		self.assertEqual(frappe.db.count(LOG, {"transaction": name, "discount_scope": "Bill"}), 2)

	def test_lost_draft_is_recreated_with_its_share(self):
		lines, _ = self.spec_cart()
		self.sai.fail("frappe.client.submit", "error500")
		name, preview = self.prepared(lines, off(100))
		confirm(name, preview["preview_hash"])
		self.sai.tables["Sales Invoice"].clear()  # the draft was deleted on the site
		status = retry_service.retry_transaction(name)
		self.assertEqual(status["status"], "Completed", status)
		invoice = self.sai.invoices(docstatus=1)[0]
		self.assertEqual((invoice["discount_amount"], invoice["grand_total"]), (51.35, frappe.db.get_value(BATCH, {"transaction": name, "site_connection": SAI}, "confirmed_grand_total")))


class TestDiscountPayments(DiscountTestCase):
	def test_cash_card_upi_and_due_on_discounted_invoices(self):
		self.asfsl.gst_mode, self.asfsl.item_tax_rates = "intra", {"EXEMPT-1": 0}
		self.sai.gst_mode, self.sai.item_tax_rates = "inter", {"LOW-5": 5}
		self.map_customer()
		session = self.open(cash=500)
		lines = [self.line(ASFSL, "PIPE-A", 10, pct(10)), self.line(ASFSL, "EXEMPT-1", 1), self.line(SAI, "LOW-5", 2), self.line(SAI, "CONN-B", 5, off(50))]
		name, preview = self.prepared(lines, pct(10), customer=self.customer, terminal=T1, user=CASHIER)
		self.assertTrue(preview["ready"], preview)
		status = checkout_service.confirm(name, preview["preview_hash"], "pay-1", [{"mode_of_payment": CASH, "amount": 1000},
			{"mode_of_payment": UPI, "amount": 500}, {"mode_of_payment": CARD, "amount": 625}], due_amount=2000)
		self.assertEqual(status["status"], "Completed")
		txn = self.txn(name)
		self.assertEqual((txn.invoice_total, txn.collected_amount, txn.due_amount), (4125, 2125, 2000))
		by_site = {}
		for p in txn.payments:
			if not payment_service.is_received(p):
				continue
			by_site[p.intended_site] = flt(by_site.get(p.intended_site, 0) + flt(p.amount), 2)
		# Shared on the invoices the sites calculated: 1226 and 2899.
		self.assertEqual(sum(by_site.values()), 2125)
		self.assertTrue(by_site[ASFSL] <= 1226 and by_site[SAI] <= 2899)
		self.assertEqual(by_site[ASFSL], flt(2125 * 1226 / 4125, 2))
		remaining = {b["site_connection"]: b["remaining"] for b in status["balances"]}
		self.assertEqual(flt(sum(remaining.values()), 2), 2000)
		self.assertEqual(self.fig(session.name)["cash_sales"], 1000)  # only cash reaches the drawer; discounts are not payments


class TestDiscountReturns(DiscountTestCase):
	def sold(self):
		self.asfsl.gst_mode = "intra"
		name, preview = self.prepared([self.line(ASFSL, "PIPE-A", 10, pct(10))], off(100))
		confirm(name, preview["preview_hash"])  # 900 - 100 = 800 + CGST 72 + SGST 72 = 944, paid in full
		return self.txn(name)

	def returned(self, sale, qty):
		ret = return_service.create_return(sale.name, [{"original_item": sale.items[0].name, "qty": qty}])
		preview = checkout_service.prepare(ret.name)
		self.assertTrue(preview["ready"], preview)
		confirm(ret.name, preview["preview_hash"])
		return self.txn(ret.name), self.asfsl.invoices(docstatus=1, is_return=1)[-1]

	def test_partial_then_full_return_gives_back_exactly_the_discount_and_gst(self):
		sale = self.sold()
		self.assertEqual(sale.items[0].remote_bill_discount, 100)
		self.asfsl.set_price("PIPE-A", 500)  # today's price plays no part
		ret, note = self.returned(sale, 4)
		self.assertEqual((note["items"][0]["rate"], note["items"][0]["amount"], note["discount_amount"], note["net_total"]), (90, -360, -40, -320))
		self.assertEqual(([t["tax_amount"] for t in note["taxes"]], note["grand_total"]), ([-28.8, -28.8], -377.6))
		self.assertEqual(ret.items[0].estimated_rate, 80)  # sold for 80 a unit after both discounts
		ret2, note2 = self.returned(self.txn(sale.name), 6)
		self.assertEqual((note2["discount_amount"], note2["net_total"], note2["grand_total"]), (-60, -480, -566.4))
		self.assertEqual(flt(note["net_total"] + note2["net_total"], 2), -800)
		self.assertEqual(flt(sum(t["tax_amount"] for n in (note, note2) for t in n["taxes"]), 2), -144)
		self.assertEqual(self.txn(sale.name).return_status, "Returned")

	def test_refund_never_exceeds_what_was_collected(self):
		sale = self.sold()
		ret, note = self.returned(sale, 4)
		with self.assertRaises(SanvidhiPOSError):
			self.pay(ret.name, [{"mode_of_payment": UPI, "amount": 379}])
		self.pay(ret.name, [{"mode_of_payment": UPI, "amount": 378}])
		self.assertEqual(flt(sum(flt(p.amount) for p in self.txn(ret.name).payments)), 378)


class TestDiscountSecurity(DiscountTestCase):
	def test_cashier_discounts_without_approval_and_the_server_decides_amounts(self):
		frappe.set_user(CASHIER)
		lines = [{"site_connection": ASFSL, "item_code": "PIPE-A", "qty": 1, "discount_type": "Percentage", "discount_value": 10,
			"rate": 1, "estimated_rate": 1, "line_discount": 999, "discount_amount": 999, "price_list_rate": 1}]
		cart = checkout_api.save_cart(PROFILE, json.dumps(lines), bill_discount=json.dumps({"discount_type": "Amount", "discount_value": 5,
			"amount": 9999, "reason": "Regular customer"}))
		item = cart["items"][0]
		self.assertEqual((item["estimated_rate"], item["line_discount"], item["discount_amount"], item["discount_percentage"]), (100, 10, 0, 10))
		self.assertEqual((cart["bill_discount_amount"], cart["estimated_total"], cart["bill_discount"]["reason"]), (5, 85, "Regular customer"))
		preview = checkout_service.prepare(cart["name"])
		self.assertTrue(preview["ready"], preview)
		self.assertEqual(self.sites(preview)[ASFSL]["net_total"], 85)
		confirm(cart["name"], preview["preview_hash"])
		with self.assertRaises(InvalidStateError):  # a completed sale cannot be changed
			checkout_api.save_cart(PROFILE, json.dumps(lines), transaction=cart["name"], bill_discount=json.dumps(off(50)))
		self.assertEqual(self.txn(cart["name"]).bill_discount_value, 5)

	def test_settings_and_audit_are_out_of_a_cashiers_reach(self):
		name, preview = self.prepared([self.line(ASFSL, "PIPE-A", 2, pct(10))], off(10))
		confirm(name, preview["preview_hash"])
		log = frappe.get_all(LOG, filters={"transaction": name}, pluck="name")[0]
		frappe.set_user(CASHIER)
		profile = frappe.get_doc("Sanvidhi POS Profile", PROFILE)
		profile.max_discount_percentage = 100
		with self.assertRaises(frappe.PermissionError):
			profile.save()
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc({"doctype": LOG, "transaction": name, "discount_scope": "Bill", "discount_amount": 1}).insert()
		self.assertFalse(frappe.has_permission(LOG, "read"))
		frappe.set_user(AUDITOR)
		self.assertTrue(frappe.has_permission(LOG, "read"))
		self.assertFalse(frappe.has_permission(LOG, "write"))
		frappe.set_user("Administrator")
		doc = frappe.get_doc(LOG, log)
		doc.discount_amount = 1
		with self.assertRaises(frappe.PermissionError):
			doc.save(ignore_permissions=True)
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc(LOG, log, ignore_permissions=True)
		frappe.set_user(NOBODY)
		with self.assertRaises(frappe.PermissionError):
			checkout_api.save_cart(PROFILE, json.dumps([self.line(ASFSL, "PIPE-A", 1, pct(10))]))


class TestDiscountsOnRealERPNext(SanvidhiTestCase):
	"""The discount fields against ERPNext itself, on this site and rolled back: a fake site cannot prove them."""

	connect_sites = False

	def setUp(self):
		super().setUp()
		company = frappe.db.get_value("Company", {"default_currency": "INR"}, ["name", "default_receivable_account"], as_dict=True)
		tax_account = company and frappe.db.get_value("Account", {"company": company.name, "account_type": "Tax", "is_group": 0})
		if not company or not company.default_receivable_account or not tax_account:
			self.skipTest("no configured ERPNext company with a tax account on this site")
		self.company, self.tax_account = company, tax_account
		self.income = frappe.db.get_value("Account", {"company": company.name, "root_type": "Income", "is_group": 0})
		self.cost_center = frappe.db.get_value("Cost Center", {"company": company.name, "is_group": 0})
		self.price_list = frappe.db.get_value("Price List", {"selling": 1, "enabled": 1})
		group = frappe.db.get_value("Item Group", {"is_group": 0})
		exempt = frappe.get_doc({"doctype": "Item Tax Template", "title": "SPOS Exempt", "company": company.name,
			"taxes": [{"tax_type": tax_account, "tax_rate": 0}]}).insert().name
		for code, price, template in (("SPOS-PIPE", 100, None), ("SPOS-CONN", 200, None), ("SPOS-EXEMPT", 300, exempt)):
			frappe.get_doc({"doctype": "Item", "item_code": code, "item_group": group, "stock_uom": "Nos", "is_stock_item": 0,
				"taxes": [{"item_tax_template": template}] if template else []}).insert()
			frappe.get_doc({"doctype": "Item Price", "item_code": code, "price_list": self.price_list, "price_list_rate": price}).insert()

	def taxes(self, kind, inclusive=0):
		heads = (("CGST", 9), ("SGST", 9)) if kind == "intra" else (("IGST", 18),)
		return [{"charge_type": "On Net Total", "account_head": self.tax_account, "description": h, "rate": r, "cost_center": self.cost_center,
			"included_in_print_rate": inclusive} for h, r in heads]

	def draft(self, rows, kind="intra", inclusive=0):
		conn = frappe._dict(company=self.company.name, selling_price_list=self.price_list, update_stock=0, default_warehouse=None, taxes_and_charges=None)
		batch = frappe._dict(remote_customer=self.customer, idempotency_key="spos-discount-test")
		payload = remote.build_sale_payload(conn, batch, rows, "SPOS-DISCOUNT-TEST")
		for line in payload["items"]:
			self.assertFalse({"rate", "price_list_rate", "amount"} & set(line))
			line.update(income_account=self.income, cost_center=self.cost_center)
		payload.update(posting_date=today(), due_date=today(), debit_to=self.company.default_receivable_account, taxes=self.taxes(kind, inclusive))
		doc = frappe.get_doc(frappe.parse_json(frappe.as_json(payload))).insert()
		return frappe.parse_json(frappe.as_json(doc.as_dict()))

	def rows(self):
		r = [frappe._dict(item_code="SPOS-PIPE", qty=10, uom="Nos", discount_type="Percentage", discount_percentage=10, discount_amount=0),
			frappe._dict(item_code="SPOS-CONN", qty=5, uom="Nos", discount_type="Amount", discount_percentage=0, discount_amount=10),
			frappe._dict(item_code="SPOS-EXEMPT", qty=1, uom="Nos", discount_type=None, discount_percentage=0, discount_amount=0)]
		return r

	def test_item_and_bill_discounts_gst_and_partial_return(self):
		import frappe.client

		rows = self.rows()
		doc = self.draft(rows)
		for row, item in zip(rows, sorted(doc["items"], key=lambda i: i["idx"])):
			row.remote_item_row = item["name"]
		summary = remote.summarize(doc)
		discount_service.verify_sale("Local", rows, summary["items"], summary["discount_amount"], 0)
		self.assertEqual((summary["total"], summary["net_total"]), (2150, 2150))  # 900 + 950 + 300, before the bill discount

		share = discount_service.allocate_bill(Decimal("215"), {"local": summary["net_total"]})["local"]
		doc = frappe.parse_json(frappe.as_json(frappe.client.set_value("Sales Invoice", doc["name"], discount_service.bill_fields(share))))
		summary = remote.summarize(doc)
		discount_service.verify_sale("Local", rows, summary["items"], summary["discount_amount"], share)
		self.assertEqual((summary["discount_amount"], summary["net_total"]), (215, 1935))
		items = {i["item_code"]: i for i in summary["items"]}
		self.assertEqual((items["SPOS-PIPE"]["price_list_rate"], items["SPOS-PIPE"]["rate"], items["SPOS-CONN"]["discount_amount"], items["SPOS-CONN"]["rate"]),
			(100, 90, 10, 190))
		# GST on the net after the discount; the exempt item (its Item Tax Template at 0%) carries none.
		taxable = flt(items["SPOS-PIPE"]["net_amount"] + items["SPOS-CONN"]["net_amount"], 2)
		self.assertEqual([round(t["tax_amount"], 2) for t in summary["taxes"]], [round(taxable * 0.09, 2)] * 2)
		self.assertEqual(flt(summary["grand_total"], 2), flt(summary["net_total"] + summary["total_taxes"], 2))

		invoice = frappe.get_doc("Sales Invoice", doc["name"])
		invoice.submit()

		class Local:
			def call(self, method, operation=None, **kwargs):
				return frappe.parse_json(frappe.as_json(frappe.get_attr(method)(**kwargs).as_dict()))

		pipe = next(i for i in invoice.items if i.item_code == "SPOS-PIPE")
		plain = Local().call("erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return", source_name=invoice.name)
		self.assertEqual(flt(plain["discount_amount"]), -215)  # ERPNext alone would give the whole discount back on any return
		given = Decimal(str(pipe.distributed_discount_amount)) * 4 / 10
		payload = remote.build_return_payload(Local(), frappe._dict(name="local"), frappe._dict(return_against_invoice=invoice.name, idempotency_key="spos-ret"),
			[{"remote_item_row": pipe.name, "qty": 4}], "SPOS-RET-TEST", bill_discount=given.quantize(Decimal("0.01")))
		note = frappe.get_doc(frappe.parse_json(frappe.as_json(payload))).insert()
		self.assertEqual((flt(note.items[0].rate), flt(note.items[0].amount)), (90, -360))
		self.assertEqual(flt(note.discount_amount), -flt(given, 2))
		self.assertEqual(flt(note.net_total), flt(-360 + flt(given, 2), 2))
		self.assertEqual([flt(t.tax_amount_after_discount_amount, 2) for t in note.taxes], [flt(note.net_total * 0.09, 2)] * 2)

	def test_igst_and_inclusive_tax(self):
		import frappe.client

		for kind, inclusive in (("inter", 0), ("intra", 1)):
			with self.subTest(kind=kind, inclusive=inclusive):
				rows = self.rows()[:2]
				doc = self.draft(rows, kind, inclusive)
				for row, item in zip(rows, sorted(doc["items"], key=lambda i: i["idx"])):
					row.remote_item_row = item["name"]
				eligible = remote.summarize(doc)["net_total"]
				share = discount_service.allocate_bill(discount_service.bill_amount(frappe._dict(allow_discount=1, max_discount_percentage=100, name="p"),
					"Percentage", 5, eligible), {"x": eligible})["x"]
				doc = frappe.parse_json(frappe.as_json(frappe.client.set_value("Sales Invoice", doc["name"], discount_service.bill_fields(share))))
				summary = remote.summarize(doc)
				discount_service.verify_sale("Local", rows, summary["items"], summary["discount_amount"], share)
				self.assertEqual(flt(summary["net_total"], 2), flt(eligible - float(share), 2))
				self.assertEqual(len(summary["taxes"]), 1 if kind == "inter" else 2)
				self.assertEqual(flt(summary["grand_total"], 2), flt(summary["net_total"] + summary["total_taxes"], 2))
