# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Sales with an amount due, collecting dues later, corrections, refunds and customers on every business."""

from unittest.mock import patch

import frappe
from frappe.utils import flt

from sanvidhi_pos.api import customers as customers_api
from sanvidhi_pos.api import dues as dues_api
from sanvidhi_pos.api.checkout import preview_payment
from sanvidhi_pos.api.transactions import get_transaction
from sanvidhi_pos.services import (
	balance_service,
	checkout_service,
	counter_service,
	due_service,
	payment_service,
	retry_service,
	return_service,
)
from sanvidhi_pos.services.cart_service import save_cart
from sanvidhi_pos.services.product_service import sync_site_products
from sanvidhi_pos.services.receipt_service import get_receipt
from sanvidhi_pos.tests.test_counter import T1, CounterTestCase, counted
from sanvidhi_pos.tests.utils import ASFSL, AUDITOR, CARD, CASH, CASHIER, MANAGER, NOBODY, OTHER_CASHIER, PROFILE, SAI, UPI, confirm
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError
from sanvidhi_pos.utils.locks import is_guarded, transaction_guard

DUE = "Sanvidhi Due Collection"


def cash(amount):
	return [{"mode_of_payment": CASH, "amount": amount}]


class DueTestCase(CounterTestCase):
	"""Sale of 990 at ASFSL and 10 at SAI (fake site: net price + 18% tax, rounded)."""

	def setUp(self):
		super().setUp()
		self.asfsl.add_item("ITEM-990", 838.98, stock=50)
		self.sai.add_item("ITEM-10", 8.47, stock=50)
		sync_site_products(ASFSL)
		sync_site_products(SAI)
		self.map_customer()

	def prepared(self, customer="default", qty=1):
		frappe.set_user(CASHIER)
		txn = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "ITEM-990", "qty": qty}, {"site_connection": SAI, "item_code": "ITEM-10", "qty": 1}],
			terminal=T1, customer=self.customer if customer == "default" else customer)
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		return txn.name, preview["preview_hash"]

	def sold(self, payments, due=None, qty=1):
		name, h = self.prepared(qty=qty)
		status = checkout_service.confirm(name, h, frappe.generate_hash(length=12), payments, due)
		self.assertEqual(status["status"], "Completed", status)
		return name

	def shares(self, name, doctype="Sanvidhi POS Transaction"):
		out = {}
		for p in frappe.get_doc(doctype, name).payments:
			if payment_service.is_received(p):
				out[p.intended_site] = flt(out.get(p.intended_site, 0) + p.amount, 2)
		return out

	def balances(self, **kw):
		return due_service.read_for_screen(self.customer, PROFILE, **kw)

	def due_by_site(self):
		return {b["site_connection"]: b["due"] for b in self.balances()["businesses"]}

	def collect(self, payments, balances=None, request_id=None, **kw):
		balances = balances or self.balances()
		return due_service.collect(self.customer, payments, balances["balance_hash"], request_id or frappe.generate_hash(length=12), PROFILE, T1, **kw)

	def collections(self):
		return frappe.db.count(DUE, {"customer": self.customer})

	def old_dues(self):
		self.asfsl.add_invoice("OLD-A", "CUST-ASF-01", 600)
		self.sai.add_invoice("OLD-S", "CUST-SAI-01", 400)


