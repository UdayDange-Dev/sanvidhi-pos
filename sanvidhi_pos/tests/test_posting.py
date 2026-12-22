# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Payment Entries on the business sites: off by default, one per payment, safe to repeat."""

from unittest.mock import patch

import frappe
import frappe.client
from frappe.utils import add_to_date, flt, now_datetime, today

from sanvidhi_pos.api import dues as dues_api
from sanvidhi_pos.api.transactions import get_transaction, recovery_queue
from sanvidhi_pos.integrations import remote_payment_service
from sanvidhi_pos.integrations.connection_service import test_connection as run_connection_test
from sanvidhi_pos.services import checkout_service, due_service, payment_service, posting_service, return_service
from sanvidhi_pos.tests.test_dues import DUE, DueTestCase, cash
from sanvidhi_pos.tests.utils import ASFSL, CARD, CASH, CASHIER, MANAGER, SAI, UPI, confirm
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError

CONN = "Sanvidhi Site Connection"
PAYMENT = "Sanvidhi POS Payment"
TXN = "Sanvidhi POS Transaction"
ACCOUNTS = ((CASH, "Cash", "Cash - AST"), ("Cash", "Cash", "Cash - AST"), (UPI, "UPI", "UPI Clearing - AST"), (CARD, "Bank", "HDFC - AST"))


class PostingTestCase(DueTestCase):
	def switch_on(self, *sites, accounts=ACCOUNTS, set_defaults=True):
		"""Posting on, with each method's account. set_defaults: the business has set those accounts as the default
		accounts of its Modes of Payment, as a correctly configured ERPNext does (the POS requires it)."""
		user = frappe.session.user
		frappe.set_user("Administrator")
		for site in sites or (ASFSL, SAI):
			if set_defaults:
				fake = {ASFSL: self.asfsl, SAI: self.sai}[site]
				for _method, mode, account in accounts:
					fake.set_mode_account(mode, account)
			doc = frappe.get_doc(CONN, site)
			doc.set("payment_accounts", [dict(zip(("mode_of_payment", "remote_mode_of_payment", "remote_account"), a, strict=True)) for a in accounts])
			doc.post_payments = 1
			doc.save()
		frappe.set_user(user)

	def states(self, name, doctype=TXN):
		return [p.posting_status for p in frappe.get_doc(doctype, name).payments]

	def age(self, name, minutes=60):
		"""Pretend the payment and its last attempt were a while ago."""
		then = add_to_date(now_datetime(), minutes=-minutes)
		for p in frappe.get_all(PAYMENT, filters={"parent": name}, pluck="name"):
			frappe.db.set_value(PAYMENT, p, {"last_posting_attempt": then, "recorded_on": then}, update_modified=False)

	def sold_not_posted(self, *args):
		"""A sale whose posting has not run yet (neither inline in the checkout job nor queued)."""
		with patch.object(posting_service, "enqueue"), patch.object(posting_service, "post_all"):
			return self.sold(*args)


