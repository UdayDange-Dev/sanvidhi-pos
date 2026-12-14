# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Denomination-wise cash counting at opening and closing of a POS counter."""

import frappe
from frappe.utils import flt

from sanvidhi_pos.services import checkout_service, counter_service, return_service
from sanvidhi_pos.services.cart_service import save_cart
from sanvidhi_pos.tests.test_counter import CASH, SESSION, T1, T2, UPI, CounterTestCase, counted
from sanvidhi_pos.tests.utils import ASFSL, CASHIER, MANAGER, NOBODY, OTHER_CASHIER, PROFILE
from sanvidhi_pos.utils import denominations as cash_count
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError

CARD = "SPOS Test Card"

# The example count from the specification: ₹1,920.
EXAMPLE = [("Note", 500, 2), ("Note", 200, 2), ("Note", 100, 3), ("Note", 50, 2), ("Note", 20, 2), ("Note", 10, 5),
	("Coin", 5, 2), ("Coin", 2, 5), ("Coin", 1, 10)]


def rows(spec):
	return [{"currency_type": t, "denomination": v, "quantity": q} for t, v, q in spec]


class DenominationTestCase(CounterTestCase):
	def setUp(self):
		super().setUp()
		if not frappe.db.exists("Mode of Payment", CARD):
			frappe.get_doc({"doctype": "Mode of Payment", "mode_of_payment": CARD, "type": "Bank", "enabled": 1}).insert(ignore_permissions=True)

	def open_with(self, spec_rows, user=CASHIER, terminal=T1, **kw):
		frappe.set_user(user)
		return counter_service.open_session(terminal, spec_rows, "Float", **kw)

	def by_key(self, child_rows):
		return {(r.currency_type, flt(r.denomination)): (r.quantity, flt(r.amount)) for r in child_rows}


class TestOpeningCount(DenominationTestCase):
	def test_default_denominations(self):
		self.assertEqual([(d["currency_type"], d["denomination"]) for d in cash_count.active()],
			[("Note", 500), ("Note", 200), ("Note", 100), ("Note", 50), ("Note", 20), ("Note", 10),
			("Coin", 20), ("Coin", 10), ("Coin", 5), ("Coin", 2), ("Coin", 1)])

	def test_opening_count_with_all_denominations(self):
		spec = [(d["currency_type"], d["denomination"], 1) for d in cash_count.active()]  # one of each
		s = self.open_with(rows(spec))
		self.assertEqual(flt(s.opening_cash), 500 + 200 + 100 + 50 + 20 + 10 + 20 + 10 + 5 + 2 + 1)
		self.assertEqual(len(s.opening_denominations), 11)
		self.assertTrue(all(r.quantity == 1 and flt(r.amount) == flt(r.denomination) for r in s.opening_denominations))
		self.assertEqual(self.fig(s.name)["expected_cash"], 918)

	def test_example_count_and_automatic_total(self):
		s = self.open_with(rows(EXAMPLE))
		self.assertEqual(flt(s.opening_cash), 1920)
		got = self.by_key(s.opening_denominations)
		self.assertEqual(got[("Note", 500)], (2, 1000))
		self.assertEqual(got[("Coin", 1)], (10, 10))
		self.assertEqual(got[("Coin", 20)], (0, 0))  # not entered: stored as zero
		self.assertEqual(self.fig(s.name)["expected_cash"], 1920)

	def test_zero_quantities(self):
		s = self.open_with(rows([("Note", 500, 0), ("Coin", 1, "0"), ("Note", 100, "")]))
		self.assertEqual(flt(s.opening_cash), 0)
		self.assertTrue(all(r.quantity == 0 for r in s.opening_denominations))
		self.assertEqual(self.open_with([], terminal=T2, user=OTHER_CASHIER).opening_cash, 0)  # empty drawer

	def test_negative_quantity_rejected(self):
		for bad in (-1, "-3"):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				self.open_with(rows([("Note", 100, bad)]))
		self.assertFalse(counter_service.open_sessions(T1))

	def test_decimal_and_invalid_quantities_rejected(self):
		for bad in (1.5, "1.5", "2.0", "abc", True, "1e3", " 3x"):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				self.open_with(rows([("Coin", 5, bad)]))
		self.assertEqual(flt(self.open_with(rows([("Coin", 5, 2.0), ("Coin", 2, "3")])).opening_cash), 16)  # whole values accepted

	def test_client_total_must_match_server_total(self):
		with self.assertRaises(SanvidhiPOSError):
			self.open_with(rows(EXAMPLE), opening_cash=2000)  # a typed total cannot disagree with the count
		s = self.open_with(rows(EXAMPLE), opening_cash="1920.00")
		self.assertEqual(flt(s.opening_cash), 1920)

	def test_unknown_or_disabled_denomination_rejected(self):
		for bad in (("Note", 2000, 1), ("Note", 5, 1), ("Coin", 500, 1), ("Paper", 100, 1)):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				self.open_with(rows([bad]))
		with self.assertRaises(SanvidhiPOSError):
			self.open_with("not json")

	def test_denominations_are_configurable(self):
		frappe.set_user("Administrator")
		settings = frappe.get_single("Sanvidhi POS Settings")
		settings.append("cash_denominations", {"currency_type": "Note", "denomination": 2000, "enabled": 1})  # legacy note
		next(r for r in settings.cash_denominations if r.currency_type == "Coin" and flt(r.denomination) == 1).enabled = 0
		settings.save()
		self.assertEqual(flt(self.open_with(rows([("Note", 2000, 1), ("Note", 500, 1)])).opening_cash), 2500)
		with self.assertRaises(SanvidhiPOSError):  # disabled now
			self.open_with(rows([("Coin", 1, 1)]), terminal=T2, user=OTHER_CASHIER)
		frappe.set_user("Administrator")
		settings.append("cash_denominations", {"currency_type": "Note", "denomination": 2000, "enabled": 1})
		with self.assertRaises(frappe.ValidationError):  # listed twice
			settings.save()

	def test_duplicate_denomination_rows_rejected(self):
		with self.assertRaises(SanvidhiPOSError):  # the same notes counted twice
			self.open_with(rows([("Note", 100, 2), ("Note", 100, 3)]))
		s = self.open_with(rows([("Note", 20, 1), ("Coin", 20, 1)]))  # a ₹20 note and a ₹20 coin are different
		self.assertEqual(flt(s.opening_cash), 40)

	def test_duplicate_opening_prevented(self):
		self.open_with(rows(EXAMPLE))
		with self.assertRaises(InvalidStateError):
			self.open_with(rows(EXAMPLE))