class TestSaleWithDue(DueTestCase):
	def test_partial_payment_is_shared_in_proportion(self):
		s = self.open(cash=0).name
		for paid, expected, due in ((500, {ASFSL: 495, SAI: 5}, 500), (999, {ASFSL: 989.01, SAI: 9.99}, 1), (1000, {ASFSL: 990, SAI: 10}, 0)):
			with self.subTest(paid=paid):
				before = self.fig(s)["expected_cash"]
				name = self.sold(cash(paid), due or None)
				self.assertEqual(self.shares(name), expected)
				txn = self.txn(name)
				self.assertEqual((txn.collected_amount, txn.due_amount, txn.payment_status), (paid, due, "Partly Paid" if due else "Recorded"))
				self.assertEqual(self.fig(s)["expected_cash"] - before, paid)
				balances = {b["site_connection"]: (b["invoice"], b["total"], b["remaining"]) for b in get_transaction(name)["status"]["balances"]}
				self.assertEqual(balances, {ASFSL: (txn.payments[0].remote_invoice, 990, flt(990 - expected[ASFSL], 2)),
					SAI: (txn.payments[1].remote_invoice, 10, flt(10 - expected[SAI], 2))})
				self.assertTrue(txn.payments[0].remote_invoice and txn.payments[1].remote_invoice)

	def test_everything_due(self):
		s = self.open(cash=100)
		txn = self.txn(self.sold([], 1000))
		self.assertEqual((len(txn.payments), txn.payment_status, txn.due_amount), (0, "Unpaid", 1000))
		f = self.fig(s.name)
		self.assertEqual((f["expected_cash"], f["non_cash_total"], f["uncounted"]), (100, 0, []))

	def test_cash_upi_and_card(self):
		s = self.open(cash=0)
		name = self.sold([*cash(300), {"mode_of_payment": UPI, "amount": 200, "reference_no": "U1"}], 500)
		rows = self.txn(name).payments
		self.assertEqual([(r.tender_no, r.mode_of_payment, r.intended_site, r.amount) for r in rows],
			[(1, CASH, ASFSL, 297), (1, CASH, SAI, 3), (2, UPI, ASFSL, 198), (2, UPI, SAI, 2)])
		self.assertEqual([(r.outstanding_before, r.outstanding_after) for r in rows], [(990, 693), (10, 7), (693, 495), (7, 5)])
		name = self.sold([*cash(100), {"mode_of_payment": CARD, "amount": 250}, {"mode_of_payment": UPI, "amount": 150}], 500)
		self.assertEqual(self.shares(name), {ASFSL: 495, SAI: 5})
		self.assertEqual([t["amount"] for t in payment_service.tenders_of(self.txn(name).payments)], [100, 250, 150])
		f = self.fig(s.name)
		self.assertEqual((f["cash_sales"], f["non_cash_total"], f["expected_cash"]), (400, 600, 400))
		r = get_receipt(self.txn(name))
		self.assertEqual((r["collected"], r["due"], len(r["payments"]), [b["remaining_due"] for b in r["businesses"]]), (500, 500, 3, [495, 5]))

	def test_due_must_be_confirmed_exactly(self):
		self.open()
		name, h = self.prepared()
		for payments, due in ((cash(500), None), (cash(500), ""), (cash(500), 0), (cash(500), 499.99), (cash(500), 500.01), (cash(500), "abc"),
			([*cash(500), {"mode_of_payment": "Due", "amount": 500}], None),  # Due is not a payment method
			(cash(1000.01), None), (cash(500.005), 499.995)):  # more than the bill; half a paisa
			with self.subTest(payments=payments, due=due), self.assertRaises(SanvidhiPOSError):
				checkout_service.confirm(name, h, "r", payments, due)
		self.assertFalse(self.asfsl.invoices(docstatus=1) + self.sai.invoices(docstatus=1))

	def test_walk_in_must_pay_in_full(self):
		self.open()
		name, h = self.prepared(customer=None)
		self.assertTrue(preview_payment(name, cash(500))["needs_customer"])
		with self.assertRaises(SanvidhiPOSError):
			checkout_service.confirm(name, h, "r", cash(500), 500)
		self.assertEqual(checkout_service.confirm(name, h, "r", cash(1000))["status"], "Completed")

	def test_preview_equals_what_is_recorded(self):
		self.open()
		name, h = self.prepared()
		p = preview_payment(name, [*cash(333.33), {"mode_of_payment": UPI, "amount": 100, "status": "Pending"}])
		self.assertEqual((p["total"], p["collected"], p["remaining_due"], p["pending"], p["excess"]), (1000, 333.33, 666.67, 100, 0))
		self.assertFalse(self.txn(name).payments)
		self.assertEqual(preview_payment(name, cash(1200))["excess"], 200)
		checkout_service.confirm(name, h, "r", cash(333.33), p["remaining_due"])
		self.assertEqual(self.shares(name), {b["site_connection"]: b["allocated"] for b in p["businesses"]})

	def test_duplicate_confirmation(self):
		s = self.open(cash=0)
		name, h = self.prepared()
		for _click in range(2):
			checkout_service.confirm(name, h, "same", cash(500), 500)
		self.assertEqual((len(self.txn(name).payments), self.fig(s.name)["cash_sales"]), (2, 500))
		self.assertEqual((len(self.asfsl.invoices(docstatus=1)), len(self.sai.invoices(docstatus=1))), (1, 1))

	def test_share_of_a_failed_invoice_waits_for_it(self):
		s = self.open(cash=0)
		name, h = self.prepared()
		self.sai.fail("frappe.client.submit", "error417")
		self.assertEqual(checkout_service.confirm(name, h, "r", cash(500), 500)["status"], "Partially Completed")
		rows = {b["site_connection"]: b for b in get_transaction(name)["status"]["balances"]}
		self.assertEqual((rows[ASFSL]["invoiced"], rows[SAI]["invoiced"], rows[SAI]["at_sale"]), (True, False, 5))
		before = [(r.name, r.intended_site, r.amount) for r in self.txn(name).payments]
		self.assertIsNone(self.txn(name).payments[1].remote_invoice)
		frappe.set_user(MANAGER)
		self.assertEqual(retry_service.retry_transaction(name)["status"], "Completed")
		self.assertEqual([(r.name, r.intended_site, r.amount) for r in self.txn(name).payments], before)  # nothing moved or repeated
		self.assertTrue(self.txn(name).payments[1].remote_invoice)
		self.assertEqual((self.fig(s.name)["cash_sales"], len(self.asfsl.invoices(docstatus=1))), (500, 1))


