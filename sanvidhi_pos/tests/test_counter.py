# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Cash counter sessions: opening float, cash in/out, cash sales and refunds, closing and variance."""

from unittest.mock import patch

import frappe
from frappe.utils import flt

from sanvidhi_pos.api.transactions import get_transaction
from sanvidhi_pos.services import checkout_service, counter_service, payment_service, retry_service, return_service
from sanvidhi_pos.services.cart_service import save_cart
from sanvidhi_pos.tests.utils import ASFSL, AUDITOR, CASH, CASHIER, MANAGER, NOBODY, OTHER_CASHIER, PROFILE, SAI, SanvidhiTestCase, UPI, confirm
from sanvidhi_pos.utils import denominations as cash_count
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError

T1 = "SPOS-T1"
T2 = "SPOS-T2"
SESSION = "Sanvidhi POS Counter Session"
MOVEMENT = "Sanvidhi POS Cash Movement"


def counted(amount):
	"""A cashier's count of `amount` (whole rupees): largest notes first, then coins."""
	left = int(round(amount))
	assert abs(amount - left) < 0.001, amount
	rows = []
	for den in cash_count.active():
		qty, left = divmod(left, int(den["denomination"]))
		rows.append({"currency_type": den["currency_type"], "denomination": den["denomination"], "quantity": qty})
	assert left == 0
	return rows


class CounterTestCase(SanvidhiTestCase):
	def setUp(self):
		super().setUp()
		frappe.defaults.set_global_default("currency", "INR")
		for tid in (T1, T2):
			frappe.get_doc({"doctype": "Sanvidhi POS Terminal", "terminal_id": tid, "terminal_name": f"Counter {tid[-1]}",
				"pos_profile": PROFILE, "enabled": 1, "require_counter_session": 1}).insert(ignore_permissions=True)
		settings = frappe.get_single("Sanvidhi POS Settings")
		settings.cashier_cash_out_limit = 300
		settings.variance_tolerance = 0
		settings.save(ignore_permissions=True)
		frappe.clear_cache(doctype="Sanvidhi POS Settings")

	# ------------------------------------------------------------------ helpers

	def open(self, user=CASHIER, terminal=T1, cash=1000):
		frappe.set_user(user)
		return counter_service.open_session(terminal, counted(cash), "Morning float")

	def sale(self, user=CASHIER, terminal=T1, lines=None):
		"""ASFSL SEED-001 x2 = 200 + 18% tax (fake site) = 236."""
		frappe.set_user(user)
		txn = save_cart(PROFILE, lines or [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 2}], terminal=terminal)
		status = self.checkout(txn.name)
		return self.txn(txn.name), status

	def pay(self, txn_name, rows, due_amount=None):
		"""Record payments; correcting those of a sale is a manager's action."""
		txn, user = self.txn(txn_name), frappe.session.user
		if txn.status != "Pending":
			frappe.set_user(MANAGER)
		try:
			return payment_service.record_payments(txn, rows, due_amount)
		finally:
			frappe.set_user(user)

	def fig(self, session):
		return counter_service.compute(session)