class TestClosingCount(DenominationTestCase):
	def _session_with_activity(self):
		"""Opening 1000 + cash sale 236 + cash in 100 - cash out 50 - cash refund 118; UPI and card excluded."""
		s = self.open(cash=1000)
		sale, _st = self.sale()
		self.pay(sale.name, [{"mode_of_payment": CASH, "amount": 136}, {"mode_of_payment": UPI, "amount": 60},
			{"mode_of_payment": CARD, "amount": 40}])
		frappe.set_user(CASHIER)
		counter_service.record_movement(s.name, "Cash In", 100, "Float replenishment")
		counter_service.record_movement(s.name, "Cash Out", 50, "Petty cash expense")
		frappe.set_user(MANAGER)
		line = next(r for r in sale.items if r.item_code == "SEED-001")
		ret = return_service.create_return(sale.name, [{"original_item": line.name, "qty": 1}])
		preview = checkout_service.prepare(ret.name)
		checkout_service.confirm(ret.name, preview["preview_hash"])
		frappe.set_user(CASHIER)
		self.pay(ret.name, [{"mode_of_payment": CASH, "amount": 18}])
		frappe.set_user(CASHIER)
		return s

	def test_expected_cash_from_ledger(self):
		s = self._session_with_activity()
		f = self.fig(s.name)
		self.assertEqual((f["opening_cash"], f["cash_sales"], f["cash_in"], f["cash_out"], f["cash_refunds"]), (1000, 136, 100, 50, 18))
		self.assertEqual(f["expected_cash"], 1000 + 136 + 100 - 50 - 18)  # Cash In added, Cash Out and refund deducted
		self.assertEqual(f["non_cash_total"], 100)  # UPI 60 + card 40, never drawer cash

	def test_exact_cash_match(self):
		s = self._session_with_activity()
		closed = counter_service.close_session(s.name, counted(1168))
		self.assertEqual((flt(closed.counted_cash), flt(closed.expected_cash), flt(closed.variance)), (1168, 1168, 0))
		self.assertEqual(closed.variance_status, "Cash Matched")
		self.assertEqual(sum(flt(r.amount) for r in closed.closing_denominations), 1168)
		self.assertEqual(len(closed.closing_denominations), 11)
		self.assertEqual(closed.closed_by, CASHIER)
		self.assertTrue(closed.closing_datetime)

	def test_cash_short(self):
		s = self._session_with_activity()
		with self.assertRaises(SanvidhiPOSError):  # a note is required when the count differs
			counter_service.close_session(s.name, counted(1148))
		closed = counter_service.close_session(s.name, counted(1148), "One ₹20 note missing")
		self.assertEqual((flt(closed.variance), closed.variance_status), (-20, "Cash Short"))
		self.assertEqual(flt(closed.expected_cash), 1168)  # never adjusted to hide the difference
		self.assertFalse(frappe.db.count("Sanvidhi POS Cash Movement", {"counter_session": s.name, "movement_type": "Adjustment"}))

	def test_cash_excess(self):
		s = self._session_with_activity()
		closed = counter_service.close_session(s.name, counted(1173), "Customer left ₹5 change")
		self.assertEqual((flt(closed.variance), closed.variance_status), (5, "Cash Excess"))

	def test_upi_card_and_failed_payments_excluded(self):
		s = self.open(cash=500)
		frappe.set_user(CASHIER)
		txn = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], terminal=T1)
		preview = checkout_service.prepare(txn.name)
		self.pay(txn.name, [{"mode_of_payment": CASH, "amount": 100}, {"mode_of_payment": UPI, "amount": 18}])
		self.asfsl.fail("frappe.client.submit", "error417")
		self.assertEqual(checkout_service.confirm(txn.name, preview["preview_hash"], request_id="f1")["status"], "Failed")
		ok, _st = self.sale()
		self.pay(ok.name, [{"mode_of_payment": UPI, "amount": 200}, {"mode_of_payment": CARD, "amount": 36}])
		f = self.fig(s.name)
		self.assertEqual((f["cash_sales"], f["expected_cash"]), (0, 500))  # failed cash, UPI and card all excluded
		self.assertEqual([u["transaction"] for u in f["uncounted"]], [txn.name])
		closed = counter_service.close_session(s.name, counted(500))
		self.assertEqual(closed.variance_status, "Cash Matched")

	def test_payment_counted_once(self):
		s = self.open(cash=0)
		sale, _st = self.sale()
		self.pay(sale.name, [{"mode_of_payment": CASH, "amount": 236}])
		self.pay(sale.name, [{"mode_of_payment": CASH, "amount": 236}])  # recorded again replaces, never adds
		closed = counter_service.close_session(s.name, counted(236))
		self.assertEqual((flt(closed.cash_sales), closed.variance_status), (236, "Cash Matched"))

	def test_closing_validation(self):
		s = self.open(cash=100)
		for bad in (rows([("Note", 100, -1)]), rows([("Note", 100, 0.5)]), rows([("Note", 100, 1), ("Note", 100, 1)]), None):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				counter_service.close_session(s.name, bad, "x")
		with self.assertRaises(SanvidhiPOSError):  # typed total must equal the count
			counter_service.close_session(s.name, counted(100), counted_cash=90)
		self.assertEqual(frappe.db.get_value(SESSION, s.name, "status"), "Open")