class TestCorrections(DueTestCase):
	def test_only_managers_and_old_rows_stay(self):
		s = self.open(cash=0)
		name = self.sold(cash(500), 500)
		old = [(r.name, r.amount, r.intended_site) for r in self.txn(name).payments]
		with self.assertRaises(frappe.PermissionError):
			payment_service.record_payments(self.txn(name), cash(600), 400)
		self.pay(name, cash(600), 400)
		rows = self.txn(name).payments
		self.assertEqual([(r.name, r.amount, r.intended_site) for r in rows[:2]], old)
		self.assertEqual([r.status for r in rows], ["Reversed"] * 2 + ["Recorded"] * 2)
		self.assertEqual((rows[0].reversed_by, self.shares(name), self.txn(name).due_amount), (MANAGER, {ASFSL: 594, SAI: 6}, 400))
		self.assertEqual(self.fig(s.name)["cash_sales"], 600)

	def test_refused_after_a_later_collection(self):
		self.open(cash=0)
		name = self.sold(cash(500), 500)
		doc = self.collect(cash(100))
		self.assertEqual(self.txn(name).due_amount, 400)
		with self.assertRaises(InvalidStateError):
			self.pay(name, cash(1000))
		frappe.set_user(MANAGER)
		due_service.reverse(doc.name, "Wrong customer")
		self.pay(name, cash(1000))
		self.assertEqual(self.txn(name).due_amount, 0)


