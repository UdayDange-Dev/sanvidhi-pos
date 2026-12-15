# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Payment methods, payments taken at confirmation, statuses, settlement and payment accounts per business."""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, today

from sanvidhi_pos.api import checkout as checkout_api
from sanvidhi_pos.api import connections as connections_api
from sanvidhi_pos.api.counters import payment_modes
from sanvidhi_pos.api.transactions import get_transaction, search_transactions
from sanvidhi_pos.integrations.connection_service import test_connection as run_connection_test
from sanvidhi_pos.services import checkout_service, counter_service, payment_service, retry_service, return_service
from sanvidhi_pos.services.cart_service import save_cart
from sanvidhi_pos.services.receipt_service import get_receipt
from sanvidhi_pos.tests.test_counter import MOVEMENT, SESSION, T1, CounterTestCase, counted
from sanvidhi_pos.tests.utils import ASFSL, AUDITOR, CASH, CASHIER, MANAGER, PROFILE, SAI, UPI, SanvidhiTestCase, confirm
from sanvidhi_pos.utils import payment_methods
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError

PAYMENT = "Sanvidhi POS Payment"
CONN = "Sanvidhi Site Connection"
MODE = "Mode of Payment"
LEGACY = payment_service.LEGACY_RECORDED


def use_default_methods():
	settings = frappe.get_single("Sanvidhi POS Settings")
	settings.set("payment_methods", [])
	settings.save(ignore_permissions=True)
	payment_methods.seed_defaults()


class TestPaymentMethods(SanvidhiTestCase):
	connect_sites = False

	def test_default_methods(self):
		use_default_methods()
		methods = payment_modes()
		self.assertEqual([m["name"] for m in methods], ["Cash", "UPI", "Debit Card", "Credit Card", "Bank Transfer"])
		self.assertEqual([m["name"] for m in methods if m["is_cash"]], ["Cash"])
		self.assertEqual([m["name"] for m in methods if not m["require_reference"]], ["Cash"])

	def test_seeding_never_overwrites(self):
		use_default_methods()
		settings = frappe.get_single("Sanvidhi POS Settings")
		settings.payment_methods[1].enabled = 0
		settings.save(ignore_permissions=True)
		payment_methods.seed_defaults()
		self.assertNotIn("UPI", [m["name"] for m in payment_modes()])

	def test_settings_validation(self):
		settings = frappe.get_single("Sanvidhi POS Settings")
		settings.append("payment_methods", {"mode_of_payment": CASH, "enabled": 1})
		with self.assertRaises(frappe.ValidationError):  # listed twice
			settings.save()
		settings.reload()
		for row in settings.payment_methods:
			row.enabled = 0
		with self.assertRaises(frappe.ValidationError):  # none left
			settings.save()

	def test_wire_transfer_rename_keeps_history(self):
		if frappe.db.exists(MODE, "Bank Transfer"):
			frappe.rename_doc(MODE, "Bank Transfer", "SPOS Other Transfer", show_alert=False)
		frappe.get_doc({"doctype": MODE, "mode_of_payment": "Wire Transfer", "type": "Bank", "enabled": 1}).insert()
		row = frappe.get_doc({"doctype": PAYMENT, "parent": "SPOS-OLD", "parenttype": "Sanvidhi POS Transaction", "parentfield": "payments",
			"mode_of_payment": "Wire Transfer", "amount": 8, "reference_no": "NEFT-1", "status": LEGACY})
		row.db_insert()
		payment_methods.rename_wire_transfer()
		self.assertFalse(frappe.db.exists(MODE, "Wire Transfer"))
		after = frappe.db.get_value(PAYMENT, row.name, ["mode_of_payment", "amount", "reference_no", "status"])
		self.assertEqual(after, ("Bank Transfer", 8, "NEFT-1", LEGACY))
		payment_methods.rename_wire_transfer()  # nothing left to do


