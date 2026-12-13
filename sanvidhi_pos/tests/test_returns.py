# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Returns go to the original site and invoice; quantities are validated; no double returns."""

import frappe

from sanvidhi_pos.services import checkout_service, return_service
from sanvidhi_pos.tests.utils import ASFSL, PROFILE, SAI, SanvidhiTestCase
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError


class TestReturns(SanvidhiTestCase):
	def _sale(self):
		txn = self.mixed_cart()
		self.checkout(txn.name)
		return self.txn(txn.name)

	def _line(self, sale, site, code):
		return next(r for r in sale.items if r.site_connection == site and r.item_code == code)

	def test_return_routes_to_original_site_and_invoice(self):
		sale = self._sale()
		sai_invoice = self.sai.invoices(docstatus=1)[0]["name"]
		line = self._line(sale, SAI, "SEED-001")
		ret = return_service.create_return(sale.name, [{"original_item": line.name, "qty": 2}])
		self.assertEqual(ret.status, "Return Pending")
		self.assertTrue(ret.name.startswith("SPOS-RET-"))

		preview = checkout_service.prepare(ret.name)
		self.assertTrue(preview["ready"], preview)
		self.assertEqual([s["site_connection"] for s in preview["sites"]], [SAI])
		status = checkout_service.confirm(ret.name, preview["preview_hash"])
		self.assertEqual(status["status"], "Completed")

		credit = self.sai.invoices(docstatus=1, is_return=1)
		self.assertEqual(len(credit), 1)
		self.assertEqual(credit[0]["return_against"], sai_invoice)
		self.assertEqual(credit[0]["items"][0]["qty"], -2)
		self.assertEqual(credit[0]["items"][0]["sales_invoice_item"], line.remote_item_row)
		self.assertEqual(self.asfsl.invoices(is_return=1), [])  # nothing went to the other business
		self.assertEqual(self.sai.stock("SEED-001"), 30 - 3 + 2)

		sale.reload()
		self.assertEqual(sale.return_status, "Partly Returned")
		self.assertEqual(self._line(sale, SAI, "SEED-001").returned_qty, 2)

	def test_quantity_validation_and_duplicate_prevention(self):
		sale = self._sale()
		line = self._line(sale, ASFSL, "SEED-001")  # sold 2
		with self.assertRaises(SanvidhiPOSError):
			return_service.create_return(sale.name, [{"original_item": line.name, "qty": 3}])
		return_service.create_return(sale.name, [{"original_item": line.name, "qty": 2}])
		# Pending return already holds both: nothing left to return.
		with self.assertRaises(SanvidhiPOSError):
			return_service.create_return(sale.name, [{"original_item": line.name, "qty": 1}])
		with self.assertRaises(SanvidhiPOSError):
			return_service.create_return(sale.name, [{"original_item": line.name, "qty": 1}, {"original_item": line.name, "qty": 1}])

	def test_return_needs_completed_original(self):
		txn = self.mixed_cart()
		with self.assertRaises(InvalidStateError):
			return_service.create_return(txn.name, [{"original_item": txn.items[0].name, "qty": 1}])

	def test_line_from_another_transaction_refused(self):
		sale = self._sale()
		other = self._sale()
		with self.assertRaises(SanvidhiPOSError):
			return_service.create_return(sale.name, [{"original_item": other.items[0].name, "qty": 1}])

	def test_unsubmitted_site_lines_not_returnable(self):
		txn = self.mixed_cart()
		self.sai.fail("frappe.client.submit", "error417")
		self.checkout(txn.name)
		lines = {(l["site_connection"], l["item_code"]): l for l in return_service.returnable_lines(txn.name)}
		self.assertEqual(lines[(SAI, "TOOL-001")]["returnable_qty"], 0)
		self.assertEqual(lines[(ASFSL, "FERT-001")]["returnable_qty"], 1)

	def test_returns_disabled_on_profile(self):
		sale = self._sale()
		frappe.db.set_value("Sanvidhi POS Profile", PROFILE, "allow_returns", 0)
		frappe.clear_document_cache("Sanvidhi POS Profile", PROFILE)
		with self.assertRaises(SanvidhiPOSError):
			return_service.create_return(sale.name, [{"original_item": sale.items[0].name, "qty": 1}])

	def test_full_return_marks_returned(self):
		sale = self._sale()
		ret = return_service.create_return(sale.name, [{"original_item": r.name, "qty": r.qty} for r in sale.items])
		self.checkout(ret.name)
		self.assertEqual(frappe.db.get_value("Sanvidhi POS Transaction", sale.name, "return_status"), "Returned")
		self.assertEqual(len(self.asfsl.invoices(docstatus=1, is_return=1)), 1)
		self.assertEqual(len(self.sai.invoices(docstatus=1, is_return=1)), 1)
