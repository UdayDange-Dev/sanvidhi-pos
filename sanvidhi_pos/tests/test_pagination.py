# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Server-side paging (audit finding M6): transactions, recovery queue, returnable sales, closed sessions."""

import frappe

from sanvidhi_pos.api import counters as counters_api
from sanvidhi_pos.api import returns as returns_api
from sanvidhi_pos.api import transactions as transactions_api
from sanvidhi_pos.services import counter_service
from sanvidhi_pos.tests.test_counter import CounterTestCase, counted
from sanvidhi_pos.tests.utils import ASFSL, CASHIER, MANAGER, OTHER_CASHIER, SAI, SanvidhiTestCase
from sanvidhi_pos.utils.paging import page_args, paged


def walk(fetch, page_length):
	"""Every page of `fetch(start, page_length)` until has_more is false: (pages, rows)."""
	pages, rows, start = [], [], 0
	while True:
		page = fetch(start, page_length)
		pages.append(len(page["rows"]))
		rows += page["rows"]
		if not page["has_more"]:
			return pages, rows
		start += len(page["rows"])
		assert len(pages) < 20, "paging never ended"


class TestPagingHelpers(SanvidhiTestCase):
	connect_sites = False

	def test_page_args_are_clamped(self):
		self.assertEqual(page_args(), (0, 50))
		self.assertEqual(page_args(-5, 0), (0, 1))
		self.assertEqual(page_args("abc", "xyz"), (0, 50))
		self.assertEqual(page_args(10, 10_000), (10, 200))
		self.assertEqual(page_args(0, 500, default=30, maximum=100), (0, 100))

	def test_paged_detects_the_extra_row(self):
		self.assertEqual(paged([1, 2, 3], 2), {"rows": [1, 2], "has_more": True})
		self.assertEqual(paged([1, 2], 2), {"rows": [1, 2], "has_more": False})
		self.assertEqual(paged([], 2), {"rows": [], "has_more": False})


