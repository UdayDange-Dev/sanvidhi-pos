# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Concurrent checkout actions on one transaction (audit finding M2).

Checkout commits after every remote call, which releases the transaction's row lock. These tests
make a second request arrive while the first is still talking to a business site (the fake site
runs it the moment it receives the first request's call) and check that the second is refused and
that no business site ends up with a duplicate invoice or a stray draft.
"""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from sanvidhi_pos.services import checkout_service, retry_service
from sanvidhi_pos.services.cart_service import discard_cart
from sanvidhi_pos.tests.utils import ASFSL, SAI, SanvidhiTestCase
from sanvidhi_pos.utils import locks
from sanvidhi_pos.utils.locks import TransactionBusyError, is_guarded, transaction_guard

TXN = "Sanvidhi POS Transaction"


class TestCheckoutConcurrency(SanvidhiTestCase):
	def setUp(self):
		super().setUp()
		# The "second request" runs in this same thread and would otherwise wait the full WAIT_SECONDS.
		wait = locks.WAIT_SECONDS
		locks.WAIT_SECONDS = 0.2
		self.addCleanup(setattr, locks, "WAIT_SECONDS", wait)

	def during(self, site, method: str, *actions):
		"""Run each action once, as another request, when `site` first receives `method`; collect outcomes."""
		original = site.handle
		outcomes = []

		def handle(http_method, url, params, data, headers):
			if f"/api/method/{method}" in url and not outcomes:
				for action in actions:
					try:
						outcomes.append(action())
					except Exception as e:
						outcomes.append(e)
			return original(http_method, url, params, data, headers)

		site.handle = handle
		self.addCleanup(setattr, site, "handle", original)
		return outcomes

	def assertAllBusy(self, outcomes, count):
		self.assertEqual(len(outcomes), count, outcomes)
		for outcome in outcomes:
			self.assertIsInstance(outcome, TransactionBusyError)

	def drafts(self):
		return len(self.asfsl.invoices(docstatus=0)), len(self.sai.invoices(docstatus=0))

	def submitted(self):
		return len(self.asfsl.invoices(docstatus=1)), len(self.sai.invoices(docstatus=1))

	def test_second_prepare_while_first_in_flight_is_refused(self):
		txn = self.mixed_cart()
		outcomes = self.during(self.sai, "frappe.client.insert", lambda: checkout_service.prepare(txn.name))
		preview = checkout_service.prepare(txn.name)
		self.assertAllBusy(outcomes, 1)
		self.assertTrue(preview["ready"])
		self.assertEqual(self.drafts(), (1, 1))  # one draft per business site, no orphan

		status = checkout_service.confirm(txn.name, preview["preview_hash"], request_id="click-1")
		self.assertEqual(status["status"], "Completed")
		self.assertEqual(self.submitted(), (1, 1))
		self.assertEqual(self.drafts(), (0, 0))

	def test_cart_and_checkout_actions_refused_while_prepare_in_flight(self):
		txn = self.mixed_cart()
		outcomes = self.during(
			self.asfsl, "frappe.client.insert",
			lambda: self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 9}], transaction=txn.name),
			lambda: checkout_service.confirm(txn.name, "any-hash", request_id="early-click"),
			lambda: checkout_service.back_to_cart(txn.name),
			lambda: checkout_service.cancel(txn.name),
			lambda: discard_cart(txn.name),
		)
		preview = checkout_service.prepare(txn.name)
		self.assertAllBusy(outcomes, 5)
		self.assertTrue(preview["ready"])
		doc = self.txn(txn.name)
		self.assertEqual(doc.status, "Pending")
		self.assertEqual(sorted((r.site_connection, r.item_code, r.qty) for r in doc.items),
			sorted([(ASFSL, "SEED-001", 2), (ASFSL, "FERT-001", 1), (ASFSL, "SVC-001", 1), (SAI, "SEED-001", 3), (SAI, "TOOL-001", 1)]))
		self.assertEqual(self.drafts(), (1, 1))

	def test_second_confirm_while_submitting_is_refused(self):
		txn = self.mixed_cart()
		preview = checkout_service.prepare(txn.name)
		outcomes = self.during(self.asfsl, "frappe.client.submit",
			lambda: checkout_service.confirm(txn.name, preview["preview_hash"], request_id="second-tab"))
		status = checkout_service.confirm(txn.name, preview["preview_hash"], request_id="first-tab")
		self.assertAllBusy(outcomes, 1)
		self.assertEqual(status["status"], "Completed")
		self.assertEqual(self.submitted(), (1, 1))
		self.assertEqual(self.txn(txn.name).confirm_request_id, "first-tab")

	def test_concurrent_retries_submit_once(self):
		txn = self.mixed_cart()
		self.sai.fail("frappe.client.submit", "error500")
		self.assertEqual(self.checkout(txn.name)["status"], "Partially Completed")
		outcomes = self.during(self.sai, "frappe.client.submit", lambda: retry_service.retry_transaction(txn.name))
		status = retry_service.retry_transaction(txn.name)
		self.assertAllBusy(outcomes, 1)
		self.assertEqual(status["status"], "Completed")
		self.assertEqual(self.submitted(), (1, 1))
		self.assertEqual(len(self.sai.invoices()), 1)  # the same draft, never a second invoice

	def test_guard_is_released_after_success_and_failure(self):
		txn = self.mixed_cart()
		checkout_service.prepare(txn.name)
		self.assertFalse(is_guarded(txn.name))
		with self.assertRaises(checkout_service.InvalidStateError):
			retry_service.retry_transaction(txn.name)  # Pending: nothing to retry
		self.assertFalse(is_guarded(txn.name))
		with transaction_guard(txn.name):
			self.assertTrue(is_guarded(txn.name))
		self.assertFalse(is_guarded(txn.name))

	def expire_previews(self, name):
		"""Run the expiry job for this test's checkout only: the development site may hold real ones under review."""
		get_all = frappe.get_all

		def only_mine(doctype, *args, **kwargs):
			rows = get_all(doctype, *args, **kwargs)
			return [r for r in rows if r == name] if doctype == TXN and kwargs.get("pluck") == "name" else rows

		with patch.object(frappe, "get_all", only_mine):
			retry_service.expire_stale_previews()

	def test_preview_expiry_skips_a_transaction_in_use(self):
		txn = self.mixed_cart()
		checkout_service.prepare(txn.name)
		frappe.db.set_value(TXN, txn.name, "prepared_on", add_to_date(now_datetime(), hours=-2), update_modified=False)

		with transaction_guard(txn.name):  # e.g. the cashier is confirming right now
			self.expire_previews(txn.name)
		self.assertEqual(frappe.db.get_value(TXN, txn.name, "status"), "Pending")
		self.assertEqual(self.drafts(), (1, 1))

		self.expire_previews(txn.name)  # free again: the stale preview is expired normally
		self.assertEqual(frappe.db.get_value(TXN, txn.name, "status"), "Draft")
		self.assertEqual(self.drafts(), (0, 0))

	def test_preview_expiry_rechecks_state_under_lock(self):
		"""Listed as stale, then confirmed before the expiry reached it: its drafts must stay."""
		txn = self.mixed_cart()
		preview = checkout_service.prepare(txn.name)
		frappe.db.set_value(TXN, txn.name, "prepared_on", add_to_date(now_datetime(), hours=-2), update_modified=False)
		original = frappe.get_all

		def get_all_then_confirm(doctype, *args, **kwargs):
			rows = original(doctype, *args, **kwargs)
			if doctype == TXN and kwargs.get("filters", {}).get("status") == "Pending":
				frappe.db.set_value(TXN, txn.name, "prepared_on", now_datetime(), update_modified=False)
				frappe.get_all = original
			return rows

		frappe.get_all = get_all_then_confirm
		self.addCleanup(setattr, frappe, "get_all", original)
		self.expire_previews(txn.name)
		self.assertEqual(frappe.db.get_value(TXN, txn.name, "status"), "Pending")
		self.assertEqual(self.drafts(), (1, 1))
		self.assertEqual(checkout_service.confirm(txn.name, preview["preview_hash"], request_id="late")["status"], "Completed")
