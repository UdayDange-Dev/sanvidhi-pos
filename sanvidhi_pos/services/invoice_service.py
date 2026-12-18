# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Invoice batches: one business site's invoice (or credit note) within one transaction.

Every operation that could create or change a remote invoice first *reconciles*: it asks the site
for the invoice by name and by the batch's idempotency marker. That is what makes retries safe:

- found and submitted  -> record it, never submit again;
- found as a draft     -> reuse it;
- not found            -> create it.

A draft is submitted only if its grand total still equals the total the cashier confirmed.
"""

import json

import frappe
from frappe import _
from frappe.utils import add_to_date, flt, now_datetime

from sanvidhi_pos.integrations import remote_invoice_service as remote
from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.integrations.site_registry import get_connection
from sanvidhi_pos.services import discount_service, scheme_service
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import InvalidStateError, RemoteSiteError, RemoteValidationError, SanvidhiPOSError
from sanvidhi_pos.utils.idempotency import batch_key, marker

BATCH = "Sanvidhi Invoice Batch"
TXN_ITEM = "Sanvidhi POS Transaction Item"
FREE_ITEM = "Sanvidhi Invoice Free Item"
TOTAL_TOLERANCE = 0.01


def batch_name(transaction: str, site: str) -> str:
	return f"{transaction}-{site}"


def get_or_create_batch(txn, conn, batch_type: str, return_against_invoice: str | None = None):
	name = batch_name(txn.name, conn.name)
	if frappe.db.exists(BATCH, name):
		batch = frappe.get_doc(BATCH, name)
		if batch.status == "Discarded":
			batch.status = "Pending"
		return batch
	settings = frappe.get_cached_doc("Sanvidhi POS Settings")
	batch = frappe.get_doc({
		"doctype": BATCH,
		"transaction": txn.name,
		"site_connection": conn.name,
		"batch_type": batch_type,
		"status": "Pending",
		"company": conn.company,
		"return_against_invoice": return_against_invoice,
		"idempotency_key": batch_key(txn.transaction_uuid, conn.name, batch_type),
		"max_attempts": int(conn.max_retry_attempts or settings.default_max_retry_attempts or 3),
		"attempts": 0,
	})
	batch.insert(ignore_permissions=True)
	return batch


def site_items(txn, site: str) -> list:
	return [row for row in txn.items if row.site_connection == site]


# ---------------------------------------------------------------------------------- reconcile


def reconcile(client: SiteClient, conn, batch) -> dict | None:
	"""Return the remote invoice this batch owns (full document), or None if there is none."""
	if batch.remote_invoice:
		doc = remote.fetch(client, batch.remote_invoice)
		if doc and marker(batch.idempotency_key) in (doc.get("remarks") or ""):
			return doc
	matches = remote.find_by_key(client, conn, batch.idempotency_key)
	submitted = [m for m in matches if int(m.get("docstatus") or 0) == 1]
	if len(submitted) > 1:
		log_operation("Invoice Reconcile", "Failed", site=conn.name, transaction=batch.transaction, batch=batch.name,
			message=_("More than one submitted invoice carries this batch's key: {0}").format(", ".join(m["name"] for m in submitted)))
	if submitted:
		return remote.fetch(client, submitted[0]["name"])
	drafts = [m for m in matches if int(m.get("docstatus") or 0) == 0]
	if drafts:
		return remote.fetch(client, drafts[0]["name"])
	return None


def delete_remote_drafts(client: SiteClient, conn, batch) -> list[str]:
	"""Delete every draft carrying this batch's key. Refuses if one is already submitted."""
	matches = remote.find_by_key(client, conn, batch.idempotency_key)
	submitted = [m["name"] for m in matches if int(m.get("docstatus") or 0) == 1]
	if submitted:
		raise InvalidStateError(_("{0} already has submitted invoice {1} for this transaction.").format(conn.site_name, submitted[0]))
	deleted = []
	for m in matches:
		if int(m.get("docstatus") or 0) == 0:
			remote.delete_draft(client, m["name"])
			deleted.append(m["name"])
	return deleted


# ---------------------------------------------------------------------------------- drafts


def create_draft_for_batch(client: SiteClient, conn, batch, txn) -> dict:
	items = site_items(txn, conn.name)
	if not items:
		raise SanvidhiPOSError(_("The transaction has no items for {0}.").format(conn.site_name))
	if batch.batch_type == "Return":
		lines = []
		for row in items:
			original_row = original_remote_row(row.original_item)
			if not original_row:
				raise SanvidhiPOSError(_("Returned item {0} is not linked to a line of the original invoice.").format(row.item_code))
			lines.append({"remote_item_row": original_row, "qty": row.qty})
		from sanvidhi_pos.services.balance_service import sale_balances

		# While the sale still has a due, the credit note lowers that due instead of standing on its own.
		original = frappe.get_doc("Sanvidhi POS Transaction", txn.return_against)
		has_due = any(b["remaining"] > 0.005 for b in sale_balances(original) if b["site_connection"] == conn.name)
		payload = remote.build_return_payload(client, conn, batch, lines, txn.name, reduce_original=has_due,
			bill_discount=return_bill_discount(txn, conn.name))
		operation = "Return Draft"
	else:
		payload = remote.build_sale_payload(conn, batch, items, txn.name)
		operation = "Invoice Draft"
	return remote.create_draft(client, payload, operation=operation)


