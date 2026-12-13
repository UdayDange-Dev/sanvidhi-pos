# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Database helpers."""

import frappe


def commit() -> None:
	"""Commit the current transaction, except inside the test runner.

	Checkout steps commit after every remote call so that a crash between two business sites never
	loses the record of an invoice that was already created. Tests run inside one rolled-back
	transaction, so committing there would leak test data into the site.
	"""
	if not frappe.in_test:
		frappe.db.commit()