class TestSwitch(PostingTestCase):
	def test_off_by_default_and_old_payments_stay_unposted(self):
		self.open(cash=0)
		self.assertFalse(frappe.get_all(CONN, filters={"name": ["in", [ASFSL, SAI]], "post_payments": 1}))
		name = self.sold(cash(500), 500)
		self.switch_on()
		self.age(name)
		posting_service.auto_post()
		self.assertEqual((self.states(name), self.asfsl.entries(None)), (["Not Posted"] * 2, []))
		frappe.set_user(MANAGER)
		with self.assertRaises(InvalidStateError):
			dues_api.retry_posting(TXN, name, self.txn(name).payments[0].name)

	def test_switch_needs_connection_and_every_account(self):
		doc = frappe.get_doc(CONN, ASFSL)
		doc.post_payments = 1
		with self.assertRaises(frappe.ValidationError):  # no accounts
			doc.save()
		with self.assertRaises(frappe.ValidationError):  # card is missing
			self.switch_on(ASFSL, accounts=ACCOUNTS[:3])
		frappe.db.set_value(CONN, ASFSL, "connection_status", "Failed")
		with self.assertRaises(frappe.ValidationError):
			self.switch_on(ASFSL)
		frappe.db.set_value(CONN, ASFSL, "connection_status", "Connected")
		self.switch_on(ASFSL)
		self.assertTrue(frappe.db.exists("Sanvidhi Operation Log", {"operation": "Payment Posting Switched", "site_connection": ASFSL}))

	def test_switch_is_for_administrators(self):
		self.switch_on(ASFSL)
		doc = frappe.get_doc(CONN, ASFSL)
		frappe.set_user(MANAGER)
		doc.post_payments = 0
		with self.assertRaises(frappe.PermissionError):
			doc.save(ignore_permissions=True)

	def test_method_without_a_valid_account_is_refused_before_confirming(self):
		self.open()
		self.switch_on()
		row = next(r for r in frappe.get_doc(CONN, SAI).payment_accounts if r.mode_of_payment == UPI)
		frappe.db.set_value(row.doctype, row.name, "check_status", "Invalid")
		name, h = self.prepared()
		with self.assertRaises(SanvidhiPOSError):
			checkout_service.confirm(name, h, "r", [{"mode_of_payment": UPI, "amount": 1000}])
		self.assertEqual(checkout_service.confirm(name, h, "r", cash(1000))["status"], "Completed")

	def test_connection_test_checks_the_rights(self):
		self.switch_on(ASFSL)
		self.asfsl.tables["Payment Entry"].append({"name": "PE-X", "company": self.asfsl.company, "docstatus": 1})
		self.asfsl.invoice_permissions["create"] = 0
		check = next(c for c in run_connection_test(ASFSL)["checks"] if c["key"] == "payment_permissions")
		self.assertFalse(check["ok"])