class TestCollectDues(DueTestCase):
	def test_old_dues_collected_three_times(self):
		"""600 / 400: 500 -> 300 / 200; then 200 -> 120 / 80; then the rest."""
		self.old_dues()
		s = self.open(cash=50)
		for paid, expected, left, drawer in ((500, {ASFSL: 300, SAI: 200}, 500, 550), (200, {ASFSL: 120, SAI: 80}, 300, 750), (300, {ASFSL: 180, SAI: 120}, 0, 1050)):
			with self.subTest(paid=paid):
				shown = due_service.preview(self.balances()["balance_hash"], cash(paid))
				doc = self.collect(cash(paid))
				self.assertEqual(self.shares(doc.name, DUE), expected)
				self.assertEqual({b["site_connection"]: b["allocated"] for b in shown["businesses"]}, expected)
				self.assertEqual((doc.remaining_due, self.balances()["total_due"]), (left, left))
				self.assertEqual((self.fig(s.name)["cash_dues"], self.fig(s.name)["expected_cash"]), (drawer - 50, drawer))
		with self.assertRaises(SanvidhiPOSError):  # nothing left
			self.collect(cash(1))
		self.assertEqual(self.collections(), 3)
		closed = counter_service.close_session(s.name, counted(1050))
		self.assertEqual((closed.variance, closed.cash_dues, closed.cash_sales), (0, 1000, 0))

	def test_oldest_invoice_first(self):
		self.asfsl.add_invoice("A-NEW", "CUST-ASF-01", 400, "2026-11-20")
		self.asfsl.add_invoice("A-OLD", "CUST-ASF-01", 200, "2026-10-01")
		self.sai.add_invoice("S-1", "CUST-SAI-01", 400)
		s = self.open(cash=0)
		doc = self.collect([*cash(100), {"mode_of_payment": UPI, "amount": 400, "reference_no": "U"}])
		rows = sorted((p.tender_no, p.intended_site, p.remote_invoice, p.amount) for p in doc.payments)
		self.assertEqual(rows, [(1, ASFSL, "A-OLD", 60), (1, SAI, "S-1", 40), (2, ASFSL, "A-NEW", 100), (2, ASFSL, "A-OLD", 140), (2, SAI, "S-1", 160)])
		self.assertEqual({i.remote_invoice: (i.allocated, i.remaining) for i in doc.invoices}, {"A-OLD": (200, 0), "A-NEW": (100, 300), "S-1": (200, 200)})
		self.assertEqual((self.fig(s.name)["cash_dues"], self.fig(s.name)["non_cash_total"]), (100, 400))

	def test_new_sale_and_old_dues_together(self):
		self.old_dues()
		self.open(cash=0)
		name = self.sold(cash(500), 500)  # 495 and 5 left
		self.assertEqual(self.due_by_site(), {ASFSL: 1095, SAI: 405})
		self.collect(cash(1500))
		self.assertEqual((self.txn(name).due_amount, self.txn(name).payment_status, self.balances()["total_due"]), (0, "Recorded", 0))

	def test_business_without_dues(self):
		self.asfsl.add_invoice("A-1", "CUST-ASF-01", 600)
		self.open()
		self.assertEqual(self.shares(self.collect(cash(500)).name, DUE), {ASFSL: 500})

	def test_never_more_than_is_owed(self):
		self.old_dues()
		self.open()
		for bad in (cash(1000.01), [], cash(0), [{"mode_of_payment": UPI, "amount": 5, "status": "Pending"}]):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				self.collect(bad)
		self.assertFalse(self.collections())

	def test_unavailable_business_stops_the_collection(self):
		self.old_dues()
		self.open()
		self.sai.down = True
		b = self.balances()
		self.assertEqual(([(x["site_name"], x["kind"]) for x in b["blockers"]], b["total_due"]), ([("SAI Test", "unavailable")], 600))
		with self.assertRaises(InvalidStateError):
			self.collect(cash(100), b)
		with self.assertRaises(frappe.PermissionError):  # a cashier may not leave a business out
			self.balances(exclude=[{"site_connection": SAI, "reason": "Site is down"}])
		frappe.set_user(MANAGER)
		out = [{"site_connection": SAI, "reason": "Site is down"}]
		b = self.balances(exclude=out)
		doc = self.collect([{"mode_of_payment": UPI, "amount": 100}], b, exclude=out)
		self.assertEqual((doc.excluded_sites, self.shares(doc.name, DUE)), ("SAI Test", {ASFSL: 100}))

	def test_changed_balance_is_refused(self):
		self.old_dues()
		self.open()
		b = self.balances()
		self.asfsl._find_invoice("OLD-A")["outstanding_amount"] = 100  # paid in ERPNext meanwhile
		with self.assertRaises(InvalidStateError):
			self.collect(cash(500), b)
		self.assertFalse(self.collections())

	def test_same_request_and_concurrent_request(self):
		self.old_dues()
		s = self.open(cash=0)
		b = self.balances()
		first = self.collect(cash(500), b, "req-1")
		self.assertEqual(self.collect(cash(500), b, "req-1").name, first.name)  # double click
		with self.assertRaises(InvalidStateError):  # a second tab that saw the old balance
			self.collect(cash(500), b, "req-2")
		b = self.balances()
		with transaction_guard(f"dues:{SAI}:CUST-SAI-01"), patch("sanvidhi_pos.utils.locks.WAIT_SECONDS", 0), self.assertRaises(InvalidStateError):
			self.collect(cash(500), b, "req-3")  # another collection is being saved
		self.assertFalse(is_guarded(f"dues:{ASFSL}:CUST-ASF-01"))
		self.assertEqual((self.fig(s.name)["cash_dues"], self.collections()), (500, 1))

	def test_invoice_still_in_recovery_is_left_alone(self):
		self.open()
		name, h = self.prepared()
		self.asfsl.fail("frappe.client.submit", "timeout_after")  # submitted there, unknown here
		checkout_service.confirm(name, h, "r", cash(500), 500)
		balances = self.balances()
		b = next(x for x in balances["businesses"] if x["site_connection"] == ASFSL)
		self.assertEqual((b["due"], [x["kind"] for x in balances["blockers"]]), (0, ["recovery"]))
		self.assertIn(name, b["invoices"][0]["problem"])
		with self.assertRaises(InvalidStateError):
			self.collect(cash(1), balances)

	def test_customer_not_linked_everywhere(self):
		self.old_dues()
		frappe.db.delete("Sanvidhi Customer Mapping", {"customer": self.customer, "site_connection": SAI})
		self.open()
		b = self.balances()
		self.assertEqual({x["site_connection"]: x["state"] for x in b["businesses"]}, {ASFSL: "ok", SAI: "not_linked"})
		self.assertEqual([(x["site_connection"], x["kind"]) for x in b["blockers"]], [(SAI, "not_linked")])
		with self.assertRaises(InvalidStateError):
			self.collect(cash(100), b)

	def test_permissions(self):
		self.old_dues()
		self.open()
		b = self.balances()
		doc = self.collect(cash(100), b)
		with self.assertRaises(frappe.PermissionError):  # every business only for managers
			dues_api.get_balances(self.customer)
		with self.assertRaises(frappe.PermissionError):
			dues_api.reverse_collection(doc.name, "x")
		frappe.set_user(OTHER_CASHIER)
		with self.assertRaises(frappe.PermissionError):
			dues_api.get_collection(doc.name)
		self.assertNotIn(doc.name, [r.name for r in dues_api.list_collections()["rows"]])
		with self.assertRaises(InvalidStateError):  # another user's balances
			dues_api.preview(b["balance_hash"], [])
		for user in (AUDITOR, NOBODY):
			frappe.set_user(user)
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				dues_api.get_balances(self.customer, PROFILE)
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				dues_api.collect(self.customer, "h", "r", [], PROFILE)
		frappe.set_user(AUDITOR)
		self.assertFalse(dues_api.get_collection(doc.name)["can_reverse"])
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.PermissionError):  # only the service writes
			frappe.get_doc({"doctype": DUE, "customer": self.customer}).insert()
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc(DUE, doc.name, force=True)

	def test_reversal(self):
		self.old_dues()
		s = self.open(cash=0)
		doc = self.collect(cash(500))
		frappe.set_user(MANAGER)
		with self.assertRaises(SanvidhiPOSError):
			due_service.reverse(doc.name, " ")
		due_service.reverse(doc.name, "Wrong customer")
		with self.assertRaises(InvalidStateError):
			due_service.reverse(doc.name, "again")
		doc.reload()
		self.assertEqual((doc.status, {p.status for p in doc.payments}, sum(p.amount for p in doc.payments)), ("Reversed", {"Reversed"}, 500))
		self.assertEqual((self.fig(s.name)["expected_cash"], self.balances()["total_due"]), (0, 1000))
		frappe.set_user(CASHIER)
		doc = self.collect(cash(500))
		counter_service.close_session(s.name, counted(500))
		frappe.set_user(MANAGER)
		with self.assertRaises(InvalidStateError):  # the drawer was counted
			due_service.reverse(doc.name, "too late")

	def test_card_and_upi_never_touch_the_drawer_and_cash_counts_once(self):
		self.old_dues()
		s = self.open(cash=200).name
		doc = self.collect([{"mode_of_payment": CARD, "amount": 300}, {"mode_of_payment": UPI, "amount": 100, "reference_no": "U7"}])
		self.assertEqual(self.shares(doc.name, DUE), {ASFSL: 240, SAI: 160})
		f = self.fig(s)
		self.assertEqual((f["cash_dues"], f["non_cash_total"], f["expected_cash"]), (0, 400, 200))
		b = self.balances()
		for _click in range(2):  # the same request twice: one collection, cash counted once
			cash_doc = self.collect(cash(100), b, "same-cash")
		self.assertEqual((self.shares(cash_doc.name, DUE), self.collections()), ({ASFSL: 60, SAI: 40}, 2))
		self.assertEqual((self.fig(s)["cash_dues"], self.fig(s)["expected_cash"]), (100, 300))
		closed = counter_service.close_session(s, counted(300))
		self.assertEqual((closed.variance, closed.cash_dues), (0, 100))
		with self.assertRaises(SanvidhiPOSError):  # no open drawer: nothing is recorded
			self.collect(cash(100))
		self.assertEqual((self.collections(), self.balances()["total_due"]), (2, 500))

	def test_settle_due_payment(self):
		self.old_dues()
		self.open()
		doc = self.collect([{"mode_of_payment": UPI, "amount": 100, "reference_no": "U9"}])
		frappe.set_user(MANAGER)
		view = dues_api.settle_payment(doc.name, doc.payments[0].name, "BANK-1")
		self.assertEqual([p["status"] for p in view["payments"]], ["Settled", "Recorded"])
		self.assertFalse(view["can_reverse"])


