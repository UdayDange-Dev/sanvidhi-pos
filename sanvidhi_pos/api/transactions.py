# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Transaction history, details, receipts and recovery."""

import frappe
from frappe import _

from sanvidhi_pos.api import as_int, page_args, paged, remote_errors
from sanvidhi_pos.services import checkout_service, invoice_service, payment_service, retry_service, scheme_service
from sanvidhi_pos.services.receipt_service import get_receipt as _receipt
from sanvidhi_pos.utils.permissions import (
	AUDITOR,
	MANAGE_ROLES,
	SELL_ROLES,
	VIEW_ROLES,
	has_any_role,
	require_roles,
	require_transaction_access,
)
from sanvidhi_pos.utils.validators import clean_text

TXN = "Sanvidhi POS Transaction"
STATUSES = ("Draft", "Pending", "Processing", "Completed", "Partially Completed", "Failed", "Cancelled", "Return Pending")


def _txn(name: str):
	txn = frappe.get_doc(TXN, name)
	require_transaction_access(txn, write=False)
	return txn


@frappe.whitelist(methods=["GET"])
def search_transactions(query: str | None = None, status: str | None = None, from_date: str | None = None,
	to_date: str | None = None, is_return=None, start=0, page_length=50) -> dict:
	require_roles(VIEW_ROLES)
	filters = []
	if not has_any_role(MANAGE_ROLES | {AUDITOR}):
		filters.append(["cashier", "=", frappe.session.user])
	if status:
		if status not in STATUSES:
			frappe.throw(_("Unknown status {0}.").format(status))
		filters.append(["status", "=", status])
	if from_date:
		filters.append(["posting_datetime", ">=", from_date])
	if to_date:
		filters.append(["posting_datetime", "<=", f"{to_date} 23:59:59"])
	if is_return not in (None, ""):
		filters.append(["is_return", "=", as_int(is_return)])
	q = clean_text(query, 100)
	or_filters = [["name", "like", f"%{q}%"], ["customer_name", "like", f"%{q}%"],
		["invoice_references", "like", f"%{q}%"], ["sites_involved", "like", f"%{q}%"]] if q else None
	start, page_length = page_args(start, page_length)
	rows = frappe.get_all(TXN, filters=filters, or_filters=or_filters,
		fields=["name", "status", "is_return", "return_against", "customer_name", "posting_datetime", "cashier", "invoice_total",
			"currency", "estimated_total", "sites_involved", "invoice_references", "payment_status", "return_status", "due_amount"],
		order_by="creation desc, name desc", limit_start=start, limit_page_length=page_length + 1)
	for r in rows:
		r.payment_status = payment_service.status_label(r.payment_status)
	return paged(rows, page_length)


def _can_record_payment(txn) -> bool:
	"""Correct the payments of a sale, or record the refunds of a return. A checkout under review is paid at the POS Counter."""
	received = [p for p in txn.payments if payment_service.is_received(p)]
	if txn.status not in payment_service.INVOICED_STATUSES or any(payment_service.is_final(p) for p in received):
		return False
	if received and not has_any_role(MANAGE_ROLES):
		return False  # a correction
	try:
		require_transaction_access(txn, write=True)
	except frappe.PermissionError:
		frappe.clear_messages()
		return False
	return True


def _can_release(txn) -> bool:
	"""A checkout left under review (Pending) that this user may send back to the cart or cancel."""
	if txn.status != "Pending" or not has_any_role(SELL_ROLES):
		return False
	try:
		require_transaction_access(txn, write=True)
	except frappe.PermissionError:
		frappe.clear_messages()
		return False
	return True