class PaymentTestCase(CounterTestCase):
	def prepared(self, lines=None, user=CASHIER):
		"""Default: ASFSL SEED-001 x2 = 236."""
		frappe.set_user(user)
		txn = save_cart(PROFILE, lines or [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 2}], terminal=T1)
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		return txn.name, preview["preview_hash"]

	def two_businesses(self):
		"""ASFSL 118 and SAI 94 (94.40 rounded)."""
		return self.prepared([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}, {"site_connection": SAI, "item_code": "SEED-001", "qty": 1}])

	def rows(self, name):
		return self.txn(name).payments


class TestPaymentAtConfirmation(PaymentTestCase):
	def test_cash_80_upi_8_on_an_88_invoice(self):
		self.asfsl.add_item("ITEM-88", 74.58, stock=5)  # 74.58 + 18% = 88.00
		from sanvidhi_pos.services.product_service import sync_site_products

		frappe.set_user("Administrator")
		sync_site_products(ASFSL)
		s = self.open(cash=2871)
		name, h = self.prepared([{"site_connection": ASFSL, "item_code": "ITEM-88", "qty": 1}])
		checkout_service.confirm(name, h, "r1", [{"mode_of_payment": CASH, "amount": 80}, {"mode_of_payment": UPI, "amount": 8, "reference_no": "UPI-8"}])
		txn = self.txn(name)
		self.assertEqual((txn.status, flt(txn.invoice_total), txn.payment_status), ("Completed", 88, "Recorded"))
		f = self.fig(s.name)
		self.assertEqual((f["cash_sales"], f["expected_cash"], f["non_cash_total"]), (80, 2951, 8))

	def test_only_cash_reaches_the_drawer(self):
		use_default_methods()
		s = self.open(cash=1000)
		for mode in ("UPI", "Debit Card", "Credit Card", "Bank Transfer"):
			name, h = self.prepared()
			checkout_service.confirm(name, h, mode, [{"mode_of_payment": mode, "amount": 236, "reference_no": f"REF-{mode}"}])
			with self.subTest(mode=mode):
				self.assertEqual(self.fig(s.name)["expected_cash"], 1000)
		name, h = self.prepared()
		checkout_service.confirm(name, h, "cash", [{"mode_of_payment": "Cash", "amount": 236}])
		self.assertEqual((self.fig(s.name)["expected_cash"], self.fig(s.name)["non_cash_total"]), (1236, 944))

	def test_total_must_equal_the_invoice(self):
		self.open()
		name, h = self.prepared()
		for bad in ([], [{"mode_of_payment": CASH, "amount": 235.99}], [{"mode_of_payment": CASH, "amount": 237}],
			[{"mode_of_payment": CASH, "amount": 200}, {"mode_of_payment": UPI, "amount": 30}], None):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				checkout_service.confirm(name, h, "r", bad)
		self.assertEqual(self.txn(name).status, "Pending")
		self.assertFalse(self.asfsl.invoices(docstatus=1))  # nothing was invoiced on credit

	def test_split_per_business_is_required(self):
		self.open()
		name, h = self.two_businesses()
		for bad in ([{"mode_of_payment": CASH, "amount": 212}],  # no business
			[{"mode_of_payment": CASH, "amount": 212, "intended_site": ASFSL}],  # one pays for both
			[{"mode_of_payment": CASH, "amount": 100, "intended_site": ASFSL}, {"mode_of_payment": CASH, "amount": 112, "intended_site": SAI}]):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				checkout_service.confirm(name, h, "r", bad)
		status = checkout_service.confirm(name, h, "r", [{"mode_of_payment": CASH, "amount": 100, "intended_site": ASFSL},
			{"mode_of_payment": UPI, "amount": 18, "intended_site": ASFSL}, {"mode_of_payment": CASH, "amount": 94, "intended_site": SAI}])
		self.assertEqual(status["status"], "Completed")
		self.assertEqual({b["site_connection"]: b["cash_sales"] for b in self.fig(self.rows(name)[0].counter_session)["cash_by_business"]}, {ASFSL: 100, SAI: 94})

	def test_transaction_id_required_for_digital_methods(self):
		use_default_methods()
		self.open()
		name, h = self.prepared()
		for mode in ("UPI", "Debit Card", "Credit Card", "Bank Transfer"):
			with self.subTest(mode=mode), self.assertRaises(SanvidhiPOSError):
				checkout_service.confirm(name, h, "r", [{"mode_of_payment": mode, "amount": 236, "reference_no": "  "}])
		with self.assertRaises(SanvidhiPOSError):  # exists in ERPNext, not offered at the POS
			checkout_service.confirm(name, h, "r", [{"mode_of_payment": "Cheque", "amount": 236, "reference_no": "1"}])

	def test_failed_attempt_is_kept_but_not_counted(self):
		s = self.open(cash=100)
		name, h = self.prepared()
		checkout_service.confirm(name, h, "r", [{"mode_of_payment": UPI, "amount": 236, "status": "Failed", "reference_no": "DECLINED"},
			{"mode_of_payment": CASH, "amount": 236, "status": "Failed"}, {"mode_of_payment": CASH, "amount": 236}])
		self.assertEqual([r.status for r in self.rows(name)], ["Failed", "Failed", "Recorded"])
		f = self.fig(s.name)
		self.assertEqual((f["cash_sales"], f["non_cash_total"], f["uncounted"]), (236, 0, []))
		self.assertEqual(len(get_receipt(self.txn(name))["payments"]), 1)

	def test_pending_payment_blocks_confirmation_and_survives_a_reload(self):
		s = self.open(cash=100)
		name, h = self.prepared()
		self.pay(name, [{"mode_of_payment": CASH, "amount": 36}, {"mode_of_payment": UPI, "amount": 200, "status": "Pending"}])
		with self.assertRaises(SanvidhiPOSError):
			checkout_service.confirm(name, h, "r")
		saved = checkout_api.get_preview(name)["payments"]
		self.assertEqual([(p["mode_of_payment"], p["status"]) for p in saved], [(CASH, "Recorded"), (UPI, "Pending")])
		self.assertEqual(self.fig(s.name)["expected_cash"], 100)  # not a sale yet
		saved[1].update(status="Recorded", reference_no="UPI-1")
		checkout_service.confirm(name, h, "r", saved)
		self.assertEqual(self.fig(s.name)["expected_cash"], 136)

	def test_double_click_records_once(self):
		s = self.open(cash=0)
		name, h = self.prepared()
		payments = [{"mode_of_payment": CASH, "amount": 236}]
		checkout_service.confirm(name, h, "same", payments)
		checkout_service.confirm(name, h, "same", payments)
		with self.assertRaises(InvalidStateError):
			checkout_service.confirm(name, h, "other", payments)
		self.assertEqual(len(self.rows(name)), 1)
		self.assertEqual(self.fig(s.name)["cash_sales"], 236)

	def test_retry_after_a_timeout_keeps_one_set_of_payments(self):
		s = self.open(cash=0)
		name, h = self.prepared()
		self.asfsl.fail("frappe.client.submit", "timeout_after")  # submitted, but the answer was lost
		self.assertEqual(checkout_service.confirm(name, h, "r", [{"mode_of_payment": CASH, "amount": 236}])["status"], "Failed")
		self.assertEqual((self.fig(s.name)["cash_sales"], [u["amount"] for u in self.fig(s.name)["uncounted"]]), (0, [236]))
		frappe.set_user(MANAGER)
		self.assertEqual(retry_service.retry_transaction(name)["status"], "Completed")
		self.assertEqual((len(self.rows(name)), self.fig(s.name)["cash_sales"], len(self.asfsl.invoices(docstatus=1))), (1, 236, 1))

	def test_cash_completed_after_closing_is_reported(self):
		s = self.open(cash=100)
		name, h = self.prepared()
		self.asfsl.fail("frappe.client.submit", "error417")
		checkout_service.confirm(name, h, "r", [{"mode_of_payment": CASH, "amount": 236}])
		counter_service.close_session(s.name, counted(100))
		self.assertEqual(counter_service.session_view(s.name)["summary"]["late_cash"], 0)
		frappe.set_user(MANAGER)
		retry_service.retry_transaction(name)
		view = counter_service.session_view(s.name)
		self.assertEqual((view["summary"]["late_cash"], view["summary"]["expected_cash"]), (236, 100))  # frozen figures unchanged

	def test_reused_transaction_id_is_a_warning(self):
		self.open()
		name, h = self.prepared()
		checkout_service.confirm(name, h, "r", [{"mode_of_payment": UPI, "amount": 236, "reference_no": "UPI-77"}])
		again, h2 = self.prepared()
		payments = [{"mode_of_payment": UPI, "amount": 236, "reference_no": "upi-77"}]
		self.assertEqual([d["transaction"] for d in checkout_api.duplicate_references(again, payments)], [name])
		self.assertEqual(checkout_api.duplicate_references(again, [{"mode_of_payment": UPI, "amount": 1, "reference_no": "NEW"}]), [])
		self.assertEqual(len(checkout_api.duplicate_references(again, [{"mode_of_payment": UPI, "reference_no": "A"}] * 2)), 1)
		self.assertEqual(checkout_service.confirm(again, h2, "r2", payments)["status"], "Completed")

	def test_nothing_is_posted_to_a_business(self):
		self.open()
		name, h = self.two_businesses()
		confirm(name, h)
		self.assertEqual({r.posting_status for r in self.rows(name)}, {"Not Posted"})
		self.assertFalse([r for r in self.net.requests if "Payment Entry" in str(r["data"]) or "Payment%20Entry" in r["url"]])
		self.assertTrue(all(i["outstanding_amount"] for i in self.asfsl.invoices(docstatus=1) + self.sai.invoices(docstatus=1)))


