# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Dashboard figures: correct day boundaries, only confirmed checkouts, credit notes reduce sales,
recovery and review counts, and the cashier's own scope."""

import frappe
from frappe.utils import add_days, add_to_date, flt, getdate, now_datetime, today

from sanvidhi_pos.api import pos
from sanvidhi_pos.services import checkout_service, dashboard_service, return_service
from sanvidhi_pos.services.cart_service import save_cart
from sanvidhi_pos.tests.test_counter import CounterTestCase, counted
from sanvidhi_pos.services import counter_service
from sanvidhi_pos.tests.utils import ASFSL, AUDITOR, CASHIER, OTHER_CASHIER, PROFILE, SAI, SanvidhiTestCase, confirm

TXN = "Sanvidhi POS Transaction"
BATCH = "Sanvidhi Invoice Batch"


def inr(rows):
	return flt(sum(r["amount"] for r in rows if r["currency"] == "INR"), 2)


def batches(txn_name):
	return frappe.get_all(BATCH, filters={"transaction": txn_name}, pluck="name")


class TestDashboardFigures(SanvidhiTestCase):
	def sale(self, user=CASHIER, lines=None):
		frappe.set_user(user)
		txn = save_cart(PROFILE, lines or [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 2}])
		self.checkout(txn.name)
		frappe.set_user("Administrator")
		return self.txn(txn.name)

	def setUp(self):
		super().setUp()
		# A development site may have its own sales: every figure is compared with what was there before.
		frappe.set_user("Administrator")
		self.yesterday = add_days(getdate(today()), -1)
		self.before = dashboard_service.get_dashboard()
		self.before_yesterday = dashboard_service.get_dashboard(day=self.yesterday)

	def added(self, d, key, before=None):
		"""How much a figure grew since the test started."""
		old, new = (before or self.before)["kpis"][key], d["kpis"][key]
		return flt(inr(new) - inr(old), 2) if key == "sales_today" else new - old

	def test_only_confirmed_checkouts_are_transactions(self):
		sale = self.sale()
		frappe.set_user(CASHIER)
		save_cart(PROFILE, [{"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}])  # a draft cart: not a transaction
		pending = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "FERT-001", "qty": 1}])
		checkout_service.prepare(pending.name)  # reviewed but never confirmed
		checkout_service.cancel(pending.name)
		frappe.set_user("Administrator")

		d = dashboard_service.get_dashboard()
		self.assertEqual(self.added(d, "transactions_today"), 1)
		self.assertEqual(self.added(d, "completed_today"), 1)
		self.assertEqual(d["local"]["transactions_today"] - self.before["local"]["transactions_today"], 1)
		self.assertEqual(self.txn(sale.name).status, "Completed")

	def test_sales_dated_by_invoice_submission(self):
		sale = self.sale()
		grand = flt(frappe.db.get_value(BATCH, batches(sale.name)[0], "rounded_total"))
		d = dashboard_service.get_dashboard()
		self.assertEqual(self.added(d, "sales_today"), grand)
		self.assertEqual(self.added(d, "invoices_today"), 1)

		# The same invoice submitted yesterday is yesterday's sale, even though the cart is from today.
		yesterday = self.yesterday
		frappe.db.set_value(BATCH, batches(sale.name)[0], "submitted_on", add_to_date(yesterday, hours=23, minutes=59), update_modified=False)
		frappe.db.set_value(TXN, sale.name, "confirmed_on", add_to_date(yesterday, hours=23, minutes=58), update_modified=False)
		d = dashboard_service.get_dashboard()
		self.assertEqual(d["kpis"]["sales_today"], self.before["kpis"]["sales_today"])
		self.assertEqual(self.added(d, "transactions_today"), 0)
		d_yesterday = dashboard_service.get_dashboard(day=yesterday)
		self.assertEqual(self.added(d_yesterday, "sales_today", self.before_yesterday), grand)
		self.assertEqual(self.added(d_yesterday, "transactions_today", self.before_yesterday), 1)

	def test_cart_created_yesterday_confirmed_today_counts_today(self):
		frappe.set_user(CASHIER)
		txn = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}])
		frappe.set_user("Administrator")
		frappe.db.set_value(TXN, txn.name, "creation", add_days(now_datetime(), -1), update_modified=False)
		frappe.set_user(CASHIER)
		self.checkout(txn.name)
		frappe.set_user("Administrator")
		self.assertEqual(self.added(dashboard_service.get_dashboard(), "transactions_today"), 1)

	def test_credit_notes_reduce_net_sales(self):
		sale = self.sale(lines=[{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 2}])
		line = sale.items[0]
		ret = return_service.create_return(sale.name, [{"original_item": line.name, "qty": 1}])
		preview = checkout_service.prepare(ret.name)
		confirm(ret.name, preview["preview_hash"])

		sale_total = flt(frappe.get_value(BATCH, {"transaction": sale.name}, "rounded_total"))
		credit_total = flt(frappe.get_value(BATCH, {"transaction": ret.name}, "rounded_total"))
		self.assertLess(credit_total, 0, "ERPNext credit notes are negative")
		d = dashboard_service.get_dashboard()
		site = next(s for s in d["site_totals"] if s["site_connection"] == ASFSL)
		self.assertEqual((site["invoices"], site["credit_notes"]), (1, 1))
		self.assertEqual(site["sales"], sale_total)
		self.assertEqual(site["returns"], credit_total)
		self.assertEqual(site["net"], flt(sale_total + credit_total, 2))
		self.assertEqual(self.added(d, "sales_today"), flt(sale_total + credit_total, 2))
		self.assertLess(self.added(d, "sales_today"), sale_total)

	def test_partial_checkout_and_recovery_counts(self):
		self.sai.fail("frappe.client.submit", "error417")
		txn = self.mixed_cart()
		self.checkout(txn.name)
		self.assertEqual(self.txn(txn.name).status, "Partially Completed")

		d = dashboard_service.get_dashboard()
		self.assertEqual(self.added(d, "partially_completed"), 1)
		self.assertEqual(self.added(d, "pending_recovery"), 1)
		self.assertGreaterEqual(self.added(d, "failed_operations_today"), 1)
		self.assertEqual(self.added(d, "invoices_today"), 1)  # only ASFSL invoiced

	def test_cashier_sees_only_own_figures(self):
		self.sale(user=CASHIER)
		self.sale(user=OTHER_CASHIER, lines=[{"site_connection": SAI, "item_code": "SEED-001", "qty": 1}])

		frappe.set_user(CASHIER)
		mine = pos.get_dashboard()
		self.assertEqual(mine["scope"], "mine")
		self.assertEqual(mine["kpis"]["transactions_today"], 1)
		self.assertEqual([s["site_connection"] for s in mine["site_totals"]], [ASFSL])
		self.assertTrue(all(t["name"] for t in mine["recent_transactions"]))
		self.assertEqual({frappe.db.get_value(TXN, t["name"], "cashier") for t in mine["recent_transactions"]}, {CASHIER})

		frappe.set_user(AUDITOR)
		everyone = pos.get_dashboard()
		self.assertEqual(everyone["scope"], "all")
		self.assertEqual(self.added(everyone, "transactions_today"), 2)
		# A development site may have its own businesses next to the two fake ones.
		enabled = {"enabled": 1}
		self.assertEqual(everyone["kpis"]["businesses_enabled"], frappe.db.count("Sanvidhi Site Connection", enabled))
		self.assertEqual(everyone["kpis"]["businesses_connected"],
			frappe.db.count("Sanvidhi Site Connection", {**enabled, "connection_status": "Connected"}))
		self.assertGreaterEqual(everyone["kpis"]["businesses_connected"], 2)

	def test_no_credentials_in_dashboard(self):
		frappe.set_user(AUDITOR)
		text = frappe.as_json(pos.get_dashboard())
		for secret in ("asfsl-secret", "sai-secret", "asfsl-key", "sai-key", "api_secret", "api_key"):
			self.assertNotIn(secret, text)