class TestCounterSessions(CounterTestCase):
	def test_open_counter(self):
		s = self.open(cash=1500)
		self.assertEqual((s.status, s.docstatus, s.cashier, s.terminal), ("Open", 0, CASHIER, T1))
		self.assertEqual(flt(s.opening_cash), 1500)
		self.assertEqual(s.currency, "INR")
		self.assertTrue(s.opening_datetime)
		self.assertEqual(self.fig(s.name)["expected_cash"], 1500)
		self.assertEqual(counter_service.active_session(T1, CASHIER), s.name)

	def test_opening_validation(self):
		frappe.set_user(CASHIER)
		for bad in (-1, "abc"):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				counter_service.open_session(T1, [{"currency_type": "Note", "denomination": 100, "quantity": bad}])
		with self.assertRaises(SanvidhiPOSError):  # a count is required
			counter_service.open_session(T1, None)
		frappe.db.set_value("Sanvidhi POS Terminal", T2, "enabled", 0)
		with self.assertRaises(SanvidhiPOSError):
			counter_service.open_session(T2, counted(100))

	def test_duplicate_active_session_prevented(self):
		self.open()
		with self.assertRaises(InvalidStateError):
			self.open()  # same cashier again
		with self.assertRaises(InvalidStateError):
			self.open(user=OTHER_CASHIER)  # another cashier on the same terminal
		frappe.set_user("Administrator")
		frappe.db.set_value("Sanvidhi POS Terminal", T1, "allow_multiple_sessions", 1)
		other = self.open(user=OTHER_CASHIER)
		self.assertEqual(other.status, "Open")
		self.assertEqual(len(counter_service.open_sessions(T1)), 2)

	def test_cash_in_and_cash_out(self):
		s = self.open(cash=1000)
		counter_service.record_movement(s.name, "Cash In", 500, "Float replenishment", "VCH-1")
		self.assertEqual(self.fig(s.name)["expected_cash"], 1500)
		counter_service.record_movement(s.name, "Cash Out", 200, "Petty cash expense", "BILL-7", "Tea and snacks")
		self.assertEqual(self.fig(s.name)["expected_cash"], 1300)

		with self.assertRaises(frappe.PermissionError):  # above the cashier limit of 300
			counter_service.record_movement(s.name, "Cash Out", 400, "Bank deposit")
		with self.assertRaises(SanvidhiPOSError):
			counter_service.record_movement(s.name, "Cash In", 50, "  ")  # reason required
		with self.assertRaises(SanvidhiPOSError):
			counter_service.record_movement(s.name, "Cash In", 0, "Zero")
		with self.assertRaises(SanvidhiPOSError):
			counter_service.record_movement(s.name, "Cash In", -5, "Negative")

		frappe.set_user(MANAGER)
		move = counter_service.record_movement(s.name, "Cash Out", 400, "Cash removed for bank deposit", "DEP-1")
		self.assertEqual((move.approved_by, move.recorded_by, move.docstatus), (MANAGER, MANAGER, 1))
		self.assertEqual(self.fig(s.name)["expected_cash"], 900)
		with self.assertRaises(SanvidhiPOSError):  # more than the drawer holds
			counter_service.record_movement(s.name, "Cash Out", 901, "Too much")
		f = self.fig(s.name)
		self.assertEqual((f["cash_in"], f["cash_out"]), (500, 600))

	def test_cash_out_needs_manager_when_limit_is_zero(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Sanvidhi POS Settings", "cashier_cash_out_limit", 0)
		frappe.clear_cache(doctype="Sanvidhi POS Settings")
		s = self.open()
		with self.assertRaises(frappe.PermissionError):
			counter_service.record_movement(s.name, "Cash Out", 1, "Any amount")


class TestCashSales(CounterTestCase):
	def test_cash_sales_counted_and_non_cash_excluded(self):
		s = self.open(cash=1000)
		txn, status = self.sale()
		self.assertEqual(status["status"], "Completed")
		self.assertEqual(txn.counter_session, s.name)
		rows = self.pay(txn.name, [{"mode_of_payment": CASH, "amount": 200, "intended_site": ASFSL},
			{"mode_of_payment": UPI, "amount": 36, "reference_no": "UPI-123"}])
		kept = [r for r in rows if r["status"] != "Reversed"]
		self.assertEqual([r["is_cash"] for r in kept], [1, 0])
		self.assertEqual({r["counter_session"] for r in kept}, {s.name})
		f = self.fig(s.name)
		self.assertEqual((f["cash_sales"], f["non_cash_total"], f["expected_cash"]), (200, 36, 1200))
		self.assertEqual(f["sale_count"], 1)
		self.assertEqual([(b["site_connection"], b["cash_sales"]) for b in f["cash_by_business"]], [(ASFSL, 200)])

	def test_payment_not_counted_twice(self):
		s = self.open(cash=0)
		txn, _status = self.sale()
		self.pay(txn.name, [{"mode_of_payment": CASH, "amount": 236}])
		self.pay(txn.name, [{"mode_of_payment": CASH, "amount": 236}])  # recorded again: the old row is reversed
		self.assertEqual(self.fig(s.name)["cash_sales"], 236)
		self.assertEqual([r.status for r in self.txn(txn.name).payments], ["Reversed", "Reversed", "Recorded"])

	def test_shared_cash_is_one_drawer_amount(self):
		s = self.open(cash=0)
		txn, status = self.sale(lines=[{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1},
			{"site_connection": SAI, "item_code": "SEED-001", "qty": 1}])
		self.assertEqual(status["status"], "Completed")
		self.pay(txn.name, [{"mode_of_payment": CASH, "amount": 212}])
		f = self.fig(s.name)
		self.assertEqual((f["cash_sales"], f["expected_cash"]), (212, 212))
		self.assertEqual({b["site_connection"]: b["cash_sales"] for b in f["cash_by_business"]}, {ASFSL: 118, SAI: 94})

	def test_checkout_requires_open_session(self):
		frappe.set_user(CASHIER)
		txn = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], terminal=T1)
		with self.assertRaises(InvalidStateError):
			checkout_service.prepare(txn.name)
		# Cash cannot go into a drawer that is not open either.
		self.open()
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"])

	def test_profile_requiring_session_needs_a_terminal(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Sanvidhi POS Profile", PROFILE, "require_counter_session", 1)
		frappe.clear_document_cache("Sanvidhi POS Profile", PROFILE)
		frappe.set_user(CASHIER)
		txn = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}])
		with self.assertRaises(InvalidStateError):
			checkout_service.prepare(txn.name)

	def test_terminal_without_session_requirement_still_sells(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Sanvidhi POS Terminal", T2, "require_counter_session", 0)
		txn, status = self.sale(terminal=T2)
		self.assertEqual(status["status"], "Completed")
		self.assertIsNone(txn.counter_session)

	def test_cash_on_failed_checkout_not_counted(self):
		s = self.open(cash=100)
		frappe.set_user(CASHIER)
		txn = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], terminal=T1)
		preview = checkout_service.prepare(txn.name)
		self.pay(txn.name, [{"mode_of_payment": CASH, "amount": 118}])  # recorded while under review
		self.asfsl.fail("frappe.client.submit", "error417")
		status = confirm(txn.name, preview["preview_hash"], request_id="r1")
		self.assertEqual(status["status"], "Failed")
		f = self.fig(s.name)
		self.assertEqual((f["cash_sales"], f["expected_cash"]), (0, 100))
		self.assertEqual([u["transaction"] for u in f["uncounted"]], [txn.name])

	def test_refund_handling(self):
		s = self.open(cash=500)
		sale, _st = self.sale()
		self.pay(sale.name, [{"mode_of_payment": CASH, "amount": 236}])
		frappe.set_user(MANAGER)
		line = next(r for r in sale.items if r.item_code == "SEED-001")
		ret = return_service.create_return(sale.name, [{"original_item": line.name, "qty": 1}])
		with self.assertRaises(InvalidStateError):  # no refund before the credit note exists
			self.pay(ret.name, [{"mode_of_payment": CASH, "amount": 118}])
		preview = checkout_service.prepare(ret.name)
		self.assertEqual(confirm(ret.name, preview["preview_hash"])["status"], "Completed")
		with self.assertRaises(SanvidhiPOSError):  # more than the credit note
			self.pay(ret.name, [{"mode_of_payment": CASH, "amount": 119}])
		rows = self.pay(ret.name, [{"mode_of_payment": CASH, "amount": 118}])
		self.assertEqual(rows[0]["counter_session"], s.name)  # the cashier's drawer on the sale's terminal
		f = self.fig(s.name)
		self.assertEqual((f["cash_sales"], f["cash_refunds"], f["expected_cash"]), (236, 118, 618))
		self.assertEqual(self.txn(sale.name).name, sale.name)  # original kept; refund is on the return