class TestTransactionPaging(SanvidhiTestCase):
	def carts(self, n):
		return [self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": i + 1}]).name for i in range(n)]

	def test_pages_cover_every_row_once_newest_first(self):
		own = frappe.db.count("Sanvidhi POS Transaction", {"status": "Draft"})  # carts already on the development site
		names = self.carts(5)
		pages, rows = walk(lambda s, n: transactions_api.search_transactions(status="Draft", start=s, page_length=n), 2)
		total = own + 5
		self.assertEqual(pages, [2] * (total // 2) + [1] * (total % 2))
		self.assertEqual([r.name for r in rows][:5], list(reversed(names)))
		self.assertEqual(len({r.name for r in rows}), total)

	def test_empty_result_and_page_past_the_end(self):
		names = self.carts(2)
		past = frappe.db.count("Sanvidhi POS Transaction", {"status": "Draft"}) + 8
		# The cart exists, but not with this status.
		self.assertEqual(transactions_api.search_transactions(status="Completed", query=names[0]), {"rows": [], "has_more": False})
		self.assertEqual(transactions_api.search_transactions(status="Draft", start=past, page_length=2), {"rows": [], "has_more": False})

	def test_filters_apply_before_paging(self):
		names = self.carts(3)
		page = transactions_api.search_transactions(query=names[1], page_length=1)
		self.assertEqual(([r.name for r in page["rows"]], page["has_more"]), ([names[1]], False))

	def test_cashier_pages_only_their_own(self):
		frappe.set_user(CASHIER)
		mine = self.carts(3)
		frappe.set_user(OTHER_CASHIER)
		self.carts(2)
		frappe.set_user(CASHIER)
		_pages, rows = walk(lambda s, n: transactions_api.search_transactions(start=s, page_length=n), 2)
		self.assertEqual(sorted(r.name for r in rows), sorted(mine))


class TestRecoveryAndReturnPaging(SanvidhiTestCase):
	def partials(self, n):
		names = []
		for _ in range(n):
			txn = self.mixed_cart()
			self.sai.fail("frappe.client.submit", "error417")
			self.assertEqual(self.checkout(txn.name)["status"], "Partially Completed")
			names.append(txn.name)
		return names

	def test_recovery_queue_pages_each_section(self):
		names = self.partials(3)
		frappe.set_user(MANAGER)
		first = transactions_api.recovery_queue(page_length=2)
		self.assertTrue(first["can_retry"])
		self.assertEqual((len(first["transactions"]), first["transactions_more"], first["transactions_total"]), (2, True, 3))
		self.assertEqual((len(first["batches"]), first["batches_more"], first["batches_total"]), (2, True, 3))
		self.assertTrue(all(b["site_connection"] == SAI for b in first["batches"]))

		rest = transactions_api.recovery_queue(section="transactions", start=2, page_length=2)
		self.assertEqual((len(rest["rows"]), rest["has_more"], rest["total"]), (1, False, 3))
		self.assertEqual(sorted(r.name for r in first["transactions"] + rest["rows"]), sorted(names))

		with self.assertRaises(frappe.ValidationError):
			transactions_api.recovery_queue(section="users")

	def test_recovery_queue_is_not_for_cashiers(self):
		frappe.set_user(CASHIER)
		with self.assertRaises(frappe.PermissionError):
			transactions_api.recovery_queue(section="batches")

	def test_returnable_sales_are_paged_and_searchable(self):
		frappe.set_user(MANAGER)
		own = [r.name for r in walk(lambda s, n: returns_api.find_sales(start=s, page_length=n), 50)[1]]  # real sales on the site
		frappe.set_user("Administrator")
		names = []
		for _ in range(3):
			txn = self.mixed_cart()
			self.checkout(txn.name)
			names.append(txn.name)
		self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}])  # a draft is never returnable
		frappe.set_user(MANAGER)
		pages, rows = walk(lambda s, n: returns_api.find_sales(start=s, page_length=n), 2)
		total = len(own) + 3
		self.assertEqual(pages, [2] * (total // 2) + [1] * (total % 2))
		self.assertEqual([r.name for r in rows], list(reversed(names)) + own)
		found = returns_api.find_sales(query=names[0])
		self.assertEqual(([r.name for r in found["rows"]], found["has_more"]), ([names[0]], False))
		self.assertEqual(returns_api.find_sales(query="no-such-sale"), {"rows": [], "has_more": False})

	def test_returnable_sales_are_not_for_cashiers(self):
		frappe.set_user(CASHIER)
		with self.assertRaises(frappe.PermissionError):
			returns_api.find_sales()


class TestClosedSessionPaging(CounterTestCase):
	def sessions(self):
		"""Three closed sessions on T1: reviewed and balanced; balanced but pending; short by 10 and pending."""
		names = []
		for diff, note in ((0, None), (0, None), (-10, "Short by 10")):
			s = self.open(cash=1000)
			counter_service.close_session(s.name, counted(1000 + diff), note)
			names.append(s.name)
		frappe.set_user(MANAGER)
		counter_service.review_session(names[0], "Checked")
		return names

	def test_closed_sessions_are_paged_newest_first(self):
		names = self.sessions()
		pages, rows = walk(lambda s, n: counters_api.closed_sessions(start=s, page_length=n), 2)
		self.assertEqual(pages, [2, 1])
		self.assertEqual([r.name for r in rows], list(reversed(names)))

	def test_issue_filter_runs_over_all_sessions(self):
		names = self.sessions()
		page = counters_api.closed_sessions(only_issues=1)
		self.assertEqual(sorted(r.name for r in page["rows"]), sorted(names[1:]))
		self.assertEqual([r.discrepancy for r in page["rows"] if r.name == names[2]], [True])
		self.assertEqual(len(counters_api.closed_sessions(only_issues="0")["rows"]), 3)

	def test_overview_counts_every_closed_session(self):
		self.sessions()
		data = counter_service.overview()
		self.assertEqual((data["pending_review"], data["discrepancies"]), (2, 1))
		self.assertEqual((len(data["closed"]), data["closed_more"]), (3, False))

	def test_cashiers_page_only_their_own_sessions(self):
		self.sessions()
		frappe.set_user(OTHER_CASHIER)
		self.assertEqual(counters_api.closed_sessions(), {"rows": [], "has_more": False})
		frappe.set_user(CASHIER)
		self.assertEqual(len(counters_api.closed_sessions()["rows"]), 3)