def return_bill_discount(txn, site: str):
	"""The bill discount the returned lines take back, or None if their sale had no POS bill discount on this site."""
	original = batch_name(txn.return_against, site)
	if not flt(frappe.db.get_value(BATCH, original, "bill_discount_amount")):
		return None
	shares = discount_service.return_shares(site_items(txn, site))
	return sum(shares.values())


def original_remote_row(original_item: str | None) -> str | None:
	"""The original invoice row a return line goes back to: a paid line, or a free item the scheme gave."""
	if not original_item:
		return None
	return frappe.db.get_value(TXN_ITEM, original_item, "remote_item_row") or frappe.db.get_value(FREE_ITEM, original_item, "remote_item_row")


def _scheme_bill(batch, summary: dict) -> bool:
	"""Whether the invoice's bill discount is a bill-level scheme's (ERPNext's), not the cashier's."""
	if batch.batch_type == "Return":
		against = frappe.db.get_value("Sanvidhi POS Transaction", batch.transaction, "return_against")
		return bool(against and flt(frappe.db.get_value(BATCH, batch_name(against, batch.site_connection), "scheme_discount_amount")))
	names = scheme_service.transaction_rules(summary)
	scheme_service.remember_bill_rules(batch, names)
	return bool(names)


def apply_remote_doc(batch, doc: dict, txn=None) -> dict:
	"""Copy the site's own figures onto the batch and, if given, onto the transaction lines.

	Item discounts are split: a paid row carrying a pricing rule was discounted by the business's scheme, any other
	difference from the price list is the cashier's manual discount (the two never meet on one line: see verify_sale).
	A bill discount is the scheme's when ERPNext applied a bill-level rule, otherwise the cashier's.
	"""
	summary = remote.summarize(doc)
	items = summary["items"]
	batch.gross_total = flt(sum(flt(flt(i.get("price_list_rate")) * flt(i.get("qty")), 2) for i in items), 2)
	batch.scheme_item_discount_total = flt(sum(
		flt((flt(i.get("price_list_rate")) - flt(i.get("rate"))) * flt(i.get("qty")), 2)
		for i in items if not scheme_service.is_free(i) and scheme_service.rules_of(i.get("pricing_rules"))), 2)
	batch.item_discount_total = flt(batch.gross_total - flt(summary.get("total")) - batch.scheme_item_discount_total, 2)
	discount = flt(summary.get("discount_amount"), 2)
	if _scheme_bill(batch, summary):
		batch.scheme_discount_amount, batch.bill_discount_amount = discount, 0
	else:
		batch.scheme_discount_amount, batch.bill_discount_amount = 0, discount
	batch.eligible_total = flt(flt(summary["net_total"]) + (discount if summary.get("apply_discount_on") == "Net Total" else 0), 2)
	_sync_free_items(batch, items)
	batch.remote_invoice = summary["name"]
	batch.remote_docstatus = summary["docstatus"]
	batch.currency = summary["currency"]
	batch.net_total = summary["net_total"]
	batch.total_taxes = summary["total_taxes"]
	batch.grand_total = summary["grand_total"]
	batch.rounded_total = summary["rounded_total"]
	batch.outstanding_amount = summary["outstanding_amount"]
	batch.taxes_json = json.dumps(summary["taxes"], default=str)
	if txn is not None:
		_apply_line_figures(batch, txn, summary["items"])
	return summary


def _sync_free_items(batch, items: list[dict]) -> None:
	"""The free rows ERPNext added, as it added them. Rows keep their names while the remote row is the same, because
	a return line names the free row it gives back."""
	existing = {r.remote_item_row: r for r in batch.get("free_items") or []}
	rows = []
	for i in items:
		if not scheme_service.is_free(i):
			continue
		values = {"item_code": i.get("item_code"), "item_name": i.get("item_name"), "qty": flt(i.get("qty")), "uom": i.get("uom"),
			"warehouse": i.get("warehouse"), "pricing_rule": ", ".join(scheme_service.rules_of(i.get("pricing_rules"))),
			"remote_item_row": i.get("name"), "rate": flt(i.get("rate")), "amount": flt(i.get("amount"))}
		row = existing.pop(i.get("name"), None)
		if row is not None:
			row.update(values)
			rows.append(row)
		else:
			rows.append(values)
	batch.set("free_items", [])
	for row in rows:
		batch.append("free_items", row)