class TestCountPermissionsAndReview(DenominationTestCase):
	def test_unauthorized_users_blocked(self):
		s = self.open(cash=100)
		frappe.set_user(OTHER_CASHIER)  # another cashier cannot close this drawer
		with self.assertRaises(frappe.PermissionError):
			counter_service.close_session(s.name, counted(100))
		frappe.set_user(NOBODY)
		with self.assertRaises(frappe.PermissionError):
			counter_service.open_session(T2, counted(100))
		frappe.set_user("Administrator")
		frappe.db.delete("Sanvidhi POS Profile User", {"parent": PROFILE, "user": OTHER_CASHIER})
		frappe.clear_document_cache("Sanvidhi POS Profile", PROFILE)
		with self.assertRaises(frappe.PermissionError):  # not assigned to this counter's profile
			self.open_with(counted(100), user=OTHER_CASHIER, terminal=T2)

	def test_manager_review_sees_breakdown(self):
		s = self.open_with(rows(EXAMPLE))
		closed = counter_service.close_session(s.name, rows([("Note", 500, 3), ("Note", 200, 2)]), "Coins taken to bank by mistake")
		self.assertEqual((flt(closed.counted_cash), flt(closed.variance), closed.variance_status), (1900, -20, "Cash Short"))
		frappe.set_user(CASHIER)
		with self.assertRaises(frappe.PermissionError):
			counter_service.review_session(s.name)
		frappe.set_user(MANAGER)
		view = counter_service.session_view(s.name)
		self.assertEqual(sum(r["amount"] for r in view["opening_denominations"]), 1920)
		self.assertEqual({(r["currency_type"], r["denomination"]): r["quantity"] for r in view["closing_denominations"] if r["quantity"]},
			{("Note", 500): 3, ("Note", 200): 2})
		self.assertEqual((view["session"]["variance_status"], view["session"]["closing_notes"]), ("Cash Short", "Coins taken to bank by mistake"))
		self.assertTrue(view["can_review"])
		reviewed = counter_service.review_session(s.name, "Checked with bank slip")
		self.assertEqual((reviewed.review_status, reviewed.reviewed_by), ("Reviewed", MANAGER))

	def test_closed_count_is_immutable(self):
		s = self.open(cash=100)
		counter_service.close_session(s.name, counted(100))
		with self.assertRaises(InvalidStateError):
			counter_service.close_session(s.name, counted(500))
		frappe.set_user("Administrator")
		doc = frappe.get_doc(SESSION, s.name)
		doc.closing_denominations[0].quantity = 99
		with self.assertRaises((frappe.ValidationError, frappe.PermissionError)):
			doc.save()
		self.assertEqual(flt(frappe.db.get_value(SESSION, s.name, "counted_cash")), 100)
		self.assertEqual(sum(flt(r.amount) for r in frappe.get_doc(SESSION, s.name).closing_denominations), 100)

	def test_audit_log(self):
		s = self.open_with(rows(EXAMPLE))
		counter_service.close_session(s.name, rows(EXAMPLE))
		ops = frappe.get_all("Sanvidhi Operation Log", filters={"transaction_ref": s.name}, fields=["operation", "message"], order_by="creation asc")
		self.assertEqual([o.operation for o in ops], ["Counter Opened", "Counter Closed"])
		self.assertIn("1920", ops[0].message)