class TestPosting(PostingTestCase):
	def test_sale_with_due(self):
		self.open(cash=0)
		self.switch_on()
		name = self.sold([*cash(300), {"mode_of_payment": UPI, "amount": 200, "reference_no": "U-1"}], 500)
		self.assertEqual(self.states(name), ["Posted"] * 4)
		for site, amounts, left in ((self.asfsl, [297, 198], 495), (self.sai, [3, 2], 5)):
			invoice, entries = site.invoices(docstatus=1)[0], site.entries()
			self.assertEqual([e["paid_amount"] for e in entries], amounts)  # no entry for the amount due
			self.assertEqual(invoice["outstanding_amount"], left)
			self.assertEqual({r["reference_name"] for e in entries for r in e["references"]}, {invoice["name"]})
			self.assertEqual([(e["payment_type"], e["paid_from"], e["paid_to"], e["mode_of_payment"], e["company"]) for e in entries], [
				("Receive", "Debtors - AST", "Cash - AST", "Cash", site.company), ("Receive", "Debtors - AST", "UPI Clearing - AST", "UPI", site.company)])
			self.assertEqual([e["reference_no"] for e in entries], [name, "U-1"])
		self.assertEqual([r["remote_payment_entry"] for r in get_transaction(name)["payments"]], ["ACC-PAY-00001", "ACC-PAY-00001", "ACC-PAY-00002", "ACC-PAY-00002"])
		self.assertEqual(self.balances()["total_due"], 500)

	def test_everything_due_posts_nothing(self):
		self.open()
		self.switch_on()
		self.sold([], 1000)
		self.assertEqual(self.asfsl.entries(None) + self.sai.entries(None), [])

	def test_due_collection_then_the_next(self):
		self.old_dues()
		self.open(cash=0)
		self.switch_on()
		for paid, left in ((500, (300, 200)), (200, (180, 120))):
			doc = self.collect(cash(paid))
			self.assertEqual(self.states(doc.name, DUE), ["Posted"] * 2)
			self.assertEqual((self.asfsl._find_invoice("OLD-A")["outstanding_amount"], self.sai._find_invoice("OLD-S")["outstanding_amount"]), left)
			self.assertEqual(self.balances()["total_due"], sum(left))

	def _lost_answer(self, step, mode):
		self.old_dues()
		self.open(cash=0)
		self.switch_on()
		self.asfsl.fail(step, mode)
		doc = self.collect([{"mode_of_payment": UPI, "amount": 500, "reference_no": "U"}])
		self.assertEqual(self.states(doc.name, DUE), ["Outcome Unknown", "Posted"])
		self.assertLessEqual(self.balances()["total_due"], 500)  # never asked for again, whatever the site says
		entries = len(self.asfsl.entries(None))
		frappe.set_user(MANAGER)
		with self.assertRaises(InvalidStateError):  # the site may still be working on it
			dues_api.retry_posting(DUE, doc.name, doc.payments[0].name)
		self.assertEqual(len(self.asfsl.entries(None)), entries)
		self.age(doc.name)
		self.assertEqual(dues_api.retry_posting(DUE, doc.name, doc.payments[0].name)["posting_status"], "Posted")
		self.assertEqual((len(self.asfsl.entries(None)), len(self.asfsl.entries()), self.asfsl._find_invoice("OLD-A")["outstanding_amount"]), (1, 1, 300))
		self.assertEqual(self.balances()["total_due"], 500)

	def test_created_but_the_answer_was_lost(self):
		self._lost_answer("frappe.client.insert", "timeout_after")

	def test_submitted_but_the_answer_was_lost(self):
		self._lost_answer("frappe.client.submit", "timeout_after")

	def test_timeout_before_anything_was_created(self):
		self._lost_answer("frappe.client.insert", "timeout")

	def test_server_error_on_submit(self):
		self._lost_answer("frappe.client.submit", "error500")

	def test_site_down_then_scheduler(self):
		self.open(cash=0)
		self.switch_on()
		name = self.sold_not_posted(cash(500), 500)
		self.sai.down = True
		posting_service.post_all(TXN, name)
		self.assertEqual(self.states(name), ["Posted", "Not Posted"])
		self.assertIn("connect", self.txn(name).payments[1].posting_error)
		self.sai.down = False
		self.age(name)
		posting_service.auto_post()  # automatic retry is off for this site
		self.assertEqual(self.states(name), ["Posted", "Not Posted"])
		frappe.db.set_value(CONN, SAI, "enable_automatic_retry", 1)
		posting_service.auto_post()
		posting_service.auto_post()
		self.assertEqual((self.states(name), len(self.sai.entries(None)), len(self.asfsl.entries(None))), (["Posted"] * 2, 1, 1))

	def test_job_that_never_ran_or_died(self):
		self.open(cash=0)
		self.switch_on()
		name = self.sold_not_posted(cash(500), 500)
		first = self.txn(name).payments[0].name
		posting_service.auto_post()
		self.assertEqual(self.states(name), ["Not Posted"] * 2)  # its own job may still come
		self.age(name)
		frappe.db.set_value(PAYMENT, first, "posting_status", "Posting")
		self.assertIsNone(posting_service.post(first))  # claimed by another worker
		posting_service.auto_post()
		self.assertEqual((self.states(name), len(self.asfsl.entries(None)), len(self.sai.entries(None))), (["Posted"] * 2, 1, 1))
		self.assertTrue(frappe.db.exists("Sanvidhi Operation Log", {"transaction_ref": name, "message": ["like", "Outcome Unknown: The posting was interrupted%"]}))

	def test_refused_by_the_site_then_retried(self):
		self.open(cash=0)
		self.switch_on()
		name = self.sold_not_posted(cash(500), 500)
		invoice = self.asfsl.invoices(docstatus=1)[0]
		invoice["outstanding_amount"] = 100  # paid in ERPNext by someone else
		posting_service.post_all(TXN, name)
		self.assertEqual((self.states(name), self.asfsl.entries(None)), (["Failed", "Posted"], []))
		frappe.set_user(MANAGER)
		self.assertEqual([(q.intended_site, q.posting_status) for q in recovery_queue()["payments"] if q.parent == name], [(ASFSL, "Failed")])
		invoice["outstanding_amount"] = 990
		self.assertEqual(dues_api.retry_posting(TXN, name, self.txn(name).payments[0].name)["posting_status"], "Posted")

	def test_wrong_customer_company_currency_or_account(self):
		self.open(cash=0)
		self.switch_on()
		for field, value in (("customer", "Walk-in ASFSL"), ("company", "Other Company"), ("party_account_currency", "USD"), ("docstatus", 2)):
			with self.subTest(field=field):
				name = self.sold_not_posted(cash(1000))
				self.asfsl.tables["Sales Invoice"][-1][field] = value
				posting_service.post_all(TXN, name)
				self.assertEqual(self.states(name), ["Failed", "Posted"])
		name = self.sold_not_posted(cash(1000))
		next(a for a in self.asfsl.tables["Account"] if a["name"] == "Cash - AST")["disabled"] = 1
		posting_service.post_all(TXN, name)
		self.assertEqual((self.states(name), self.asfsl.entries(None)), (["Failed", "Posted"], []))

	def test_posted_payment_cannot_be_reversed(self):
		self.old_dues()
		self.open(cash=0)
		self.switch_on()
		doc = self.collect(cash(500))
		frappe.set_user(MANAGER)
		with self.assertRaises(InvalidStateError):
			due_service.reverse(doc.name, "x")
		self.assertFalse(dues_api.get_collection(doc.name)["can_reverse"])

	def test_link_a_manual_entry(self):
		self.old_dues()
		self.open(cash=0)
		doc = self.collect(cash(500))  # posting is off
		row = doc.payments[0]
		base = {"docstatus": 1, "company": self.asfsl.company, "payment_type": "Receive", "party": "CUST-ASF-01"}
		full, low = ([{"reference_name": "OLD-A", "allocated_amount": a}] for a in (300, 299))
		self.asfsl.tables["Payment Entry"] += [{**base, "name": "PE-OK", "references": full}, {**base, "name": "PE-LOW", "references": low},
			{**base, "name": "PE-PARTY", "party": "Walk-in ASFSL", "references": full}, {**base, "name": "PE-DRAFT", "docstatus": 0, "references": full}]
		self.asfsl._find_invoice("OLD-A")["outstanding_amount"] = 300
		with self.assertRaises(frappe.PermissionError):
			dues_api.link_payment_entry(DUE, doc.name, row.name, "PE-OK", "Same receipt number")
		frappe.set_user(MANAGER)
		for bad in ("PE-LOW", "PE-PARTY", "PE-DRAFT", "PE-NONE", ""):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				dues_api.link_payment_entry(DUE, doc.name, row.name, bad, "Same receipt number")
		dues_api.link_payment_entry(DUE, doc.name, row.name, "PE-OK", "Same receipt number")
		self.assertEqual(frappe.db.get_value(PAYMENT, row.name, ["posting_status", "remote_payment_entry"]), ("Posted", "PE-OK"))
		frappe.set_user(CASHIER)
		self.assertEqual(self.due_by_site(), {ASFSL: 300, SAI: 200})
		second = self.collect([{"mode_of_payment": UPI, "amount": 500}])
		frappe.set_user(MANAGER)
		with self.assertRaises(SanvidhiPOSError):  # the same entry cannot cover another payment
			dues_api.link_payment_entry(DUE, second.name, second.payments[0].name, "PE-OK", "Same receipt number")

	def test_refund_entry_and_return_waits_for_posting(self):
		self.open(cash=0)
		self.switch_on()
		name = self.sold_not_posted(cash(1000))
		frappe.set_user(MANAGER)
		ret = return_service.create_return(name, [{"original_item": self.txn(name).items[0].name, "qty": 1}])
		self.assertFalse(checkout_service.prepare(ret.name)["ready"])  # its payment is still on the way
		posting_service.post_all(TXN, name)
		confirm(ret.name, checkout_service.prepare(ret.name)["preview_hash"])
		payment_service.record_payments(self.txn(ret.name), cash(990))
		entry, note = self.asfsl.entries()[-1], self.asfsl.invoices(docstatus=1, is_return=1)[0]
		self.assertEqual((entry["payment_type"], entry["paid_from"], entry["paid_to"], entry["paid_amount"]), ("Pay", "Cash - AST", "Debtors - AST", 990))
		ref = entry["references"][0]
		self.assertEqual((ref["reference_name"], ref["allocated_amount"], flt(note["outstanding_amount"])), (note["name"], -990, 0))
		self.assertEqual(self.states(ret.name), ["Posted"])
		with self.assertRaises(InvalidStateError):
			payment_service.record_payments(self.txn(ret.name), cash(990))
		self.assertEqual(len(self.asfsl.entries(None)), 2)


