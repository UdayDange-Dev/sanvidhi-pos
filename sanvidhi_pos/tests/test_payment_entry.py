# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Automatic Payment Entries at checkout: after the submitted invoice, per business and method, read back and
matched, never duplicated. The business sites are fakes; nothing leaves the test."""

from unittest.mock import patch

import frappe

from sanvidhi_pos.api import dues as dues_api
from sanvidhi_pos.api.transactions import get_transaction, recovery_queue
from sanvidhi_pos.services import checkout_service, posting_service, retry_service
from sanvidhi_pos.services.cart_service import save_cart
from sanvidhi_pos.services.product_service import sync_site_products
from sanvidhi_pos.services.receipt_service import get_receipt
from sanvidhi_pos.tests.test_counter import T1
from sanvidhi_pos.tests.test_dues import cash
from sanvidhi_pos.tests.test_posting import CONN, PAYMENT, PostingTestCase
from sanvidhi_pos.tests.utils import ASFSL, CARD, CASHIER, MANAGER, PROFILE, SAI, UPI
from sanvidhi_pos.utils.exceptions import InvalidStateError

ROW_FIELDS = ["name", "intended_site", "mode_of_payment", "amount", "posting_status", "remote_payment_entry", "remote_invoice",
	"posting_verified_on", "remote_outstanding_after", "posting_error", "posting_attempts"]


def upi(amount, ref="U-1"):
	return {"mode_of_payment": UPI, "amount": amount, "reference_no": ref}


def card(amount, ref="C-1"):
	return {"mode_of_payment": CARD, "amount": amount, "reference_no": ref}


class EntryTestCase(PostingTestCase):
	"""Besides the 990 + 10 sale: invoices of 6000 (ASFSL) and 4000 (SAI), and 2159 (ASFSL) for the approved examples."""

	def setUp(self):
		super().setUp()
		self.asfsl.add_item("ITEM-6000", 5084.75, stock=50)
		self.asfsl.add_item("ITEM-2159", 1829.66, stock=50)
		self.sai.add_item("ITEM-4000", 3389.83, stock=50)
		sync_site_products(ASFSL)
		sync_site_products(SAI)

	def checkout(self, lines, payments, due=None, expect="Completed", before_confirm=None):
		frappe.set_user(CASHIER)
		txn = save_cart(PROFILE, [{"site_connection": s, "item_code": c, "qty": 1} for s, c in lines], terminal=T1, customer=self.customer)
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		if before_confirm:
			before_confirm()
		status = checkout_service.confirm(txn.name, preview["preview_hash"], frappe.generate_hash(length=12), payments, due)
		self.assertEqual(status["status"], expect, status)
		return txn.name

	def rows(self, name):
		return frappe.get_all(PAYMENT, filters={"parent": name}, fields=ROW_FIELDS, order_by="idx asc")

	def entry(self, fake, name):
		return next(e for e in fake.tables["Payment Entry"] if e["name"] == name)


class TestAutomaticEntries(EntryTestCase):
	def test_full_payment_with_each_method_goes_to_its_own_account(self):
		self.open(cash=0)
		self.switch_on()
		for payments, mode, account in ((cash(1000), "Cash", "Cash - AST"), ([upi(1000)], "UPI", "UPI Clearing - AST"), ([card(1000)], "Bank", "HDFC - AST")):
			with self.subTest(mode=mode):
				rows = self.rows(self.sold(payments))
				self.assertEqual([(r.intended_site, r.amount, r.posting_status, r.remote_outstanding_after) for r in rows],
					[(ASFSL, 990, "Posted", 0), (SAI, 10, "Posted", 0)])
				self.assertTrue(all(r.posting_verified_on and not r.posting_error for r in rows))
				for fake, row in ((self.asfsl, rows[0]), (self.sai, rows[1])):
					e = self.entry(fake, row.remote_payment_entry)
					self.assertEqual((e["docstatus"], e["mode_of_payment"], e["paid_to"], e["paid_amount"], [r["reference_name"] for r in e["references"]]),
						(1, mode, account, row.amount, [row.remote_invoice]))

	def test_cash_and_upi_shared_between_two_businesses(self):
		"""The approved example: invoices of 6000 and 4000, 7000 collected (4000 cash, 3000 UPI): 4200 and 2800."""
		self.open(cash=0)
		self.switch_on()
		name = self.checkout([(ASFSL, "ITEM-6000"), (SAI, "ITEM-4000")], [*cash(4000), upi(3000)], 3000)
		self.assertEqual(self.shares(name), {ASFSL: 4200, SAI: 2800})
		rows = self.rows(name)
		self.assertEqual([(r.intended_site, r.mode_of_payment, r.amount, r.posting_status, r.remote_outstanding_after) for r in rows], [
			(ASFSL, rows[0].mode_of_payment, 2400, "Posted", 3600), (SAI, rows[1].mode_of_payment, 1600, "Posted", 2400),
			(ASFSL, UPI, 1800, "Posted", 1800), (SAI, UPI, 1200, "Posted", 1200)])
		for fake, account_of_cash, left in ((self.asfsl, "Cash - AST", 1800), (self.sai, "Cash - AST", 1200)):
			invoice = fake.invoices(docstatus=1)[0]
			self.assertEqual(invoice["outstanding_amount"], left)  # the due stays open on the business
			self.assertEqual(sorted((e["mode_of_payment"], e["paid_to"]) for e in fake.entries()), [("Cash", account_of_cash), ("UPI", "UPI Clearing - AST")])
			self.assertEqual({r["reference_name"] for e in fake.entries() for r in e["references"]}, {invoice["name"]})  # never another business's invoice

	def test_partial_payment_posts_only_what_was_collected(self):
		"""The approved example: invoice 2159, 1500 collected, 659 due."""
		self.open(cash=0)
		self.switch_on()
		name = self.checkout([(ASFSL, "ITEM-2159")], cash(1500), 659)
		rows = self.rows(name)
		self.assertEqual([(r.amount, r.posting_status, r.remote_outstanding_after) for r in rows], [(1500, "Posted", 659)])
		self.assertEqual([e["paid_amount"] for e in self.asfsl.entries(None)], [1500])
		self.assertEqual(self.asfsl.invoices(docstatus=1)[0]["outstanding_amount"], 659)
		status = get_transaction(name)["status"]
		self.assertEqual([(b["collected"], b["remaining_due"]) for b in status["batches"]], [(1500, 659)])

	def test_posting_runs_inline_in_the_checkout_job(self):
		self.open(cash=0)
		self.switch_on()
		with patch.object(posting_service, "enqueue") as queued:
			name = self.sold(cash(1000))
		self.assertFalse([c for c in queued.call_args_list if c.args[1] == name])  # not handed to another job
		self.assertEqual(self.states(name), ["Posted"] * 2)

	def test_one_invoice_fails_and_the_other_business_still_posts(self):
		self.open(cash=0)
		self.switch_on()
		name = self.checkout([(ASFSL, "ITEM-6000"), (SAI, "ITEM-4000")], cash(10000), expect="Partially Completed",
			before_confirm=lambda: self.sai.fail("frappe.client.submit", "error417"))
		rows = self.rows(name)
		self.assertEqual([(r.intended_site, r.posting_status, r.posting_attempts, bool(r.remote_invoice)) for r in rows],
			[(ASFSL, "Posted", 1, True), (SAI, "Not Posted", 0, False)])  # never before its invoice
		self.assertEqual(self.sai.entries(None), [])
		self.assertFalse(get_transaction(name)["status"]["posting_pending"])  # nothing to wait for at the counter
		frappe.set_user(MANAGER)
		retry_service.retry_transaction(name)
		self.assertEqual(self.states(name), ["Posted", "Posted"])
		self.assertEqual((len(self.asfsl.invoices(docstatus=1)), len(self.asfsl.entries(None)), len(self.sai.invoices(docstatus=1)), len(self.sai.entries(None))), (1, 1, 1, 1))

	def test_timeout_after_the_entry_was_created_on_one_business(self):
		self.open(cash=0)
		self.switch_on()
		name = self.sold_after(cash(1000), lambda: self.sai.fail("frappe.client.insert", "timeout_after"))
		self.assertEqual(self.states(name), ["Posted", "Outcome Unknown"])
		self.assertEqual((len(self.asfsl.entries()), len(self.sai.entries(None))), (1, 1))  # the SAI entry exists as a draft
		frappe.set_user(CASHIER)
		with self.assertRaises(frappe.PermissionError):
			dues_api.retry_posting("Sanvidhi POS Transaction", name, self.rows(name)[1].name)
		frappe.set_user("Administrator")
		frappe.db.set_value(CONN, SAI, "enable_automatic_retry", 1)
		self.age(name)
		posting_service.auto_post()
		rows = self.rows(name)
		self.assertEqual([r.posting_status for r in rows], ["Posted", "Posted"])
		self.assertEqual((len(self.sai.entries(None)), self.sai.entries()[0]["name"]), (1, rows[1].remote_payment_entry))  # found, not made again
		self.assertEqual(rows[1].remote_outstanding_after, 0)
		self.assertEqual([b.status for b in frappe.get_all("Sanvidhi Invoice Batch", filters={"transaction": name}, fields=["status"])], ["Submitted"] * 2)

	def test_a_posted_payment_is_never_posted_again(self):
		self.open(cash=0)
		self.switch_on()
		name = self.sold(cash(1000))
		row = self.rows(name)[0]
		self.assertIsNone(posting_service.post(row.name))
		self.assertIsNone(posting_service.post(row.name, manual=True))
		frappe.set_user(MANAGER)
		with self.assertRaises(InvalidStateError):
			dues_api.retry_posting("Sanvidhi POS Transaction", name, row.name)
		self.age(name)
		posting_service.auto_post()
		self.assertEqual((len(self.asfsl.entries(None)), len(self.sai.entries(None))), (1, 1))

	def test_status_and_receipt_show_invoice_and_payment_references(self):
		self.open(cash=0)
		self.switch_on(ASFSL)  # SAI does not post
		name = self.checkout([(ASFSL, "ITEM-6000"), (SAI, "ITEM-4000")], [*cash(6000), upi(1000)], 3000)
		rows = self.rows(name)
		status = get_transaction(name)["status"]
		self.assertFalse(status["posting_pending"])
		by_site = {b["site_connection"]: b for b in status["batches"]}
		self.assertEqual([(p["mode_of_payment"], p["posting"], p["payment_entry"]) for p in by_site[ASFSL]["payments"]],
			[(r.mode_of_payment, "Posted", r.remote_payment_entry) for r in rows if r.intended_site == ASFSL])
		self.assertEqual({p["posting"] for p in by_site[SAI]["payments"]}, {"Off"})
		self.assertEqual((by_site[ASFSL]["collected"], by_site[ASFSL]["remaining_due"], by_site[SAI]["collected"], by_site[SAI]["remaining_due"]), (4200, 1800, 2800, 1200))
		self.assertNotIn("posting_error", frappe.as_json(status["batches"]))
		receipt = {b["site_connection"]: b for b in get_receipt(self.txn(name))["businesses"]}
		self.assertEqual([e["payment_entry"] for e in receipt[ASFSL]["payment_entries"]], [r.remote_payment_entry for r in rows if r.intended_site == ASFSL])
		self.assertEqual(receipt[SAI]["payment_entries"], [])
		self.assertEqual((receipt[ASFSL]["invoice"], receipt[ASFSL]["collected"], receipt[ASFSL]["remaining_due"]), (rows[0].remote_invoice, 4200, 1800))

	def test_drawer_counts_cash_only_whatever_is_posted(self):
		s = self.open(cash=0).name
		self.switch_on()
		before = self.fig(s)["expected_cash"]
		self.sold([*cash(600), upi(400)])
		self.assertEqual(self.fig(s)["expected_cash"] - before, 600)

	def sold_after(self, payments, setup):
		"""A 990 + 10 sale; `setup` runs after the preview (the draft invoices exist), before confirming."""
		name, h = self.prepared()
		setup()
		status = checkout_service.confirm(name, h, frappe.generate_hash(length=12), payments, None)
		self.assertEqual(status["status"], "Completed", status)
		return name


class TestVerification(EntryTestCase):
	def test_entry_changed_on_the_site_is_flagged_kept_and_never_duplicated(self):
		self.open(cash=0)
		self.switch_on()

		def changed(row):  # e.g. a server script on the business alters the amount
			if row["paid_amount"] == 990:
				row["paid_amount"] = 980
		self.asfsl.on_payment_submit = changed
		name = self.sold(cash(1000))
		bad = self.rows(name)[0]
		self.assertEqual((bad.posting_status, bad.posting_verified_on), ("Verification Failed", None))
		self.assertTrue(bad.remote_payment_entry)  # kept: the entry exists there
		self.assertIn("amount 980.0 instead of 990.0", bad.posting_error)
		self.assertEqual(self.rows(name)[1].posting_status, "Posted")

		frappe.set_user("Administrator")
		frappe.db.set_value(CONN, ASFSL, "enable_automatic_retry", 1)
		self.age(name)
		posting_service.auto_post()  # nothing automatic touches it
		self.assertEqual((self.states(name)[0], len(self.asfsl.entries(None))), ("Verification Failed", 1))
		frappe.set_user(MANAGER)
		self.assertEqual([(q.parent, q.posting_status, q.remote_payment_entry) for q in recovery_queue()["payments"] if q.parent == name],
			[(name, "Verification Failed", bad.remote_payment_entry)])
		self.assertEqual({b["site_connection"]: b["allocation_status"] for b in get_transaction(name)["status"]["balances"]}[ASFSL], "Recovery Required")
		self.assertEqual(dues_api.retry_posting("Sanvidhi POS Transaction", name, bad.name)["posting_status"], "Verification Failed")  # read again only
		self.assertEqual(len(self.asfsl.entries(None)), 1)
		with self.assertRaises(InvalidStateError):  # created by the POS and still valid there: cancel it there first
			dues_api.release_payment_entry("Sanvidhi POS Transaction", name, bad.name, "wrong amount")

		# The manager cancels the wrong entry on the business; only then is a new one made.
		entry = self.entry(self.asfsl, bad.remote_payment_entry)
		entry["docstatus"] = 2
		self.asfsl.invoices(docstatus=1)[0]["outstanding_amount"] = 990
		self.asfsl.on_payment_submit = None
		self.assertEqual(dues_api.retry_posting("Sanvidhi POS Transaction", name, bad.name)["posting_status"], "Posted")
		good = self.rows(name)[0]
		self.assertNotEqual(good.remote_payment_entry, bad.remote_payment_entry)
		self.assertEqual((len(self.asfsl.entries()), len(self.asfsl.entries(None)), good.remote_outstanding_after), (1, 2, 0))

	def test_outstanding_that_does_not_drop_by_the_payment_is_flagged(self):
		self.open(cash=0)
		self.switch_on()

		def other_money(row):  # someone else's entry lands on the same invoice at the same time
			invoice = self.asfsl.invoices(docstatus=1)[0]
			invoice["outstanding_amount"] = round(invoice["outstanding_amount"] - 5, 2)
		self.asfsl.on_payment_submit = other_money
		name = self.sold(cash(500), 500)
		row = self.rows(name)[0]
		self.assertEqual((row.posting_status, row.remote_outstanding_after), ("Verification Failed", 490))
		self.assertIn("has 490.0 outstanding instead of 495.0", row.posting_error)

	def test_site_unreadable_right_after_submitting(self):
		self.open(cash=0)
		self.switch_on()
		self.asfsl.on_payment_submit = lambda row: setattr(self.asfsl, "down", True)
		name = self.sold(cash(1000))
		self.assertEqual(self.states(name)[0], "Outcome Unknown")  # submitted, but not read back: never assumed
		self.asfsl.on_payment_submit = None
		self.asfsl.down = False
		frappe.set_user("Administrator")
		frappe.db.set_value(CONN, ASFSL, "enable_automatic_retry", 1)
		self.age(name)
		posting_service.auto_post()
		row = self.rows(name)[0]
		self.assertEqual((row.posting_status, len(self.asfsl.entries(None)), row.remote_outstanding_after), ("Posted", 1, 0))


class TestAccountRule(EntryTestCase):
	def test_account_must_be_the_default_of_the_mode_of_payment(self):
		with self.assertRaisesRegex(frappe.ValidationError, "no default account"):  # UPI has a default for another company only
			self.switch_on(ASFSL, set_defaults=False)
		self.asfsl.set_mode_account("UPI", "HDFC - AST")
		self.asfsl.set_mode_account("Bank", "HDFC - AST")
		with self.assertRaisesRegex(frappe.ValidationError, "not the default account of Mode of Payment UPI"):
			self.switch_on(ASFSL, set_defaults=False)  # UPI Clearing is chosen, HDFC is the default: not replaced
		self.assertFalse(frappe.db.get_value(CONN, ASFSL, "post_payments"))

	def test_default_changed_on_the_site_stops_that_method(self):
		self.open(cash=0)
		self.switch_on()
		self.asfsl.set_mode_account("UPI", "HDFC - AST")  # changed in ERPNext after the setup
		name = self.sold([upi(1000)])
		rows = self.rows(name)
		self.assertEqual([r.posting_status for r in rows], ["Failed", "Posted"])
		self.assertIn("not the default account", rows[0].posting_error)
		self.assertEqual(self.asfsl.entries(None), [])  # no other account is used instead

	def test_disabled_mode_of_payment_stops_that_method(self):
		self.open(cash=0)
		self.switch_on()
		next(m for m in self.asfsl.tables["Mode of Payment"] if m["name"] == "Cash")["enabled"] = 0
		name = self.sold(cash(1000))
		rows = self.rows(name)
		self.assertEqual([r.posting_status for r in rows], ["Failed", "Posted"])
		self.assertIn("disabled", rows[0].posting_error)
		self.assertEqual(self.asfsl.entries(None), [])