class TestCorrectionsAndHistory(PaymentTestCase):
	def sold(self, payments):
		name, h = self.prepared()
		checkout_service.confirm(name, h, "r", payments)
		return name

	def test_correction_must_add_up_and_is_logged(self):
		s = self.open(cash=0)
		name = self.sold([{"mode_of_payment": CASH, "amount": 236}])
		with self.assertRaises(SanvidhiPOSError):
			self.pay(name, [{"mode_of_payment": CASH, "amount": 200}])
		self.pay(name, [{"mode_of_payment": CASH, "amount": 200}, {"mode_of_payment": UPI, "amount": 36}])
		self.assertEqual((self.fig(s.name)["cash_sales"], self.fig(s.name)["non_cash_total"]), (200, 36))
		log = frappe.get_all("Sanvidhi Operation Log", filters={"transaction_ref": name, "operation": "Payments Corrected"}, pluck="message")
		self.assertEqual(len(log), 1)
		self.assertIn(f"{CASH} 236.0", log[0])

	def test_payment_from_before_statuses(self):
		s = self.open(cash=0)
		name = self.sold([{"mode_of_payment": CASH, "amount": 236}])
		row = self.rows(name)[0]
		frappe.db.set_value(PAYMENT, row.name, {"status": LEGACY, "posting_status": None, "intended_site": None})
		frappe.db.set_value("Sanvidhi POS Transaction", name, "payment_status", LEGACY)
		self.assertEqual(self.fig(s.name)["cash_sales"], 236)
		self.assertEqual([(b["site_connection"], b["cash_sales"]) for b in self.fig(s.name)["cash_by_business"]], [(None, 236)])
		data = get_transaction(name)
		self.assertEqual((data["payments"][0]["status"], data["payments"][0]["posting_status"], data["doc"]["payment_status"]), ("Recorded", "Not Posted", "Recorded"))
		self.assertEqual(next(r for r in search_transactions()["rows"] if r.name == name).payment_status, "Recorded")
		self.txn(name).save(ignore_permissions=True)  # the old value is still accepted ...
		self.assertEqual(frappe.db.get_value(PAYMENT, row.name, "status"), LEGACY)  # ... and not rewritten

	def test_refund_affects_the_drawer_only_in_cash(self):
		s = self.open(cash=500)
		name = self.sold([{"mode_of_payment": CASH, "amount": 236}])
		frappe.set_user(MANAGER)
		for cash, upi in ((0, 118), (118, 0)):
			ret = return_service.create_return(name, [{"original_item": self.txn(name).items[0].name, "qty": 1}])
			confirm(ret.name, checkout_service.prepare(ret.name)["preview_hash"])
			rows = [{"mode_of_payment": m, "amount": a} for m, a in ((CASH, cash), (UPI, upi)) if a]
			with self.assertRaises(SanvidhiPOSError):
				self.pay(ret.name, [{**rows[0], "amount": 118.5}])
			self.pay(ret.name, rows)
			with self.subTest(cash=cash):
				self.assertEqual((self.fig(s.name)["cash_refunds"], self.fig(s.name)["expected_cash"]), (cash, 736 - cash))


