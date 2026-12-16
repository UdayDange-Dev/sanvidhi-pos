# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Money entered on a business site that may be the money the POS received; businesses, invoices and currencies that
stop a collection; and what only a manager may decide. All sites are fake."""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, flt, now_datetime

from sanvidhi_pos.api import dues as dues_api
from sanvidhi_pos.api.transactions import get_transaction, recovery_queue
from sanvidhi_pos.services import balance_service, checkout_service, due_service, payment_service, posting_service, reconciliation_service, return_service
from sanvidhi_pos.services.customer_service import MAPPING
from sanvidhi_pos.tests.test_dues import DUE, cash
from sanvidhi_pos.tests.test_posting import PAYMENT, TXN, PostingTestCase
from sanvidhi_pos.tests.utils import ASFSL, AUDITOR, CASHIER, MANAGER, PROFILE, SAI, UPI, confirm
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError

CASE = "Sanvidhi Payment Reconciliation"
A, S = "CUST-ASF-01", "CUST-SAI-01"


class ReconciliationTestCase(PostingTestCase):
	"""600 due at ASFSL and 400 at SAI. The POS received 500 and has not posted it: 300 and 200."""

	def received(self):
		self.old_dues()
		self.session = self.open(cash=0).name
		self.doc = self.collect(cash(500))
		self.row = next(p for p in self.doc.payments if p.intended_site == ASFSL)
		return self.doc

	def invoice(self, name="OLD-A", site=ASFSL):
		b = next(b for b in self.balances()["businesses"] if b["site_connection"] == site)
		return next((i for i in b["invoices"] if i["invoice"] == name), None)

	def case(self, invoice="OLD-A", site=ASFSL):
		return frappe.get_doc(CASE, {"site_connection": site, "remote_invoice": invoice})

	def blocked(self, balances=None, **kw):
		b = balances or self.balances(**kw)
		count = self.collections()
		with self.assertRaises(InvalidStateError):
			self.collect(cash(1), b, **kw)
		with self.assertRaises(InvalidStateError):
			due_service.preview(b["balance_hash"], cash(1))
		self.assertEqual(self.collections(), count)
		return [(x["site_connection"], x["invoice"], x["kind"]) for x in b["blockers"]]

	def review(self, invoice="OLD-A", site=ASFSL):
		frappe.set_user(MANAGER)
		return dues_api.review_payments(site, invoice)

	def link(self, entry, reason="Receipt number agrees", row=None, parent=None, parenttype=DUE):
		frappe.set_user(MANAGER)
		return dues_api.link_payment_entry(parenttype, parent or self.doc.name, (row or self.row).name, entry, reason)

	def separate(self, voucher, reason="Customer paid twice", kind="Payment Entry", invoice="OLD-A"):
		frappe.set_user(MANAGER)
		return dues_api.confirm_independent(ASFSL, invoice, kind, voucher, reason)


class TestSameMoney(ReconciliationTestCase):
	def test_possible_duplicate_blocks_and_is_shown(self):
		self.received()
		self.assertEqual(self.invoice()["due"], 300)
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		self.assertEqual(self.blocked(), [(ASFSL, "OLD-A", "reconcile")])
		case = self.case()
		self.assertEqual((case.status, case.site_outstanding, case.unposted, case.unexplained, case.customer, case.source),
			("Reconciliation Required", 300, 300, 300, self.customer, self.doc.name))
		r = self.review()
		self.assertEqual((r["site_outstanding"], r["due"], r["required"]), (300, 0, True))
		self.assertEqual([(p["parent"], p["amount"], p["posting_status"]) for p in r["payments"]], [(self.doc.name, 300, "Not Posted")])
		self.assertEqual([(c["voucher"], c["left"]) for c in r["candidates"]], [("PE-1", 300)])
		sign = r["candidates"][0]["signs"][0]
		self.assertTrue(sign["amount"] and not sign["key"] and not sign["source"])
		self.assertEqual([q.remote_invoice for q in recovery_queue(section="reconciliations")["rows"] if q.site_connection == ASFSL], ["OLD-A"])

	def test_same_amount_is_never_taken_as_proof(self):
		"""Amount, date and method all agree: still a person decides."""
		self.received()
		for amount in (300, 299, 50):
			with self.subTest(amount=amount):
				entry = self.asfsl.add_entry("OLD-A", amount)
				self.assertEqual(self.blocked(), [(ASFSL, "OLD-A", "reconcile")])
				self.asfsl.cancel_entry(entry)
				self.assertEqual((self.invoice()["due"], self.case().status), (300, "Reconciled"))

	def test_linked_as_the_same_money(self):
		self.received()
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		self.balances()
		for reason in (None, "  "):
			with self.assertRaises(SanvidhiPOSError):
				self.link("PE-1", reason)
		out = self.link("PE-1")
		self.assertEqual((out["review"]["required"], out["review"]["due"]), (False, 300))
		case = self.case()
		d = case.decisions[0]
		self.assertEqual((case.status, case.resolved_by, d.action, d.voucher, d.amount, d.reason, d.decided_by, d.payment, d.payment_parent),
			("Reconciled", MANAGER, "Linked", "PE-1", 300, "Receipt number agrees", MANAGER, self.row.name, self.doc.name))
		self.assertTrue(d.decided_on)
		frappe.set_user(CASHIER)
		self.assertEqual(self.due_by_site(), {ASFSL: 300, SAI: 200})
		self.assertEqual(self.shares(self.collect(cash(500)).name, DUE), {ASFSL: 300, SAI: 200})

	def test_confirmed_as_separate_money(self):
		self.received()
		self.asfsl.add_entry("OLD-A", 200, "PE-1")
		self.balances()
		with self.assertRaises(SanvidhiPOSError):
			self.separate("PE-1", " ")
		with self.assertRaises(SanvidhiPOSError):
			self.separate("PE-2")
		out = self.separate("PE-1")
		self.assertEqual((out["review"]["required"], out["review"]["due"]), (False, 100))  # 600 - 200 - 300
		with self.assertRaises(InvalidStateError):  # decided once
			self.separate("PE-1")
		frappe.set_user(CASHIER)
		self.assertEqual(self.due_by_site(), {ASFSL: 100, SAI: 200})
		self.asfsl.add_entry("OLD-A", 50, "PE-2")  # a new entry asks a new question
		self.assertEqual(self.blocked(), [(ASFSL, "OLD-A", "reconcile")])

	def test_separate_entry_cancelled_later(self):
		self.received()
		self.asfsl.add_entry("OLD-A", 200, "PE-1")
		self.separate("PE-1")
		self.asfsl.cancel_entry("PE-1")
		frappe.set_user(CASHIER)
		self.assertEqual(self.invoice()["due"], 300)
		self.asfsl.add_entry("OLD-A", 200, "PE-2")  # the old decision does not cover it
		self.assertEqual(self.blocked(), [(ASFSL, "OLD-A", "reconcile")])

	def test_separate_then_linked_after_all(self):
		self.received()
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		self.assertEqual(self.separate("PE-1")["review"]["due"], 0)
		self.assertEqual(self.link("PE-1", "The bank confirmed it was the same")["review"]["due"], 300)
		self.assertEqual([d.action for d in self.case().decisions], ["Independent", "Linked"])

	def test_unidentified_difference_without_a_payment_entry(self):
		self.received()
		self.asfsl.add_journal("OLD-A", 120, "JV-1")
		self.assertEqual(self.blocked(), [(ASFSL, "OLD-A", "reconcile")])
		r = self.review()
		self.assertEqual((r["candidates"], r["not_an_entry"]), ([], 120))
		for bad in ("JV-9", ""):
			with self.assertRaises(SanvidhiPOSError):
				self.separate(bad, kind="Journal Entry")
		self.assertEqual(self.separate("JV-1", kind="Journal Entry")["review"]["due"], 180)
		self.asfsl.tables["Journal Entry"][0]["docstatus"] = 2
		self.asfsl._find_invoice("OLD-A")["outstanding_amount"] = 600
		self.assertEqual(self.review()["due"], 300)

	def test_entry_with_the_key_of_a_payment_cannot_be_separate(self):
		self.received()
		key = reconciliation_service.marker(frappe.db.get_value(PAYMENT, self.row.name, "idempotency_key") or "K")
		frappe.db.set_value(PAYMENT, self.row.name, "idempotency_key", key[6:-1])
		self.asfsl.add_entry("OLD-A", 300, "PE-1", remarks=f"x {key}")
		self.assertTrue(self.review()["candidates"][0]["signs"][0]["key"])
		with self.assertRaises(InvalidStateError):
			self.separate("PE-1")
		self.assertFalse(self.link("PE-1")["review"]["required"])

	def test_linked_entry_cancelled_on_the_site(self):
		self.received()
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		self.link("PE-1")
		self.asfsl.cancel_entry("PE-1")
		frappe.set_user(CASHIER)
		self.assertEqual(self.blocked(), [(ASFSL, "OLD-A", "reconcile")])
		self.assertTrue(self.review()["payments"][0]["missing"])
		with self.assertRaises(SanvidhiPOSError):
			dues_api.release_payment_entry(DUE, self.doc.name, self.row.name, "")
		out = dues_api.release_payment_entry(DUE, self.doc.name, self.row.name, "Cancelled there")
		self.assertEqual((out["review"]["required"], out["review"]["due"]), (False, 300))
		self.assertEqual(frappe.db.get_value(PAYMENT, self.row.name, ["posting_status", "remote_payment_entry"]), ("Not Posted", None))
		self.assertEqual([d.action for d in self.case().decisions], ["Linked", "Released"])

	def test_wrong_link_is_released_but_never_an_entry_of_the_pos(self):
		self.received()
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		self.link("PE-1")
		dues_api.release_payment_entry(DUE, self.doc.name, self.row.name, "Wrong entry")
		self.assertTrue(self.review()["required"])
		frappe.set_user(CASHIER)
		self.switch_on()
		self.asfsl.add_invoice("NEW-A", A, 600)
		self.asfsl._find_invoice("OLD-A")["outstanding_amount"] = 0
		doc = self.collect(cash(100))
		row = next(p for p in doc.payments if p.intended_site == ASFSL)
		self.assertEqual(row.reload() and None or frappe.db.get_value(PAYMENT, row.name, "posting_status"), "Posted")
		frappe.set_user(MANAGER)
		with self.assertRaises(InvalidStateError):
			dues_api.release_payment_entry(DUE, doc.name, row.name, "x")

	def test_paid_on_the_site_before_the_pos_received_anything(self):
		"""Those entries cannot be the money of the POS, so nobody is asked about them."""
		self.asfsl.add_invoice("OLD-A", A, 600)
		self.sai.add_invoice("OLD-S", S, 400)
		self.asfsl.add_entry("OLD-A", 100, "PE-0")
		self.asfsl.add_journal("OLD-A", 50, "JV-0")
		self.open(cash=0)
		self.assertEqual(self.due_by_site(), {ASFSL: 450, SAI: 400})
		self.collect(cash(425))
		self.assertEqual([(d.action, d.voucher, d.amount) for d in self.case().decisions], [("Before Collection", "PE-0", 100), ("Before Collection", None, 50)])
		self.assertEqual(self.due_by_site(), {ASFSL: 225, SAI: 200})
		self.asfsl.add_entry("OLD-A", 225, "PE-1")
		self.assertEqual(self.blocked(), [(ASFSL, "OLD-A", "reconcile")])
		self.assertEqual([c["voucher"] for c in self.review()["candidates"]], ["PE-1"])

	def test_sale_with_due_entered_by_hand(self):
		self.open(cash=0)
		name = self.sold(cash(500), 500)
		invoice = self.txn(name).payments[0].remote_invoice
		self.asfsl.add_entry(invoice, 495, "PE-1")
		self.assertEqual(self.blocked(), [(ASFSL, invoice, "reconcile")])
		states = {b["site_connection"]: b["allocation_status"] for b in get_transaction(name)["status"]["balances"]}
		self.assertEqual(states[ASFSL], "Reconciliation Required")
		with self.assertRaises(InvalidStateError):  # a correction is no way around it
			self.pay(name, cash(1000))
		self.assertFalse(self.link("PE-1", row=self.txn(name).payments[0], parent=name, parenttype=TXN)["review"]["required"])
		self.assertNotEqual({b["site_connection"]: b["allocation_status"] for b in get_transaction(name)["status"]["balances"]}[ASFSL], "Reconciliation Required")
		frappe.set_user(CASHIER)
		self.assertEqual(self.due_by_site(), {ASFSL: 495, SAI: 5})

	def test_nothing_can_be_owed_so_nothing_is_blocked(self):
		"""600 paid at the POS, 400 also entered by hand: whatever the answer, the customer owes nothing here."""
		self.asfsl.add_invoice("OLD-A", A, 600)
		self.sai.add_invoice("OLD-S", S, 400)
		self.open(cash=0)
		self.collect(cash(1000))
		self.asfsl.add_entry("OLD-A", 400, "PE-1")
		b = self.balances()
		self.assertEqual((b["blockers"], b["total_due"], self.case().status), ([], 0, "Reconciliation Required"))

	def test_manager_leaves_the_invoice_out(self):
		self.received()
		self.asfsl.add_invoice("OLD-B", A, 100)
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		out = [{"site_connection": ASFSL, "invoice": "OLD-A", "reason": "Accountant is checking"}]
		with self.assertRaises(frappe.PermissionError):
			self.balances(exclude=out)
		frappe.set_user(MANAGER)
		b = self.balances(exclude=out)
		self.assertEqual((b["blockers"], b["total_due"], b["excluded"][0]["known"]), ([], 300, False))
		doc = self.collect([{"mode_of_payment": UPI, "amount": 30}], b, exclude=out)
		self.assertEqual({(p.remote_invoice, p.amount) for p in doc.payments}, {("OLD-B", 10), ("OLD-S", 20)})
		x = doc.exclusions[0]
		self.assertEqual((x.remote_invoice, x.reason, x.outstanding, x.outstanding_known), ("OLD-A", "Accountant is checking", 300, 0))
		self.assertEqual(self.case().status, "Reconciliation Required")

	def test_refund_entered_by_hand(self):
		self.open(cash=0)
		name = self.sold(cash(1592), 398, qty=2)  # ASFSL 1584 of 1980
		original = self.asfsl.invoices(docstatus=1, is_return=0)[0]
		self.asfsl.add_entry(original["name"], 1584, "PE-1")
		self.link("PE-1", row=self.txn(name).payments[0], parent=name, parenttype=TXN)
		ret = return_service.create_return(name, [{"original_item": self.txn(name).items[0].name, "qty": 1}])
		confirm(ret.name, checkout_service.prepare(ret.name)["preview_hash"])
		self.pay(ret.name, cash(594))
		note = self.asfsl.invoices(docstatus=1, is_return=1)[0]
		self.assertEqual(self.review(original["name"])["required"], False)
		self.asfsl.add_entry(note["name"], 594, "PE-R")
		r = self.review(note["name"])  # the credit note leads to its invoice
		self.assertEqual((r["invoice"], r["required"], r["open_refund"], r["refund_unposted"]), (original["name"], True, 594, 594))
		out = self.link("PE-R", row=self.txn(ret.name).payments[0], parent=ret.name, parenttype=TXN)
		self.assertFalse(out["review"]["required"])
		self.assertEqual(self.case(original["name"]).decisions[-1].document, note["name"])
		self.assertEqual(out["review"]["due"], 0)


class TestPostingAndReconciliation(ReconciliationTestCase):
	def test_nothing_is_posted_over_an_unknown_entry(self):
		self.old_dues()
		self.open(cash=0)
		self.switch_on()
		with patch.object(posting_service, "enqueue"):
			doc = self.collect(cash(250))  # 150 and 100
		self.asfsl.add_entry("OLD-A", 150, "PE-1")  # 450 still open: the amount alone would fit
		posting_service.post_all(DUE, doc.name)
		self.assertEqual(self.states(doc.name, DUE), ["Failed", "Posted"])
		self.assertEqual([e["name"] for e in self.asfsl.entries()], ["PE-1"])
		row = doc.payments[0]
		self.assertIn("PE-1", frappe.db.get_value(PAYMENT, row.name, "posting_error"))
		self.separate("PE-1")
		self.assertEqual(dues_api.retry_posting(DUE, doc.name, row.name)["posting_status"], "Posted")
		self.assertEqual(self.review()["due"], 300)

	def test_posting_after_payments_from_before(self):
		self.old_dues()
		self.asfsl.add_entry("OLD-A", 100, "PE-0")
		self.open(cash=0)
		self.switch_on()
		self.assertEqual(self.states(self.collect(cash(450)).name, DUE), ["Posted", "Posted"])
		self.assertEqual(self.due_by_site(), {ASFSL: 250, SAI: 200})
		self.assertEqual(self.states(self.collect([*cash(90), {"mode_of_payment": UPI, "amount": 90}]).name, DUE), ["Posted"] * 4)

	def test_second_payment_waits_for_the_first_without_an_answer(self):
		self.old_dues()
		self.open(cash=0)
		self.switch_on()
		self.asfsl.fail("frappe.client.submit", "timeout_after")
		doc = self.collect([*cash(100), {"mode_of_payment": UPI, "amount": 100}])
		self.assertEqual(self.states(doc.name, DUE), ["Outcome Unknown", "Posted", "Not Posted", "Posted"])
		self.assertEqual(self.blocked(), [(ASFSL, "OLD-A", "reconcile")])  # the entry is there, the POS does not know it yet
		self.age(doc.name)
		frappe.db.set_value("Sanvidhi Site Connection", ASFSL, "enable_automatic_retry", 1)
		posting_service.auto_post()
		self.age(doc.name)
		posting_service.auto_post()
		self.assertEqual((self.states(doc.name, DUE), len(self.asfsl.entries(None))), (["Posted"] * 4, 2))
		self.assertEqual((self.due_by_site(), self.case().status), ({ASFSL: 480, SAI: 320}, "Reconciled"))

	def test_posted_while_the_site_was_read(self):
		self.old_dues()
		self.open(cash=0)
		self.switch_on()
		doc = self.collect(cash(500))
		frappe.db.set_value(PAYMENT, {"parent": doc.name, "intended_site": ASFSL}, "posted_on", add_to_date(now_datetime(), minutes=5))
		self.assertEqual([(x["site_connection"], x["kind"]) for x in self.balances()["blockers"]], [(ASFSL, "unavailable")])

	def test_cancelled_by_hand_is_posted_again_only_by_a_manager(self):
		self.old_dues()
		self.open(cash=0)
		self.switch_on()
		self.doc = self.collect(cash(500))
		self.row = self.doc.payments[0]
		self.asfsl.cancel_entry("ACC-PAY-00001")
		self.assertEqual(self.blocked(), [(ASFSL, "OLD-A", "reconcile")])
		frappe.set_user(MANAGER)
		dues_api.release_payment_entry(DUE, self.doc.name, self.row.name, "Cancelled by mistake")
		posting_service.auto_post()
		self.assertEqual(self.states(self.doc.name, DUE), ["Failed", "Posted"])
		self.assertEqual(dues_api.retry_posting(DUE, self.doc.name, self.row.name)["posting_status"], "Posted")
		self.assertEqual((len(self.asfsl.entries()), self.review()["due"]), (1, 300))


class TestBusinessesThatStopACollection(ReconciliationTestCase):
	def test_every_problem_of_a_business_blocks(self):
		self.old_dues()
		self.open()
		mapping = {"customer": self.customer, "site_connection": SAI}
		name = frappe.db.get_value(MAPPING, mapping)
		conn = ("Sanvidhi Site Connection", SAI)
		customer = next(c for c in self.sai.tables["Customer"] if c["name"] == S)
		self.assertFalse(self.balances()["blockers"])
		for label, kind, on, off in (
			("no link", "not_linked", lambda: frappe.db.set_value(MAPPING, name, "enabled", 0), lambda: frappe.db.set_value(MAPPING, name, "enabled", 1)),
			("unknown customer", "invalid_customer", lambda: customer.update(name="GONE"), lambda: customer.update(name=S)),
			("disabled customer", "invalid_customer", lambda: customer.update(disabled=1), lambda: customer.update(disabled=0)),
			("down", "unavailable", lambda: setattr(self.sai, "down", True), lambda: setattr(self.sai, "down", False)),
			("no access", "unavailable", lambda: self.sai.denied_doctypes.add("Sales Invoice"), lambda: self.sai.denied_doctypes.clear()),
			("wrong key", "unavailable", lambda: setattr(self.sai, "api_key", "x"), lambda: setattr(self.sai, "api_key", "sai-key")),
			("not tested", "unavailable", lambda: frappe.db.set_value(*conn, "connection_status", "Failed"), lambda: frappe.db.set_value(*conn, "connection_status", "Connected")),
			("disabled", "unavailable", lambda: frappe.db.set_value(*conn, "enabled", 0), lambda: frappe.db.set_value(*conn, "enabled", 1)),
		):
			with self.subTest(label=label):
				on()
				self.assertEqual(self.blocked(), [(SAI, None, kind)])
				off()
				self.assertEqual(self.balances()["blockers"], [])  # corrected: collecting works again
		self.assertEqual(self.shares(self.collect(cash(500)).name, DUE), {ASFSL: 300, SAI: 200})

	def test_only_a_manager_with_a_reason_leaves_a_business_out(self):
		self.old_dues()
		s = self.open(cash=0).name
		out = [{"site_connection": SAI, "reason": "Server is moving"}]
		b = self.balances()
		for bad in (out, [SAI], [{"site_connection": SAI}]):
			with self.subTest(bad=bad), self.assertRaises(frappe.PermissionError):
				dues_api.get_balances(self.customer, PROFILE, frappe.as_json(bad))
			with self.assertRaises(frappe.PermissionError):
				dues_api.collect(self.customer, b["balance_hash"], "r", cash(100), PROFILE, "SPOS-T1", frappe.as_json(bad))
		frappe.set_user(MANAGER)
		for bad in ([SAI], [{"site_connection": SAI}], [{"site_connection": SAI, "reason": " "}], [{"site_connection": "NOPE", "reason": "x"}]):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				self.balances(exclude=bad)
		shown = self.balances(exclude=out)
		p = due_service.preview(shown["balance_hash"], cash(100))
		self.assertEqual([(x["site_name"], x["reason"], x["outstanding"], x["known"]) for x in p["excluded"]], [("SAI Test", "Server is moving", 400, True)])
		with self.assertRaises(InvalidStateError):  # what was shown without SAI cannot be collected with it
			self.collect([{"mode_of_payment": UPI, "amount": 100}], shown)
		doc = self.collect([{"mode_of_payment": UPI, "amount": 100}], shown, exclude=out)
		x = doc.exclusions[0]
		self.assertEqual((x.site_connection, x.customer, x.remote_customer, x.reason, x.excluded_by, x.outstanding, x.outstanding_known, x.currency),
			(SAI, self.customer, S, "Server is moving", MANAGER, 400, 1, "INR"))
		self.assertTrue(x.excluded_on)
		self.assertEqual((self.shares(doc.name, DUE), due_service.view(doc)["exclusions"][0]["reason"], self.fig(s)["cash_dues"]), ({ASFSL: 100}, "Server is moving", 0))

	def test_left_out_without_a_link_records_that_nothing_is_known(self):
		self.old_dues()
		frappe.db.delete(MAPPING, {"customer": self.customer, "site_connection": SAI})
		self.open()
		frappe.set_user(MANAGER)
		out = [{"site_connection": SAI, "reason": "Never bought there"}]
		doc = self.collect([{"mode_of_payment": UPI, "amount": 100}], self.balances(exclude=out), exclude=out)
		self.assertEqual((doc.exclusions[0].outstanding_known, doc.exclusions[0].outstanding), (0, 0))
		self.assertTrue(doc.exclusions[0].problem)


class TestCurrency(ReconciliationTestCase):
	def test_one_currency(self):
		for currency in ("INR", "USD"):
			with self.subTest(currency=currency):
				for site, customer in ((self.asfsl, A), (self.sai, S)):
					site.tables["Sales Invoice"].clear()
					site.add_invoice(f"{currency}-1", customer, 100, currency=currency, party_account_currency=currency)
				b = self.balances()
				self.assertEqual((b["currency"], b["blockers"], b["total_due"]), (currency, [], 200))

	def test_mixed_currency_is_blocked_and_never_hidden(self):
		self.old_dues()
		self.asfsl.add_invoice("USD-1", A, 70, currency="USD", party_account_currency="USD")
		self.open()
		b = self.balances()
		self.assertEqual(self.blocked(b), [(ASFSL, "USD-1", "currency")])
		self.assertEqual((b["currency"], b["total_due"]), ("INR", 1000))
		frappe.set_user(MANAGER)
		out = [{"site_connection": ASFSL, "invoice": "USD-1", "reason": "Paid by bank in USD"}]
		doc = self.collect([{"mode_of_payment": UPI, "amount": 500}], self.balances(exclude=out), exclude=out)
		x = doc.exclusions[0]
		self.assertEqual((doc.currency, x.remote_invoice, x.currency, x.outstanding, x.outstanding_known, x.reason), ("INR", "USD-1", "USD", 70, 1, "Paid by bank in USD"))
		self.assertEqual(self.shares(doc.name, DUE), {ASFSL: 300, SAI: 200})

	def test_one_business_in_another_currency(self):
		self.asfsl.add_invoice("INR-1", A, 100)
		self.sai.add_invoice("USD-1", S, 70, currency="USD", party_account_currency="USD")
		self.open()
		self.assertEqual(self.blocked(), [(SAI, "USD-1", "currency")])
		frappe.set_user(MANAGER)
		out = [{"site_connection": ASFSL, "reason": "Only USD today"}]
		b = self.balances(exclude=out)
		self.assertEqual((b["currency"], b["blockers"], b["total_due"]), ("USD", [], 70))

	def test_receivable_account_in_another_currency(self):
		self.asfsl.add_invoice("X-1", A, 100, currency="USD")
		self.open()
		self.assertEqual(self.blocked(), [(ASFSL, "X-1", "currency")])


class TestSafety(ReconciliationTestCase):
	def test_roles(self):
		self.received()
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		calls = (lambda: dues_api.review_payments(ASFSL, "OLD-A"), lambda: dues_api.confirm_independent(ASFSL, "OLD-A", "Payment Entry", "PE-1", "x"),
			lambda: dues_api.link_payment_entry(DUE, self.doc.name, self.row.name, "PE-1", "x"),
			lambda: dues_api.release_payment_entry(DUE, self.doc.name, self.row.name, "x"))
		for user in (CASHIER, AUDITOR):
			frappe.set_user(user)
			for n, call in enumerate(calls):
				with self.subTest(user=user, n=n), self.assertRaises(frappe.PermissionError):
					call()
		self.assertTrue(recovery_queue(section="reconciliations"))  # an auditor may look
		frappe.set_user(CASHIER)
		with self.assertRaises(frappe.PermissionError):
			recovery_queue(section="reconciliations")

	def test_the_record_cannot_be_edited_or_deleted(self):
		self.received()
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		self.balances()
		for user in (MANAGER, "Administrator"):
			frappe.set_user(user)
			case = self.case()
			case.status = "Reconciled"
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				case.save(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc(CASE, case.name, force=True)

	def test_decision_made_twice_at_the_same_time(self):
		self.received()
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		frappe.set_user(MANAGER)
		real = reconciliation_service._decided
		answers = iter([[], [1]])  # nothing when the manager looked, one decision after the lock
		with patch.object(reconciliation_service, "_decided", side_effect=lambda site, names: {"OLD-A": next(answers)}), \
			self.assertRaises(InvalidStateError):
			reconciliation_service.confirm_independent(ASFSL, "OLD-A", "Payment Entry", "PE-1", "x")
		self.assertFalse(real(ASFSL, ["OLD-A"]))

	def test_payment_changed_between_reading_and_saving(self):
		self.received()
		b = self.balances()
		real = due_service.payment_service.build_tenders

		def meanwhile(payments):
			frappe.db.set_value(PAYMENT, self.row.name, "status", "Reversed")
			return real(payments)

		with patch.object(due_service.payment_service, "build_tenders", side_effect=meanwhile), self.assertRaises(InvalidStateError):
			self.collect(cash(100), b)
		self.assertEqual(self.collections(), 1)

	def test_unpaid_stays_with_its_business(self):
		"""A payment is never moved to another business, whatever is left out or reconciled."""
		self.received()
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		self.link("PE-1")
		for p in frappe.get_doc(DUE, self.doc.name).payments:
			self.assertEqual((p.remote_invoice, p.amount), {ASFSL: ("OLD-A", 300), SAI: ("OLD-S", 200)}[p.intended_site])

	def test_site_fails_after_the_decision(self):
		"""The decision is kept; only the new figures are missing."""
		self.received()
		self.asfsl.add_entry("OLD-A", 300, "PE-1")
		frappe.set_user(MANAGER)
		with patch.object(dues_api.reconciliation_service, "open_review", side_effect=SanvidhiPOSError("down")):
			self.assertIsNone(self.link("PE-1")["review"])
		self.assertEqual(frappe.db.get_value(PAYMENT, self.row.name, "posting_status"), "Posted")

	def test_calls_per_site_do_not_grow_with_invoices(self):
		for n in range(40):
			self.asfsl.add_invoice(f"M-{n:03d}", A, 100)
			self.asfsl.add_entry(f"M-{n:03d}", 10)
		self.asfsl.calls.clear()
		self.assertEqual(self.due_by_site()[ASFSL], 3600)
		self.assertLessEqual(len(self.asfsl.calls), 4)  # customer, invoices, credit notes, Payment Entries


class TestExactShares(ReconciliationTestCase):
	def test_the_agreed_examples(self):
		for a, s, paid, share_a, share_s, due_a, due_s in ((990, 10, 500, 495, 5, 495, 5), (990, 10, 999, 989.01, 9.99, 0.99, 0.01), (990, 10, 1000, 990, 10, 0, 0),
			(3000, 2200, 4000, 2307.69, 1692.31, 692.31, 507.69), (3000, 2200, 2800, 1615.38, 1184.62, 1384.62, 1015.38), (3000, 2200, 4800, 2769.23, 2030.77, 230.77, 169.23)):
			with self.subTest(a=a, s=s, paid=paid):
				for site, customer, total in ((self.asfsl, A, a), (self.sai, S, s)):
					site.tables["Sales Invoice"].clear()
					site.add_invoice(f"E-{a}-{paid}", customer, total)
				frappe.set_user(CASHIER)
				doc = self.collect([{"mode_of_payment": UPI, "amount": paid}])
				self.assertEqual(self.shares(doc.name, DUE), {ASFSL: share_a, SAI: share_s})
				self.assertEqual({i.site_connection: flt(i.remaining, 2) for i in doc.invoices}, {ASFSL: due_a, SAI: due_s})
				self.assertEqual(flt(share_a + share_s, 2), paid)