class TestClosing(CounterTestCase):
	def _busy_session(self):
		s = self.open(cash=1000)
		txn, _st = self.sale()
		self.pay(txn.name, [{"mode_of_payment": CASH, "amount": 236, "intended_site": ASFSL}])
		extra, _st = self.sale()  # paid by UPI
		counter_service.record_movement(s.name, "Cash In", 100, "Float replenishment")
		counter_service.record_movement(s.name, "Cash Out", 50, "Petty cash expense")
		return s, txn

	def test_expected_closing_balance_and_variance(self):
		s, _txn = self._busy_session()
		expected = 1000 + 236 + 100 - 50
		self.assertEqual(self.fig(s.name)["expected_cash"], expected)
		with self.assertRaises(SanvidhiPOSError):  # a difference needs an explanation
			counter_service.close_session(s.name, counted(expected - 10))
		closed = counter_service.close_session(s.name, counted(expected - 10), "Short by 10, coin miscount")
		self.assertEqual((closed.status, closed.docstatus, closed.review_status), ("Closed", 1, "Pending Review"))
		self.assertEqual(flt(closed.expected_cash), expected)
		self.assertEqual(flt(closed.counted_cash), expected - 10)
		self.assertEqual(flt(closed.variance), -10)
		self.assertEqual((flt(closed.cash_sales), flt(closed.cash_in), flt(closed.cash_out), flt(closed.cash_refunds)), (236, 100, 50, 0))
		self.assertEqual(flt(closed.non_cash_total), 236)
		self.assertEqual(closed.closed_by, CASHIER)
		self.assertTrue(closed.closing_datetime)
		self.assertEqual([(r.site_connection, flt(r.cash_sales)) for r in closed.cash_by_business], [(ASFSL, 236)])

	def test_balanced_close_needs_no_note(self):
		s, _txn = self._busy_session()
		closed = counter_service.close_session(s.name, counted(1286))
		self.assertEqual(flt(closed.variance), 0)

	def test_close_blocked_by_checkout_in_progress(self):
		s = self.open()
		frappe.set_user(CASHIER)
		txn = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], terminal=T1)
		checkout_service.prepare(txn.name)  # Pending
		with self.assertRaises(InvalidStateError):
			counter_service.close_session(s.name, counted(1000))
		checkout_service.cancel(txn.name)
		self.assertEqual(counter_service.close_session(s.name, counted(1000)).status, "Closed")

	def test_closed_session_is_immutable(self):
		s, txn = self._busy_session()
		counter_service.close_session(s.name, counted(1286))
		with self.assertRaises(InvalidStateError):
			counter_service.record_movement(s.name, "Cash In", 10, "Late cash")
		with self.assertRaises(InvalidStateError):
			counter_service.close_session(s.name, counted(1286))
		with self.assertRaises(InvalidStateError):  # payments counted in a closed drawer cannot be replaced
			self.pay(txn.name, [{"mode_of_payment": CASH, "amount": 1}])

		frappe.set_user("Administrator")
		doc = frappe.get_doc(SESSION, s.name)
		doc.counted_cash = 5000
		refused = (frappe.ValidationError, frappe.PermissionError)
		with self.assertRaises(refused):
			doc.save()
		with self.assertRaises(refused):
			frappe.get_doc(SESSION, s.name).cancel()
		with self.assertRaises(refused):
			frappe.delete_doc(SESSION, s.name, force=True)
		move = frappe.get_all(MOVEMENT, filters={"counter_session": s.name}, pluck="name")[0]
		with self.assertRaises(refused):
			frappe.get_doc(MOVEMENT, move).cancel()
		with self.assertRaises(refused):
			frappe.delete_doc(MOVEMENT, move, force=True)
		self.assertEqual(flt(frappe.db.get_value(SESSION, s.name, "counted_cash")), 1286)

	def test_corrections_are_adjustment_records(self):
		s, _txn = self._busy_session()
		counter_service.close_session(s.name, counted(1276), "Short 10")
		frappe.set_user(CASHIER)
		with self.assertRaises(frappe.PermissionError):
			counter_service.record_movement(s.name, "Adjustment", -10, "Counting correction")
		frappe.set_user(MANAGER)
		adj = counter_service.record_movement(s.name, "Adjustment", -10, "Unrecorded payout", "BILL-9")
		self.assertTrue(adj.after_closing)
		doc = frappe.get_doc(SESSION, s.name)
		self.assertEqual(flt(doc.variance), -10)  # original closing figures unchanged
		self.assertEqual((flt(doc.post_close_adjustments), flt(doc.adjusted_variance)), (-10, 0))
		self.assertEqual(doc.review_status, "Pending Review")
		reviewed = counter_service.review_session(s.name, "Payout voucher found")
		self.assertEqual((reviewed.review_status, reviewed.reviewed_by), ("Reviewed", MANAGER))