class TestSettlement(PaymentTestCase):
	def sold(self):
		self.session = self.open(cash=100)
		name, h = self.prepared()
		checkout_service.confirm(name, h, "r", [{"mode_of_payment": CASH, "amount": 200}, {"mode_of_payment": UPI, "amount": 36, "reference_no": "UPI-1"}])
		cash, upi = self.rows(name)
		return name, cash.name, upi.name

	def test_only_managers_settle(self):
		name, _cash, upi = self.sold()
		for user in (CASHIER, AUDITOR):
			frappe.set_user(user)
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				payment_service.settle(name, upi, "BANK-1")
			self.assertFalse(get_transaction(name)["can_settle"])

	def test_digital_payment_needs_evidence(self):
		name, _cash, upi = self.sold()
		frappe.set_user(MANAGER)
		for ref, day in ((None, None), ("B", add_days(today(), 1)), ("B", add_days(today(), -1))):
			with self.subTest(ref=ref, day=day), self.assertRaises(SanvidhiPOSError):
				payment_service.settle(name, upi, ref, day)
		txn = payment_service.settle(name, upi, "BANK-1")
		self.assertEqual(txn.payment_status, "Partly Settled")
		row = self.rows(name)[1]
		self.assertEqual((row.status, row.settled_by, row.settlement_reference, row.posting_status), ("Settled", MANAGER, "BANK-1", "Not Posted"))
		with self.assertRaises(InvalidStateError):  # twice
			payment_service.settle(name, upi, "BANK-2")
		with self.assertRaises(InvalidStateError):  # no longer replaceable
			self.pay(name, [{"mode_of_payment": CASH, "amount": 236}])

	def test_cash_needs_a_closed_and_reviewed_counter(self):
		name, cash, upi = self.sold()
		frappe.set_user(MANAGER)
		with self.assertRaises(InvalidStateError):  # counter still open
			payment_service.settle(name, cash)
		counter_service.close_session(self.session.name, counted(300))
		with self.assertRaises(InvalidStateError):  # counted, not reviewed
			payment_service.settle(name, cash)
		counter_service.review_session(self.session.name, "Counted again")
		before = frappe.db.get_value(SESSION, self.session.name, ["expected_cash", "counted_cash", "variance"])
		self.assertEqual(payment_service.settle(name, cash).payment_status, "Partly Settled")
		self.assertEqual(payment_service.settle(name, upi, "BANK-1").payment_status, "Settled")
		self.assertEqual(self.rows(name)[0].settlement_reference, self.session.name)
		self.assertEqual(frappe.db.get_value(SESSION, self.session.name, ["expected_cash", "counted_cash", "variance"]), before)
		self.assertFalse(frappe.db.exists(MOVEMENT, {"counter_session": self.session.name}))

	def test_failed_payment_cannot_be_settled(self):
		self.open()
		name, h = self.prepared()
		checkout_service.confirm(name, h, "r", [{"mode_of_payment": UPI, "amount": 236, "status": "Failed"}, {"mode_of_payment": CASH, "amount": 236}])
		frappe.set_user(MANAGER)
		with self.assertRaises(InvalidStateError):
			payment_service.settle(name, self.rows(name)[0].name, "X")