def _apply_line_figures(batch, txn, remote_items: list[dict]) -> None:
	rows = site_items(txn, batch.site_connection)
	pairs = []
	# Free rows are ERPNext's own (kept in the batch's Free Items). A sale's cart lines are its paid rows; a return's
	# lines are found by the original row they give back, free or paid.
	paid = [r for r in remote_items if not scheme_service.is_free(r)]
	if batch.batch_type == "Return":
		by_original = {r.get("sales_invoice_item"): r for r in remote_items}
		for row in rows:
			pairs.append((row, by_original.get(original_remote_row(row.original_item))))
	elif len(rows) == len(paid):
		pairs = list(zip(rows, paid))
	else:
		queue = {}
		for r in paid:
			queue.setdefault(r.get("item_code"), []).append(r)
		pairs = [(row, (queue.get(row.item_code) or [None]).pop(0) if queue.get(row.item_code) else None) for row in rows]

	for row, ritem in pairs:
		values = {
			"remote_rate": flt(ritem.get("rate")) if ritem else None,
			"remote_amount": flt(ritem.get("amount")) if ritem else None,
			"remote_price_list_rate": flt(ritem.get("price_list_rate")) if ritem else None,
			"remote_discount_amount": flt(ritem.get("discount_amount")) if ritem else None,
			"remote_bill_discount": flt(ritem.get("distributed_discount_amount")) if ritem else None,
			"remote_net_amount": flt(ritem.get("net_amount")) if ritem else None,
			"remote_pricing_rules": ", ".join(scheme_service.rules_of(ritem.get("pricing_rules"))) if ritem else None,
			"invoice_batch": batch.name,
		}
		if batch.batch_type == "Sale" and ritem:
			values["remote_item_row"] = ritem.get("name")
		row.update(values)
		# Written directly to the row so concurrent batch updates never collide on the parent's
		# `modified` timestamp. Cart lines are always saved before they are batched.
		if row.name:
			frappe.db.set_value(TXN_ITEM, row.name, values, update_modified=False)


# ---------------------------------------------------------------------------------- submit


def submit_batch(name: str) -> "frappe.model.document.Document":
	"""Bring one batch to Submitted, safely. Never raises for remote failures: records them.

	Only one worker can claim a batch: the row is locked (SELECT ... FOR UPDATE) while its status
	moves to Submitting, and that is committed before any remote call. A second worker then sees
	Submitting and leaves it alone. A worker that dies mid-way leaves Submitting behind;
	`retry_service.recover_stuck` turns that into Failed so it can be retried (after reconciling).
	"""
	status = frappe.db.get_value(BATCH, name, "status", for_update=True)
	batch = frappe.get_doc(BATCH, name)
	if status in ("Submitted", "Discarded", "Submitting"):
		return batch
	_submit_claimed(batch)
	return batch