class TestReconciliation(CounterTestCase):
	"""Opening ₹2,871, then each way the drawer can end the day."""

	OPENING = 2871

	def sell(self, payments, item="SEED-001", qty=10):
		"""SEED-001 x10 = 1,180 with tax; FERT-001 x20 = 5,900."""
		txn, status = self.sale(lines=[{"site_connection": ASFSL, "item_code": item, "qty": qty}])
		self.assertEqual(status["status"], "Completed")
		self.pay(txn.name, [{"mode_of_payment": mode, "amount": amount} for mode, amount in payments])
		return txn

	def close(self, session, actual, expected, result, note=None):
		frappe.set_user(CASHIER)
		doc = counter_service.close_session(session.name, counted(actual), note, expected_cash=expected)
		stored = frappe.get_doc(SESSION, session.name)
		self.assertEqual((stored.status, stored.docstatus), ("Closed", 1))
		self.assertEqual((flt(stored.opening_cash), flt(stored.expected_cash), flt(stored.counted_cash), flt(stored.variance)),
			(self.OPENING, expected, actual, actual - expected))
		self.assertEqual(stored.variance_status, result)
		self.assertEqual(sum(flt(r.denomination) * r.quantity for r in stored.closing_denominations), actual)
		return doc

	def test_1_no_sales(self):
		self.close(self.open(cash=self.OPENING), 2871, 2871, "Cash Matched")

	def test_2_cash_sales(self):
		s = self.open(cash=self.OPENING)
		self.sell([(CASH, 1000), (UPI, 180)])
		self.close(s, 3871, 3871, "Cash Matched")

	def test_3_cash_out(self):
		s = self.open(cash=self.OPENING)
		self.sell([(CASH, 1000), (UPI, 180)])
		frappe.set_user(MANAGER)  # above the cashier's cash-out limit
		counter_service.record_movement(s.name, "Cash Out", 500, "Cash removed for bank deposit")
		self.close(s, 3371, 3371, "Cash Matched")

	def test_4_digital_payments_are_not_cash(self):
		s = self.open(cash=self.OPENING)
		self.sell([(CASH, 1000), (UPI, 180)])
		self.sell([(UPI, 5900)], item="FERT-001", qty=20)
		self.assertEqual(self.close(s, 3871, 3871, "Cash Matched").non_cash_total, 6080)

	def test_5_cash_refund(self):
		s = self.open(cash=self.OPENING)
		sale = self.sell([(CASH, 1000), (UPI, 180)])
		frappe.set_user(MANAGER)
		ret = return_service.create_return(sale.name, [{"original_item": sale.items[0].name, "qty": 2}])  # 236
		preview = checkout_service.prepare(ret.name)
		confirm(ret.name, preview["preview_hash"])
		self.pay(ret.name, [{"mode_of_payment": CASH, "amount": 200}, {"mode_of_payment": UPI, "amount": 36}])
		self.close(s, 3671, 3671, "Cash Matched")

	def test_6_excess_and_7_short_need_a_note(self):
		for terminal, actual, result in ((T1, 2971, "Cash Excess"), (T2, 2771, "Cash Short")):
			with self.subTest(result=result):
				s = self.open(terminal=terminal, cash=self.OPENING)
				for note in (None, "   "):
					with self.assertRaises(SanvidhiPOSError):
						counter_service.close_session(s.name, counted(actual), note)
				self.assertEqual(frappe.db.get_value(SESSION, s.name, "status"), "Open")
				doc = self.close(s, actual, 2871, result, "Checked twice")
				self.assertEqual(doc.closing_notes, "Checked twice")
				self.assertFalse(frappe.db.exists(MOVEMENT, {"counter_session": s.name}))  # nothing added to balance it

	def test_8_pending_checkout_blocks_until_resolved(self):
		s = self.open(cash=self.OPENING)
		self.asfsl.fail("frappe.client.insert", "error417")
		txn = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], terminal=T1)
		self.assertFalse(checkout_service.prepare(txn.name)["ready"])
		blocking = counter_service.session_view(s.name)["summary"]["blocking_checkouts"]
		self.assertEqual([(b["name"], b["status"]) for b in blocking], [(txn.name, "Pending")])
		self.assertTrue(blocking[0]["last_error"])
		with self.assertRaises(InvalidStateError):
			counter_service.close_session(s.name, counted(2871))
		self.assertEqual(self.txn(txn.name).status, "Pending")  # closing never resolves it by itself
		self.assertTrue(get_transaction(txn.name)["can_release"])

		checkout_service.back_to_cart(txn.name)
		self.assertFalse(get_transaction(txn.name)["can_release"])
		self.close(s, 2871, 2871, "Cash Matched")

	def test_only_the_owner_or_a_manager_can_release_a_checkout(self):
		self.open(cash=self.OPENING)
		txn = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], terminal=T1)
		checkout_service.prepare(txn.name)
		for user, allowed in ((CASHIER, True), (MANAGER, True), (AUDITOR, False)):
			frappe.set_user(user)
			with self.subTest(user=user):
				self.assertEqual(get_transaction(txn.name)["can_release"], allowed)

	def test_close_refused_when_expected_cash_changed_while_counting(self):
		s = self.open(cash=self.OPENING)
		seen = self.fig(s.name)["expected_cash"]
		counter_service.record_movement(s.name, "Cash In", 100, "Float replenishment")
		with self.assertRaises(InvalidStateError):
			counter_service.close_session(s.name, counted(2871), "Short 100", expected_cash=seen)
		self.close(s, 2971, 2971, "Cash Matched")

	def test_empty_drawer_is_recorded_as_short(self):
		s = self.open(cash=self.OPENING)
		self.close(s, 0, 2871, "Cash Short", "Cash handed to the manager")

	def test_closed_drawer_takes_no_payment_or_checkout(self):
		"""The session was read as open, then closed by someone else before the payment was saved."""
		s = self.open(cash=self.OPENING)
		txn = self.sell([(CASH, 1180)])
		pending = save_cart(PROFILE, [{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], terminal=T1)
		self.close(s, 4051, 4051, "Cash Matched")
		with patch.object(counter_service, "open_sessions", return_value=[s.name]):
			with self.assertRaises(InvalidStateError):
				counter_service.session_for_payment(self.txn(txn.name))
			with self.assertRaises(InvalidStateError):
				counter_service.require_checkout_session(self.txn(pending.name), hold=True)


class TestCounterPermissions(CounterTestCase):
	def test_role_permissions(self):
		s = self.open()
		for user in (AUDITOR, NOBODY):
			frappe.set_user(user)
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				counter_service.open_session(T2, counted(10))
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				counter_service.record_movement(s.name, "Cash In", 10, "x")
		frappe.set_user(AUDITOR)
		self.assertEqual(counter_service.session_view(s.name)["session"]["name"], s.name)  # read-only view
		with self.assertRaises(frappe.PermissionError):
			counter_service.close_session(s.name, counted(1000))
		frappe.set_user(OTHER_CASHIER)
		for fn in (lambda: counter_service.session_view(s.name), lambda: counter_service.close_session(s.name, counted(1000)),
			lambda: counter_service.record_movement(s.name, "Cash In", 1, "x")):
			with self.assertRaises(frappe.PermissionError):
				fn()
		frappe.set_user(CASHIER)
		with self.assertRaises(frappe.PermissionError):
			counter_service.review_session(s.name)
		# No role may create, write or delete these records through Desk or REST.
		for user in (CASHIER, MANAGER, AUDITOR):
			for dt in (SESSION, MOVEMENT):
				for ptype in ("create", "write", "delete", "cancel"):
					with self.subTest(user=user, dt=dt, ptype=ptype):
						self.assertFalse(frappe.has_permission(dt, ptype, user=user))
		self.assertTrue(frappe.has_permission(SESSION, "read", user=AUDITOR))

	def test_direct_insert_refused(self):
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc({"doctype": SESSION, "terminal": T1, "cashier": CASHIER, "currency": "INR"}).insert(ignore_permissions=True)

	def test_audit_history(self):
		s = self.open()
		move = counter_service.record_movement(s.name, "Cash Out", 20, "Petty cash expense", "BILL-1")
		self.assertEqual((move.recorded_by, move.counter_session, move.movement_type, move.reason, move.reference_no),
			(CASHIER, s.name, "Cash Out", "Petty cash expense", "BILL-1"))
		self.assertTrue(move.posting_datetime)
		counter_service.close_session(s.name, counted(980))
		ops = frappe.get_all("Sanvidhi Operation Log", filters={"transaction_ref": s.name}, pluck="operation", order_by="creation asc")
		self.assertEqual(ops, ["Counter Opened", "Cash Out", "Counter Closed"])
		self.assertTrue(frappe.get_meta(SESSION).track_changes and frappe.get_meta(MOVEMENT).track_changes)


class TestMultipleCounters(CounterTestCase):
	def test_multiple_terminals_and_cashiers(self):
		s1 = self.open(user=CASHIER, terminal=T1, cash=100)
		s2 = self.open(user=OTHER_CASHIER, terminal=T2, cash=200)
		t1, _ = self.sale(user=CASHIER, terminal=T1)
		self.pay(t1.name, [{"mode_of_payment": CASH, "amount": 236}])
		t2, _ = self.sale(user=OTHER_CASHIER, terminal=T2)
		self.pay(t2.name, [{"mode_of_payment": CASH, "amount": 100}, {"mode_of_payment": UPI, "amount": 136}])
		self.assertEqual(self.fig(s1.name)["expected_cash"], 336)
		self.assertEqual(self.fig(s2.name)["expected_cash"], 300)

		frappe.set_user(MANAGER)
		active = counter_service.overview()["active"]  # a development site may have its own open counters
		self.assertEqual({a["name"] for a in active if a["terminal"] in (T1, T2)}, {s1.name, s2.name})
		frappe.set_user(OTHER_CASHIER)
		ov = counter_service.overview()
		self.assertEqual([a["name"] for a in ov["active"]], [s2.name])
		self.assertEqual(ov["scope"], "mine")

	def test_partial_checkout_recovery_does_not_change_closed_session(self):
		s = self.open(cash=0)
		self.sai.fail("frappe.client.submit", "error500")
		txn, status = self.sale(lines=[{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1},
			{"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}])
		self.assertEqual(status["status"], "Partially Completed")
		self.pay(txn.name, [{"mode_of_payment": CASH, "amount": 118, "intended_site": ASFSL}, {"mode_of_payment": UPI, "amount": 1416, "intended_site": SAI}])
		self.assertEqual(self.fig(s.name)["cash_sales"], 118)  # partially completed sale cash is in the drawer
		closed = counter_service.close_session(s.name, counted(118))
		frappe.set_user(MANAGER)
		self.assertEqual(retry_service.retry_transaction(txn.name)["status"], "Completed")
		after = frappe.get_doc(SESSION, s.name)
		self.assertEqual((flt(after.cash_sales), flt(after.expected_cash), flt(after.variance)), (flt(closed.cash_sales), 118, 0))
		self.assertEqual(self.txn(txn.name).payments[0].counter_session, s.name)
		self.assertEqual(len(self.sai.invoices(docstatus=1)), 1)