class TestPayloadOnRealERPNext(PostingTestCase):
	"""The payload against ERPNext itself, on this site and rolled back: a fake site cannot prove it is accepted."""

	def test_receipt_and_refund(self):
		company = frappe.db.get_value("Company", {"default_currency": "INR"}, ["name", "default_receivable_account", "default_cash_account"], as_dict=True)
		if not company or not company.default_receivable_account or not company.default_cash_account:
			self.skipTest("no configured ERPNext company on this site")
		item = frappe.get_doc({"doctype": "Item", "item_code": "SPOS-SVC", "item_group": frappe.db.get_value("Item Group", {"is_group": 0}),
			"stock_uom": "Nos", "is_stock_item": 0}).insert().name
		invoice = frappe.get_doc({"doctype": "Sales Invoice", "company": company.name, "customer": self.customer, "posting_date": today(), "due_date": today(),
			"debit_to": company.default_receivable_account, "items": [{"item_code": item, "qty": 2, "rate": 495,
				"income_account": frappe.db.get_value("Account", {"company": company.name, "root_type": "Income", "is_group": 0}),
				"cost_center": frappe.db.get_value("Cost Center", {"company": company.name, "is_group": 0})}]})
		invoice.insert()
		invoice.submit()

		def post(doc, amount, refund):
			payload = remote_payment_service.build_payload(frappe._dict(company=company.name), doc.as_dict(), amount=amount, refund=refund,
				account=company.default_cash_account, mode="Cash", date=today(), reference="SPOS-X", key=frappe.generate_hash(length=36), source="SPOS-X")
			entry = frappe.get_doc(frappe.parse_json(frappe.as_json(payload))).insert()
			self.assertIn("[SPOS:", entry.remarks)
			entry.submit()
			doc.reload()
			return entry

		total = flt(invoice.rounded_total or invoice.grand_total)
		entry = post(invoice, 600, False)
		self.assertEqual((flt(invoice.outstanding_amount), flt(entry.unallocated_amount), entry.docstatus), (total - 600, 0, 1))
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		from sanvidhi_pos.services import reconciliation_service as rec

		class Local:
			"""The list call of the review, answered by this ERPNext instead of a remote one."""

			def get_all_pages(self, doctype, *, fields, filters, order_by, operation=None, max_rows=0):
				return frappe.parse_json(frappe.as_json(frappe.client.get_list(doctype, fields=fields, filters=filters, order_by=order_by, limit_page_length=200)))

		other = frappe.copy_doc(invoice)
		other.insert()
		other.reload()
		other.submit()
		extra = post(other, 100, False)
		found = rec._entries(Local(), frappe._dict(company=company.name, site_name="Local"), [invoice.name, other.name])
		self.assertEqual({d: {n: e["amount"] for n, e in v.items()} for d, v in found.items()}, {invoice.name: {entry.name: 600}, other.name: {extra.name: 100}})
		extra.cancel()
		self.assertNotIn(other.name, rec._entries(Local(), frappe._dict(company=company.name, site_name="Local"), [invoice.name, other.name]))

		note = make_sales_return(invoice.name)
		note.insert()
		note.submit()
		before = flt(note.outstanding_amount)
		self.assertLess(before, 0)
		refund = post(note, 600, True)
		self.assertEqual((refund.payment_type, flt(note.outstanding_amount)), ("Pay", before + 600))