class TestPaymentAccounts(SanvidhiTestCase):
	sync_products = False

	def setUp(self):
		super().setUp()
		use_default_methods()

	def save_accounts(self, *rows, conn=ASFSL):
		doc = frappe.get_doc(CONN, conn)
		doc.set("payment_accounts", [dict(zip(("mode_of_payment", "remote_mode_of_payment", "remote_account"), r)) for r in rows])
		doc.save()
		return frappe.get_doc(CONN, conn).payment_accounts

	def test_valid_accounts_per_company(self):
		rows = self.save_accounts(("Cash", "Cash", "Cash - AST"), ("UPI", "UPI", "UPI Clearing - AST"))
		self.assertEqual([r.check_status for r in rows], ["Valid", "Valid"])
		self.assertFalse(frappe.get_doc(CONN, SAI).payment_accounts)  # each business has its own mapping

	def test_wrong_accounts_refused(self):
		for mode, remote_mode, account, why in (
			("UPI", "UPI", "Bank - OTHER", "another company"),
			("UPI", "UPI", "Bank Accounts - AST", "group"),
			("UPI", "UPI", "Old Bank - AST", "disabled"),
			("UPI", "UPI", "Cash - AST", "cash account for a digital method"),
			("UPI", "UPI", "USD Bank - AST", "currency"),
			("UPI", "UPI", "Nowhere - AST", "missing"),
			("UPI", "Cash", "UPI Clearing - AST", "cash mode for a digital method"),
			("UPI", "Paytm", "UPI Clearing - AST", "unknown mode"),
			("Cash", "Cash", "UPI Clearing - AST", "bank account for cash"),
		):
			with self.subTest(why=why), self.assertRaises(frappe.ValidationError):
				self.save_accounts((mode, remote_mode, account))
		self.assertFalse(frappe.get_doc(CONN, ASFSL).payment_accounts)
		with self.assertRaises(frappe.ValidationError):  # listed twice
			self.save_accounts(("UPI", "UPI", "UPI Clearing - AST"), ("UPI", "UPI", "HDFC - AST"))

	def test_unreachable_site_is_not_assumed_valid(self):
		self.asfsl.down = True
		self.assertEqual(self.save_accounts(("Cash", "Cash", "Bank - OTHER"))[0].check_status, "Not Checked")
		self.asfsl.down = False
		result = run_connection_test(ASFSL)
		check = next(c for c in result["checks"] if c["key"] == "payment_accounts")
		self.assertTrue(result["ok"] and check["warning"])  # nothing posts yet: it must not stop invoicing
		self.assertEqual(frappe.get_doc(CONN, ASFSL).payment_accounts[0].check_status, "Invalid")

	def test_browser_cannot_claim_a_check_result(self):
		self.asfsl.down = True
		doc = frappe.get_doc(CONN, ASFSL)
		doc.append("payment_accounts", {"mode_of_payment": "Cash", "remote_mode_of_payment": "Cash", "remote_account": "X", "check_status": "Valid"})
		doc.save()
		self.assertEqual(frappe.get_doc(CONN, ASFSL).payment_accounts[0].check_status, "Not Checked")

	def test_options_suggest_only_the_sites_own_configuration(self):
		o = connections_api.payment_account_options(ASFSL)
		suggested = {m["mode_of_payment"]: (m["suggested_mode"], m["suggested_account"]) for m in o["methods"]}
		self.assertEqual(suggested["Cash"], ("Cash", "Cash - AST"))
		self.assertEqual(suggested["UPI"], ("UPI", None))  # configured for another company only: nothing is guessed
		self.assertEqual(suggested["Debit Card"], (None, None))
		self.assertEqual({a["name"] for a in o["accounts"]}, {"Cash - AST", "UPI Clearing - AST", "HDFC - AST", "USD Bank - AST"})
		self.assertFalse(frappe.get_doc(CONN, ASFSL).payment_accounts)
		frappe.set_user(MANAGER)
		with self.assertRaises(frappe.PermissionError):
			connections_api.payment_account_options(ASFSL)

	def test_mapping_only_reads_from_the_site(self):
		self.net.requests.clear()
		self.save_accounts(("Cash", "Cash", "Cash - AST"))
		connections_api.payment_account_options(ASFSL)
		self.assertTrue(self.net.requests)
		self.assertFalse([r["url"] for r in self.net.requests if not ("get_list" in r["url"] or r["method"] == "GET")])