class TestDashboardCash(CounterTestCase):
	def kpis(self):
		frappe.set_user("Administrator")
		return dashboard_service.get_dashboard()["kpis"]

	def test_cash_variance_pending_review(self):
		before = self.kpis()  # a development site may have its own counter sessions
		s = self.open(cash=1000)
		counter_service.close_session(s.name, counted(980), "₹20 short")
		matched = self.open(terminal="SPOS-T2", cash=500)
		counter_service.close_session(matched.name, counted(500))
		frappe.set_user("Administrator")
		k = dashboard_service.get_dashboard()["kpis"]
		self.assertEqual(k["sessions_pending_review"] - before["sessions_pending_review"], 2)
		self.assertEqual(k["cash_pending_review"] - before["cash_pending_review"], 1)  # only the session with a variance
		self.assertEqual(k["open_counters"], before["open_counters"])

		frappe.set_user("spos-manager@example.test")
		counter_service.review_session(s.name, "Checked")
		frappe.set_user("Administrator")
		self.assertEqual(self.kpis()["cash_pending_review"], before["cash_pending_review"])

	def test_open_counters_scoped(self):
		before = self.kpis()["open_counters"]
		self.open(cash=100)
		self.assertEqual(self.kpis()["open_counters"], before + 1)
		self.assertEqual(dashboard_service.get_dashboard(cashier=OTHER_CASHIER)["kpis"]["open_counters"], 0)
		self.assertEqual(dashboard_service.get_dashboard(cashier=CASHIER)["kpis"]["open_counters"], 1)
