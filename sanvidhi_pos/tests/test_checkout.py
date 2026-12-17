# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Multi-site checkout: invoices per site, partial failure, retry without duplicates, idempotency."""

import frappe

from sanvidhi_pos.services import checkout_service, invoice_service, payment_service, retry_service
from sanvidhi_pos.services.receipt_service import get_receipt
from sanvidhi_pos.tests.utils import ASFSL, SAI, SanvidhiTestCase, confirm
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError

BATCH = "Sanvidhi Invoice Batch"


class TestCheckout(SanvidhiTestCase):
	def test_single_site_invoice(self):
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 2}])
		status = self.checkout(txn.name)
		self.assertEqual(status["status"], "Completed")
		self.assertEqual(len(self.asfsl.invoices(docstatus=1)), 1)
		self.assertEqual(self.sai.invoices(), [])
		invoice = self.asfsl.invoices(docstatus=1)[0]
		self.assertEqual(invoice["customer"], "Walk-in ASFSL")  # no customer selected -> configured walk-in
		self.assertEqual(self.asfsl.stock("SEED-001"), 48)

	def test_multi_site_invoices_all_successful(self):
		txn = self.mixed_cart()
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"])
		by_site = {s["site_connection"]: s for s in preview["sites"]}
		# Figures come from each site: ASFSL 200+250+500=950 +18% = 1121; SAI 240+1200=1440 +18% = 1699.2
		self.assertEqual(by_site[ASFSL]["grand_total"], 1121)
		self.assertEqual(by_site[SAI]["grand_total"], 1699.2)
		self.assertEqual(by_site[ASFSL]["taxes"][0]["description"], "GST 18%")
		self.assertEqual(len(self.asfsl.invoices(docstatus=0)), 1)  # drafts only, nothing submitted yet

		status = confirm(txn.name, preview["preview_hash"], request_id="click-1")
		self.assertEqual(status["status"], "Completed")
		a, s = self.asfsl.invoices(docstatus=1), self.sai.invoices(docstatus=1)
		self.assertEqual((len(a), len(s)), (1, 1))
		self.assertEqual(len(a[0]["items"]), 3)
		self.assertEqual(len(s[0]["items"]), 2)
		self.assertEqual(a[0]["customer"], "CUST-ASF-01")
		self.assertEqual(s[0]["customer"], "CUST-SAI-01")
		self.assertEqual(a[0]["company"], self.asfsl.company)

		doc = self.txn(txn.name)
		self.assertIn(a[0]["name"], doc.invoice_references)
		self.assertIn(s[0]["name"], doc.invoice_references)
		self.assertEqual(doc.invoice_total, 1121 + 1699)  # rounded totals, same currency
		lines = {(r.site_connection, r.item_code): r for r in doc.items}
		self.assertEqual(lines[(SAI, "SEED-001")].remote_rate, 80)
		self.assertTrue(lines[(SAI, "SEED-001")].remote_item_row)

	def test_consolidated_receipt(self):
		txn = self.mixed_cart()
		self.checkout(txn.name)
		receipt = get_receipt(self.txn(txn.name))
		self.assertEqual(receipt["transaction"], txn.name)
		self.assertEqual(len(receipt["businesses"]), 2)
		refs = {b["site_connection"]: b["invoice"] for b in receipt["businesses"]}
		self.assertEqual(refs[ASFSL], self.asfsl.invoices(docstatus=1)[0]["name"])
		self.assertTrue(receipt["notes"])

	def test_one_site_failure_is_partial(self):
		txn = self.mixed_cart()
		self.sai.fail("frappe.client.submit", "error417")
		status = self.checkout(txn.name)
		self.assertEqual(status["status"], "Partially Completed")
		batches = {b["site_connection"]: b for b in status["batches"]}
		self.assertEqual(batches[ASFSL]["status"], "Submitted")
		self.assertEqual(batches[SAI]["status"], "Failed")
		self.assertIn("Injected", batches[SAI]["last_error"])
		doc = self.txn(txn.name)
		self.assertIn(ASFSL, doc.invoice_references)
		self.assertNotIn(SAI, doc.invoice_references)

	def test_retry_only_failed_site_without_duplicates(self):
		txn = self.mixed_cart()
		self.sai.fail("frappe.client.submit", "error500")
		self.checkout(txn.name)
		asfsl_invoice = self.asfsl.invoices(docstatus=1)[0]["name"]
		asfsl_calls = len(self.asfsl.calls)

		status = retry_service.retry_transaction(txn.name)
		self.assertEqual(status["status"], "Completed")
		self.assertEqual(len(self.asfsl.calls), asfsl_calls)  # ASFSL not touched by the retry
		self.assertEqual([i["name"] for i in self.asfsl.invoices(docstatus=1)], [asfsl_invoice])
		self.assertEqual(len(self.sai.invoices(docstatus=1)), 1)
		self.assertEqual(len(self.sai.invoices()), 1)  # the same draft was submitted, not a new one

	def test_timeout_after_submit_is_reconciled_not_duplicated(self):
		"""The site submitted the invoice but the answer was lost: the retry must find it."""
		txn = self.mixed_cart()
		self.sai.fail("frappe.client.submit", "timeout_after")
		status = self.checkout(txn.name)
		self.assertEqual(status["status"], "Partially Completed")
		self.assertEqual(len(self.sai.invoices(docstatus=1)), 1)  # it did happen remotely

		batch = frappe.get_doc(BATCH, invoice_service.batch_name(txn.name, SAI))
		key = batch.idempotency_key
		status = retry_service.retry_transaction(txn.name)
		self.assertEqual(status["status"], "Completed")
		self.assertEqual(len(self.sai.invoices(docstatus=1)), 1)
		self.assertEqual(frappe.db.get_value(BATCH, batch.name, "idempotency_key"), key)

	def test_timeout_on_draft_insert_reuses_existing_draft(self):
		txn = self.mixed_cart()
		self.asfsl.fail("frappe.client.insert", "timeout_after")
		preview = checkout_service.prepare(txn.name)
		self.assertFalse(preview["ready"])
		self.assertEqual(len(self.asfsl.invoices(docstatus=0)), 1)
		preview = checkout_service.prepare(txn.name)  # prepare again: the orphan draft is removed first
		self.assertTrue(preview["ready"])
		self.assertEqual(len(self.asfsl.invoices(docstatus=0)), 1)

	def test_multiple_site_failures(self):
		txn = self.mixed_cart()
		self.asfsl.fail("frappe.client.submit", "error417")
		self.sai.fail("frappe.client.submit", "error417")
		status = self.checkout(txn.name)
		self.assertEqual(status["status"], "Failed")
		self.assertEqual(self.asfsl.invoices(docstatus=1) + self.sai.invoices(docstatus=1), [])

	def test_site_down_at_prepare_blocks_confirmation(self):
		txn = self.mixed_cart()
		self.sai.down = True
		preview = checkout_service.prepare(txn.name)
		self.assertFalse(preview["ready"])
		with self.assertRaises(InvalidStateError):
			confirm(txn.name, preview["preview_hash"] or "x")
		self.assertEqual(self.asfsl.invoices(docstatus=1), [])

	def test_duplicate_confirm_is_idempotent(self):
		txn = self.mixed_cart()
		preview = checkout_service.prepare(txn.name)
		first = confirm(txn.name, preview["preview_hash"], request_id="same-click")
		second = confirm(txn.name, preview["preview_hash"], request_id="same-click")
		self.assertEqual(first["status"], second["status"])
		self.assertEqual(len(self.asfsl.invoices(docstatus=1)), 1)
		with self.assertRaises(InvalidStateError):
			confirm(txn.name, preview["preview_hash"], request_id="another-click")

	def test_preview_hash_must_match(self):
		txn = self.mixed_cart()
		checkout_service.prepare(txn.name)
		with self.assertRaises(InvalidStateError):
			confirm(txn.name, "tampered")

	def test_price_change_after_confirm_is_not_submitted(self):
		"""If the site's total moved away from what the cashier confirmed, nothing is submitted."""
		txn = self.cart([{"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}])
		preview = checkout_service.prepare(txn.name)
		self.sai.tables["Sales Invoice"].clear()  # draft vanished on the site
		self.sai.set_price("TOOL-001", 1500)
		status = confirm(txn.name, preview["preview_hash"])
		self.assertEqual(status["status"], "Failed")
		self.assertEqual(status["batches"][0]["error_type"], "Total Changed")
		self.assertEqual(self.sai.invoices(docstatus=1), [])

	def test_stock_shortage_detected_before_invoicing(self):
		txn = self.cart([{"site_connection": SAI, "item_code": "TOOL-001", "qty": 4}])
		self.sai.set_stock("TOOL-001", 1)
		preview = checkout_service.prepare(txn.name)
		self.assertFalse(preview["ready"])
		self.assertIn("Not enough stock", preview["sites"][0]["error"])

	def test_unmapped_customer_reported_per_site(self):
		from sanvidhi_pos.services.customer_service import map_customer

		map_customer(self.customer, ASFSL, "CUST-ASF-01")
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1},
			{"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}], customer=self.customer)
		preview = checkout_service.prepare(txn.name)
		self.assertFalse(preview["ready"])
		errors = {s["site_connection"]: s["error"] for s in preview["sites"]}
		self.assertIsNone(errors[ASFSL])
		# Checkout tried to set the customer up on SAI: a customer there has the same name and no mobile number, so a
		# person must confirm who it is. SAI gets no draft; ASFSL is not held up.
		self.assertIn("Please confirm who it is", errors[SAI])
		self.assertEqual({s["site_connection"]: s["error_type"] for s in preview["sites"]}[SAI], "Customer")
		self.assertEqual(self.sai.invoices(), [])
		self.assertEqual(frappe.db.get_value("Sanvidhi Customer Mapping", {"customer": self.customer, "site_connection": SAI}, "status"), "Needs Verification")

	def test_back_to_cart_and_cancel_remove_drafts(self):
		txn = self.mixed_cart()
		checkout_service.prepare(txn.name)
		checkout_service.back_to_cart(txn.name)
		self.assertEqual(self.txn(txn.name).status, "Draft")
		self.assertEqual(self.asfsl.invoices() + self.sai.invoices(), [])
		checkout_service.prepare(txn.name)
		checkout_service.cancel(txn.name)
		self.assertEqual(self.txn(txn.name).status, "Cancelled")
		self.assertEqual(self.asfsl.invoices() + self.sai.invoices(), [])

	def test_completed_transaction_cannot_be_cancelled(self):
		txn = self.mixed_cart()
		self.checkout(txn.name)
		with self.assertRaises(InvalidStateError):
			checkout_service.cancel(txn.name)

	def test_recover_stuck_processing(self):
		txn = self.mixed_cart()
		preview = checkout_service.prepare(txn.name)
		frappe.flags.sanvidhi_pos_sync = False
		frappe.flags.in_test_backup, frappe.flags.in_test = frappe.flags.in_test, False
		try:
			original = checkout_service.enqueue_processing
			checkout_service.enqueue_processing = lambda name: None  # the worker "crashed"
			confirm(txn.name, preview["preview_hash"])
		finally:
			checkout_service.enqueue_processing = original
			frappe.flags.in_test = frappe.flags.in_test_backup
			frappe.flags.sanvidhi_pos_sync = True
		self.assertEqual(self.txn(txn.name).status, "Processing")
		frappe.db.set_value("Sanvidhi POS Transaction", txn.name, "modified", "2000-01-01 00:00:00", update_modified=False)
		retry_service.recover_stuck()
		self.assertEqual(self.txn(txn.name).status, "Completed")
		self.assertEqual(len(self.asfsl.invoices(docstatus=1)), 1)

	def test_audit_records(self):
		txn = self.mixed_cart()
		self.checkout(txn.name)
		ops = set(frappe.get_all("Sanvidhi Operation Log", filters={"transaction_ref": txn.name}, pluck="operation"))
		for op in ("Invoice Draft", "Invoice Submit", "Checkout Confirmed", "Invoice Submitted", "Checkout Finalised"):
			self.assertIn(op, ops)


class TestPayments(SanvidhiTestCase):
	def test_payments_recorded_not_settled(self):
		txn = self.mixed_cart()
		self.checkout(txn.name)
		doc = self.txn(txn.name)
		self.assertEqual((doc.payment_status, {p.status for p in doc.payments}), ("Recorded", {"Recorded"}))
		# Nothing was sent to any site: no Payment Entry, invoices stay outstanding.
		self.assertFalse([c for c in self.asfsl.calls + self.sai.calls if "Payment" in c[0]])
		self.assertTrue(all(i["outstanding_amount"] for i in self.asfsl.invoices(docstatus=1)))

	def test_invalid_payments_refused(self):
		txn = self.mixed_cart()
		self.checkout(txn.name)
		doc = self.txn(txn.name)
		for bad in ([{"mode_of_payment": "Bitcoin", "amount": 1}], [{"mode_of_payment": "Cash", "amount": -5}],
			[{"mode_of_payment": "Cash", "amount": 5, "intended_site": "ELSEWHERE"}]):
			with self.subTest(bad=bad), self.assertRaises(SanvidhiPOSError):
				payment_service.record_payments(doc, bad)
