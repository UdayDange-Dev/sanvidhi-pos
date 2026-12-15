# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Recovery: retries, stuck jobs and abandoned previews.

A retry only ever touches batches that are not Submitted, and always goes through
`invoice_service.submit_batch`, which reconciles with the business site before doing anything. So a
retry after a timeout finds the invoice the first attempt created instead of creating another.
"""

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

from sanvidhi_pos.services import checkout_service, invoice_service
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import InvalidStateError
from sanvidhi_pos.utils.locks import TransactionBusyError, guarded, transaction_guard

TXN = checkout_service.TXN
BATCH = invoice_service.BATCH
STUCK_AFTER_MINUTES = 15


@guarded
def retry_transaction(transaction: str) -> dict:
	txn = checkout_service._lock_txn(transaction)
	if txn.status not in ("Partially Completed", "Failed"):
		raise InvalidStateError(_("Only failed or partially completed transactions can be retried (this one is {0}).").format(txn.status))
	failed = [b for b in invoice_service.batches_of(txn.name) if b.status == "Failed"]
	if not failed:
		raise InvalidStateError(_("Transaction {0} has no failed invoice operation.").format(txn.name))
	frappe.db.set_value(TXN, txn.name, "status", "Processing", update_modified=False)
	log_operation("Retry Requested", "Info", transaction=txn.name, message=", ".join(b.site_connection for b in failed))
	commit()
	_run(retry_batches, transaction=txn.name, batches=[b.name for b in failed])
	return checkout_service.status_payload(frappe.get_doc(TXN, txn.name))


def retry_batches(transaction: str, batches: list[str]) -> None:
	for name in batches:
		invoice_service.submit_batch(name)
	checkout_service.finalize(transaction)


def _run(method, **kwargs) -> None:
	if frappe.in_test or frappe.flags.sanvidhi_pos_sync:
		method(**kwargs)
		return
	frappe.enqueue(
		f"sanvidhi_pos.services.retry_service.{method.__name__}",
		queue="short",
		timeout=900,
		job_id=f"sanvidhi_pos::retry::{kwargs.get('transaction')}",
		deduplicate=True,
		enqueue_after_commit=True,
		**kwargs,
	)


def auto_retry() -> None:
	"""Scheduler: retry failed batches whose site allows automatic retry and whose time has come."""
	due = frappe.get_all(BATCH, filters={"status": "Failed", "next_retry_on": ["<=", now_datetime()]},
		fields=["name", "transaction", "attempts", "max_attempts", "site_connection"], limit=50)
	touched = set()
	for b in due:
		if int(b.attempts or 0) >= int(b.max_attempts or 0):
			continue
		if not frappe.db.get_value("Sanvidhi Site Connection", b.site_connection, "enable_automatic_retry"):
			continue
		invoice_service.submit_batch(b.name)
		touched.add(b.transaction)
	for txn in touched:
		checkout_service.finalize(txn)


def recover_stuck() -> None:
	"""Scheduler: a transaction left in Processing (worker crashed) is processed again, safely."""
	cutoff = add_to_date(now_datetime(), minutes=-STUCK_AFTER_MINUTES)
	for name in frappe.get_all(TXN, filters={"status": "Processing", "modified": ["<", cutoff]}, pluck="name", limit=20):
		frappe.db.set_value(BATCH, {"transaction": name, "status": "Submitting"}, "status", "Failed", update_modified=False)
		log_operation("Recovery", "Info", transaction=name, message="Processing resumed after interruption")
		commit()
		checkout_service.process(name)


def expire_stale_previews() -> None:
	"""Scheduler: previews nobody confirmed lose their remote drafts and return to the cart."""
	minutes = max(int(frappe.get_cached_doc("Sanvidhi POS Settings").draft_expiry_minutes or 30), 1)
	cutoff = add_to_date(now_datetime(), minutes=-minutes)
	for name in frappe.get_all(TXN, filters={"status": "Pending", "prepared_on": ["<", cutoff]}, pluck="name", limit=50):
		try:
			# A cashier may be confirming this very preview: never discard drafts under them.
			with transaction_guard(name, wait=0):
				txn = checkout_service._lock_txn(name)
				if txn.status != "Pending" or not txn.prepared_on or get_datetime(txn.prepared_on) >= cutoff:
					continue  # confirmed or re-prepared since the list was read
				checkout_service._discard_all(txn)
				txn.status = checkout_service.CART_STATUS["Return" if txn.is_return else "Sale"]
				txn.preview_hash = None
				txn.prepared_on = None
				txn.flags.ignore_permissions = True
				txn.save()
				log_operation("Preview Expired", "Info", transaction=name)
				commit()
		except TransactionBusyError:
			pass  # busy with a checkout action right now, nothing written yet; the next run looks again
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"Sanvidhi POS: could not expire preview {name}")