class TestReturnsWithDue(DueTestCase):
	"""Two pieces of 990 at ASFSL and one of 10 at SAI: 1980 + 10."""

	def returned(self, name, site=ASFSL):
		frappe.set_user(MANAGER)
		line = next(i for i in self.txn(name).items if i.site_connection == site)
		ret = return_service.create_return(name, [{"original_item": line.name, "qty": 1}])
		self.assertEqual(confirm(ret.name, checkout_service.prepare(ret.name)["preview_hash"])["status"], "Completed")
		return ret.name

	def refundable(self, ret):
		return payment_service.amounts_due(self.txn(ret))[ASFSL]["amount"]

	def test_return_lowers_the_due_before_money_is_paid_back(self):
		s = self.open(cash=0)
		name = self.sold(cash(995), 995, qty=2)  # ASFSL 990 of 1980, SAI 5 of 10
		ret = self.returned(name)  # credit note 990: the invoice is now 990, exactly what was paid
		self.assertEqual(self.refundable(ret), 0)
		with self.assertRaises(SanvidhiPOSError):  # never collected, so not refunded
			self.pay(ret, cash(1))
		self.assertEqual(self.txn(name).due_amount, 5)
		frappe.set_user(CASHIER)
		self.assertEqual(self.due_by_site(), {ASFSL: 0, SAI: 5})  # SAI is untouched
		self.assertEqual(self.fig(s.name)["cash_refunds"], 0)

	def test_refund_only_what_was_collected_and_only_once(self):
		s = self.open(cash=0)
		name = self.sold(cash(1592), 398, qty=2)  # ASFSL 1584 of 1980, SAI 8 of 10
		ret = self.returned(name)  # 990 left to pay, 1584 paid: 594 back
		self.assertEqual(self.refundable(ret), 594)
		with self.assertRaises(SanvidhiPOSError):
			self.pay(ret, cash(594.01))
		self.pay(ret, cash(500))
		self.assertEqual(self.refundable(ret), 594)  # the whole refund; 500 of it is recorded
		self.pay(ret, cash(594))  # corrected, not added
		self.assertEqual((self.fig(s.name)["cash_refunds"], self.fig(s.name)["expected_cash"]), (594, 998))
		self.assertEqual(self.due_by_site()[ASFSL], 0)
		second = self.returned(name)
		self.assertEqual(self.refundable(second), 990)  # 1584 - 594
		self.pay(second, cash(990))
		self.assertEqual(balance_service.sale_balances(self.txn(name))[0]["remaining"], 0)

	def test_credit_note_reduces_the_invoice_only_while_something_is_due(self):
		self.open(cash=0)
		self.returned(self.sold([], 1990, qty=2))
		self.assertEqual(self.asfsl.invoices(docstatus=1, is_return=0)[0]["outstanding_amount"], 990)
		self.assertEqual(self.due_by_site()[ASFSL], 990)
		self.returned(self.sold(cash(1990), qty=2))
		self.assertEqual([i["outstanding_amount"] for i in self.asfsl.invoices(docstatus=1, is_return=1)], [0, -990])


