# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Database helpers."""

import frappe


def commit(check_lock: bool = True) -> None:
	"""Commit the current transaction, except inside the test runner.

	Checkout steps commit after every remote call so that a crash between two business sites never
	loses the record of an invoice that was already created. Tests run inside one rolled-back
	transaction, so committing there would leak test data into the site.

	Inside a guarded checkout action the transaction lock is confirmed (and renewed) first: a worker
	that has lost it stops with `TransactionLockLost` instead of saving state that another worker
	may now own.
	"""
	if check_lock:
		from sanvidhi_pos.utils.locks import heartbeat

		heartbeat()
	if not frappe.in_test:
		frappe.db.commit()


def rollback() -> None:
	"""Discard uncommitted writes, except inside the test runner (see `commit`)."""
	if not frappe.in_test:
		frappe.db.rollback()