def _submit_claimed(batch) -> None:
	txn = frappe.get_doc("Sanvidhi POS Transaction", batch.transaction)
	batch.attempts = int(batch.attempts or 0) + 1
	batch.last_attempt_on = now_datetime()
	batch.status = "Submitting"
	batch.save(ignore_permissions=True)
	commit()

	conn = None
	try:
		conn = get_connection(batch.site_connection, purpose="invoice")
		client = SiteClient(conn, transaction=txn.name, batch=batch.name)
		expected_bill = flt(batch.bill_discount_amount)  # the share the cashier confirmed
		# What the cashier saw of the schemes: the free goods and the bill-level scheme discount.
		confirmed_free = scheme_service.free_signature(batch.get("free_items"))
		confirmed_scheme = flt(batch.scheme_discount_amount)
		doc = reconcile(client, conn, batch)
		if doc is None:
			# The draft is gone (deleted on the site or expired). Recreate it from the transaction;
			# it is submitted below only if its total equals what the cashier confirmed.
			doc = create_draft_for_batch(client, conn, batch, txn)
			if batch.batch_type == "Sale" and expected_bill:
				doc = remote.set_bill_discount(client, doc.get("name"), discount_service.bill_fields(expected_bill))

		docstatus = int(doc.get("docstatus") or 0)
		if docstatus == 2:
			apply_remote_doc(batch, doc)
			raise RemoteValidationError(_("Invoice {0} was cancelled on the business site.").format(doc.get("name")), site=conn.name)
		if docstatus == 0:
			confirmed = batch.confirmed_grand_total
			if confirmed is not None and abs(flt(doc.get("grand_total")) - flt(confirmed)) > TOTAL_TOLERANCE:
				apply_remote_doc(batch, doc, txn)
				_fail(batch, conn, "Total Changed",
					_("The invoice total on {0} is now {1}, but the cashier confirmed {2}. Review the transaction before retrying.").format(
						conn.site_name, flt(doc.get("grand_total")), flt(confirmed)), retryable=False)
				return
			if batch.batch_type == "Sale":
				summary = apply_remote_doc(batch, doc, txn)
				try:
					discount_service.verify_sale(conn.site_name, site_items(txn, batch.site_connection), summary["items"],
						summary["discount_amount"], expected_bill, scheme_bill=confirmed_scheme, site=conn.name)
				except SanvidhiPOSError as e:
					_fail(batch, conn, "Discount Changed", str(e), retryable=False)
					return
				now_free = scheme_service.free_signature(summary["items"])
				if now_free != confirmed_free:
					_fail(batch, conn, "Scheme Changed", _("The free items {0} gives on this invoice changed since the cashier confirmed it "
						"(confirmed: {1}; now: {2}). Review the transaction before retrying.").format(
						conn.site_name, scheme_service.describe_free(confirmed_free), scheme_service.describe_free(now_free)), retryable=False)
					return
				try:
					scheme_service.check_warehouses(conn, summary)
				except SanvidhiPOSError as e:
					_fail(batch, conn, "Warehouse", str(e), retryable=False)
					return
			doc = remote.submit(client, doc, operation="Return Submit" if batch.batch_type == "Return" else "Invoice Submit")

		apply_remote_doc(batch, doc, txn)
		batch.status = "Submitted"
		batch.submitted_on = batch.submitted_on or now_datetime()
		batch.error_type = None
		batch.last_error = None
		batch.next_retry_on = None
		log_operation("Invoice Submitted", "Success", site=conn.name, transaction=txn.name, batch=batch.name,
			message=f"{batch.remote_invoice} grand total {batch.grand_total} {batch.currency or ''}")
	except RemoteSiteError as e:
		_fail(batch, conn, e.error_type, str(e), retryable=e.retryable or e.outcome_unknown)
	except SanvidhiPOSError as e:
		_fail(batch, conn, "Configuration", str(e), retryable=False)
	finally:
		batch.save(ignore_permissions=True)
		commit()


def _fail(batch, conn, error_type: str, message: str, retryable: bool) -> None:
	batch.status = "Failed"
	batch.error_type = error_type
	batch.last_error = message[:1000]
	batch.next_retry_on = None
	if retryable and conn and conn.enable_automatic_retry and int(batch.attempts or 0) < int(batch.max_attempts or 0):
		backoff = max(int(conn.retry_backoff_minutes or 5), 1) * int(batch.attempts or 1)
		batch.next_retry_on = add_to_date(now_datetime(), minutes=backoff)
	log_operation("Invoice Failed", "Failed", site=batch.site_connection, transaction=batch.transaction, batch=batch.name,
		message=f"{error_type}: {message}")


def discard_batch(name: str) -> None:
	"""Delete the batch's remote drafts and mark it Discarded. Never discards a submitted invoice."""
	batch = frappe.get_doc(BATCH, name)
	if batch.status == "Submitted":
		raise InvalidStateError(_("Batch {0} is already invoiced and cannot be discarded.").format(name))
	conn = frappe.get_doc("Sanvidhi Site Connection", batch.site_connection)
	client = SiteClient(conn, transaction=batch.transaction, batch=batch.name)
	try:
		doc = reconcile(client, conn, batch)
		if doc and int(doc.get("docstatus") or 0) == 1:
			# An earlier attempt did submit it: record it instead of losing it.
			txn = frappe.get_doc("Sanvidhi POS Transaction", batch.transaction)
			apply_remote_doc(batch, doc, txn)
			batch.status = "Submitted"
			batch.submitted_on = batch.submitted_on or now_datetime()
			batch.save(ignore_permissions=True)
			commit()
			raise InvalidStateError(_("{0} already has submitted invoice {1}; it has been recorded.").format(conn.site_name, doc.get("name")))
		delete_remote_drafts(client, conn, batch)
	except RemoteSiteError as e:
		batch.last_error = str(e)[:1000]
		batch.save(ignore_permissions=True)
		commit()
		raise
	batch.status = "Discarded"
	batch.remote_docstatus = None
	batch.last_error = None
	batch.save(ignore_permissions=True)
	log_operation("Invoice Discard", "Success", site=conn.name, transaction=batch.transaction, batch=batch.name)
	commit()


def batches_of(transaction: str, include_discarded: bool = False) -> list:
	filters = {"transaction": transaction}
	if not include_discarded:
		filters["status"] = ["!=", "Discarded"]
	return [frappe.get_doc(BATCH, n) for n in frappe.get_all(BATCH, filters=filters, pluck="name", order_by="creation asc")]