class TestCustomerEverywhere(DueTestCase):
	def new_customer(self):
		return customers_api.create_customer("SPOS Fresh Customer", "9000000001")["name"]

	def ensure(self, customer):
		return {r["site_connection"]: r for r in customers_api.ensure_customer(customer, PROFILE)}

	def states(self, customer):
		rows = self.ensure(customer)
		return rows[ASFSL]["state"], rows[SAI]["state"]

	def test_partial_failure_and_retry(self):
		customer = self.new_customer()
		self.sai.fail("frappe.client.insert", "error500")
		# A 5xx may or may not have created it: Outcome Unknown, and the retry searches before it creates.
		self.assertEqual(self.states(customer), ("created", "unknown"))
		self.assertEqual(self.states(customer), ("linked", "created"))
		self.assertEqual(self.states(customer), ("linked", "linked"))
		for site in (self.asfsl, self.sai):
			self.assertEqual(len([c for c in site.tables["Customer"] if c["customer_name"] == "SPOS Fresh Customer"]), 1)

	def test_lost_answer_does_not_duplicate(self):
		customer = self.new_customer()
		self.sai.fail("frappe.client.insert", "timeout_after")
		self.assertEqual(self.states(customer)[1], "unknown")
		# The retry finds the customer the lost answer created (same mobile number and name) and links it.
		row = self.ensure(customer)[SAI]
		self.assertEqual(row["state"], "linked")
		self.assertEqual(len([c for c in self.sai.tables["Customer"] if c["customer_name"] == "SPOS Fresh Customer"]), 1)

	def test_same_name_is_never_merged(self):
		self.sai.add_customer("CUST-X", "SPOS Fresh Customer")
		customer = self.new_customer()
		self.assertEqual(self.states(customer), ("created", "choose"))
		# Recorded as Needs Verification, never as a link.
		self.assertEqual(frappe.db.get_value("Sanvidhi Customer Mapping", {"customer": customer, "site_connection": SAI}, "status"), "Needs Verification")
		self.assertFalse(frappe.db.exists("Sanvidhi Customer Mapping", {"customer": customer, "site_connection": SAI, "status": "Linked"}))

	def test_not_allowed_and_permissions(self):
		frappe.db.set_value("Sanvidhi Site Connection", SAI, "allow_customer_creation", 0)
		customer = self.new_customer()
		self.assertEqual(self.states(customer), ("created", "off"))
		frappe.set_user(AUDITOR)
		with self.assertRaises(frappe.PermissionError):
			customers_api.ensure_customer(customer, PROFILE)


class TestLockSurvivesCacheClear(CounterTestCase):
	connect_sites = False

	def test_clear_cache_keeps_a_checkout_lock(self):
		with transaction_guard("SPOS-LOCK-TEST") as guard:
			frappe.clear_cache()
			self.assertTrue(is_guarded("SPOS-LOCK-TEST"))
			guard.lock.reacquire()
		self.assertFalse(is_guarded("SPOS-LOCK-TEST"))