@frappe.whitelist(methods=["GET"])
def get_transaction(transaction: str) -> dict:
	txn = _txn(transaction)
	data = {
		"doc": {k: txn.get(k) for k in ("name", "status", "is_return", "return_against", "pos_profile", "terminal", "cashier",
			"customer", "customer_name", "posting_datetime", "payment_status", "return_status", "invoice_total", "currency",
			"estimated_total", "total_qty", "collected_amount", "due_amount", "invoice_references", "last_error", "prepared_on", "confirmed_on", "completed_on")},
		"items": [{k: r.get(k) for k in ("name", "site_connection", "item_code", "item_name", "qty", "uom", "discount_percentage",
			"estimated_rate", "remote_rate", "remote_amount", "returned_qty", "invoice_batch")} for r in txn.items],
		"payments": payment_service.payment_rows(txn),
		"tenders": payment_service.tenders_of(txn.payments),
		"due": list(payment_service.amounts_due(txn).values()),
		"can_settle": has_any_role(MANAGE_ROLES) and txn.status in payment_service.INVOICED_STATUSES,
		"status": checkout_service.status_payload(txn),
		"returns": frappe.get_all(TXN, filters={"return_against": txn.name, "is_return": 1},
			fields=["name", "status", "posting_datetime", "invoice_references"], order_by="creation asc"),
		"can_retry": has_any_role(MANAGE_ROLES) and txn.status in ("Partially Completed", "Failed"),
		"can_return": has_any_role(MANAGE_ROLES) and not txn.is_return and txn.status in ("Completed", "Partially Completed"),
		"can_record_payment": _can_record_payment(txn),
		"can_release": _can_release(txn),
		"can_manage": has_any_role(MANAGE_ROLES),
	}
	data["doc"]["payment_status"] = payment_service.status_label(txn.payment_status)
	# Promotional schemes on each business's invoice, and its discounts by kind (scheme and manual kept apart).
	data["schemes"], line_schemes = {}, {}
	for b in invoice_service.batches_of(txn.name):
		view = scheme_service.batch_view(b, invoice_service.site_items(txn, b.site_connection))
		line_schemes.update(view["line_schemes"])
		data["schemes"][b.site_connection] = {"free_items": view["free_items"], "bill_schemes": view["bill_schemes"],
			**{k: b.get(k) for k in ("scheme_item_discount_total", "scheme_discount_amount", "item_discount_total", "bill_discount_amount")}}
	for item in data["items"]:
		item["schemes"] = line_schemes.get(item["name"]) or []
	if has_any_role(MANAGE_ROLES | {AUDITOR}):
		data["log"] = frappe.get_all("Sanvidhi Operation Log", filters={"transaction_ref": txn.name},
			fields=["creation", "operation", "status", "site_connection", "http_status", "duration_ms", "message"],
			order_by="creation asc", limit=200)
	return data


@frappe.whitelist(methods=["GET"])
def get_receipt(transaction: str) -> dict:
	return _receipt(_txn(transaction))


@frappe.whitelist(methods=["POST"])
def settle_payment(transaction: str, payment: str, reference: str | None = None, settled_on: str | None = None) -> dict:
	"""A manager confirms that a payment reached the business. Nothing is sent to any site."""
	require_roles(MANAGE_ROLES)
	txn = payment_service.settle(transaction, payment, reference, settled_on)
	return {"payment_status": txn.payment_status, "payments": payment_service.payment_rows(txn)}


@frappe.whitelist(methods=["POST"])
def retry_failed(transaction: str) -> dict:
	"""Retry only the failed site operations, with their original idempotency keys."""
	require_roles(MANAGE_ROLES)
	with remote_errors():
		return retry_service.retry_transaction(transaction)


RECOVERY = {
	"batches": ("Sanvidhi Invoice Batch", {"status": ["in", ["Failed", "Submitting"]]},
		["name", "transaction", "site_connection", "batch_type", "status", "error_type", "last_error", "attempts",
			"max_attempts", "next_retry_on", "last_attempt_on", "remote_invoice", "grand_total", "currency"]),
	"payments": ("Sanvidhi POS Payment", {"posting_status": ["in", ["Failed", "Outcome Unknown", "Posting", "Verification Failed"]]},
		["name", "parent", "parenttype", "intended_site", "mode_of_payment", "amount", "remote_invoice", "posting_status", "posting_error",
			"posting_attempts", "last_posting_attempt", "remote_payment_entry"]),
	"reconciliations": ("Sanvidhi Payment Reconciliation", {"status": "Reconciliation Required"},
		["name", "site_connection", "remote_invoice", "customer", "customer_name", "source", "currency", "site_outstanding", "unposted", "unexplained", "problem",
			"detected_on"]),
	"transactions": (TXN, {"status": ["in", ["Partially Completed", "Failed", "Processing"]]},
		["name", "status", "customer_name", "posting_datetime", "invoice_references", "last_error", "is_return"]),
}


def _recovery_page(section: str, start: int, page_length: int) -> dict:
	doctype, filters, fields = RECOVERY[section]
	rows = frappe.get_all(doctype, filters=filters, fields=fields, order_by="modified desc, name desc",
		limit_start=start, limit_page_length=page_length + 1)
	return {**paged(rows, page_length), "total": frappe.db.count(doctype, filters)}


@frappe.whitelist(methods=["GET"])
def recovery_queue(section: str | None = None, start=0, page_length=50) -> dict:
	"""Batches needing attention and transactions not fully completed, a page at a time.

	Without `section`: the first page of both lists (keys batches / transactions, as before) plus
	batches_more / transactions_more and their totals. With section = one of the lists ("payments", "reconciliations", ...): the
	next page of that list only, as {rows, has_more, total}."""
	require_roles(MANAGE_ROLES | {AUDITOR})
	start, page_length = page_args(start, page_length)
	if section:
		if section not in RECOVERY:
			frappe.throw(_("Unknown section {0}.").format(section))
		return _recovery_page(section, start, page_length)
	out = {"can_retry": has_any_role(MANAGE_ROLES)}
	for key in RECOVERY:
		page = _recovery_page(key, 0, page_length)
		out[key], out[f"{key}_more"], out[f"{key}_total"] = page["rows"], page["has_more"], page["total"]
	return out
