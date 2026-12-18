# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Unified checkout across business sites.

    Draft ──prepare──▶ Pending ──confirm──▶ Processing ──▶ Completed | Partially Completed | Failed
      ▲                   │                                     │
      └──back_to_cart─────┘                                     └──retry (failed batches only)

prepare  For each site in the cart: create a draft Sales Invoice there. The site prices it, applies
         its pricing rules, item discounts, taxes and GST, and validates it. We read its figures back and check
         stock. Then the bill discount is shared between the sites on their own net totals and set on each draft
         (discount_service); every site's applied discounts are checked against what the POS asked for.
confirm  The cashier accepts exactly the preview they saw (matched by hash), with what the customer paid. The
         server shares it between the businesses (payment_service); what is missing must be confirmed as due,
         for a known customer. Both are saved together. Duplicate clicks are answered with the current state.
         Submission runs in a background job.
process  Each batch is submitted on its own site after reconciliation (see invoice_service).
finalize Status is derived from the batches; nothing is called successful until every batch is. Payments are
         linked to their invoices; the share of a failed invoice waits for it and is never given to another.
"""

from collections import OrderedDict

import frappe
from frappe import _
from frappe.utils import add_to_date, flt, get_datetime, now_datetime

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.integrations.site_registry import get_connection, site_names_map
from sanvidhi_pos.integrations import remote_invoice_service as remote
from sanvidhi_pos.services import balance_service, counter_service, discount_service, invoice_service, payment_service, posting_service, scheme_service
from sanvidhi_pos.services import customer_service
from sanvidhi_pos.services.customer_service import resolve_remote_customer
from sanvidhi_pos.services.product_service import live_stock
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import InvalidStateError, RemoteSiteError, SanvidhiPOSError, CustomerMappingRequired
from sanvidhi_pos.utils.idempotency import preview_hash
from sanvidhi_pos.utils.locks import guarded
from sanvidhi_pos.utils.permissions import require_transaction_access

TXN = "Sanvidhi POS Transaction"
BATCH = invoice_service.BATCH
PREPARABLE = {"Sale": ("Draft", "Pending"), "Return": ("Return Pending", "Pending")}
CART_STATUS = {"Sale": "Draft", "Return": "Return Pending"}


def _kind(txn) -> str:
	return "Return" if txn.is_return else "Sale"


def _lock_txn(name: str):
	frappe.db.get_value(TXN, name, "name", for_update=True)
	return frappe.get_doc(TXN, name)


def _expiry_minutes() -> int:
	return max(int(frappe.get_cached_doc("Sanvidhi POS Settings").draft_expiry_minutes or 30), 1)


# ------------------------------------------------------------------------------------ prepare


@guarded
def prepare(transaction: str) -> dict:
	txn = _lock_txn(transaction)
	require_transaction_access(txn, write=True)
	kind = _kind(txn)
	if txn.status not in PREPARABLE[kind]:
		raise InvalidStateError(_("Transaction {0} is {1}; it cannot be prepared for checkout.").format(txn.name, txn.status))
	if not txn.items:
		raise SanvidhiPOSError(_("The cart is empty."))
	if kind == "Sale":
		txn.counter_session = counter_service.require_checkout_session(txn)

	groups: "OrderedDict[str, list]" = OrderedDict()
	for row in txn.items:
		groups.setdefault(row.site_connection, []).append(row)

	# Sites no longer in the cart: remove their drafts.
	for batch in invoice_service.batches_of(txn.name):
		if batch.site_connection not in groups and batch.status != "Submitted":
			invoice_service.discard_batch(batch.name)

	resolved = _resolve_customer(txn, list(groups)) if kind == "Sale" and txn.customer else {}
	for site, rows in groups.items():
		_prepare_site(txn, site, rows, kind, resolved.get(site))
	if kind == "Sale":
		_apply_bill_discount(txn, groups)

	batches = invoice_service.batches_of(txn.name)
	txn.item_discount_total = flt(sum(flt(b.item_discount_total) for b in batches), 2)
	txn.bill_discount_amount = flt(sum(abs(flt(b.bill_discount_amount)) for b in batches), 2)
	txn.discount_total = flt(txn.item_discount_total + txn.bill_discount_amount, 2)
	ready = bool(batches) and all(b.status == "Draft Created" for b in batches) and len(batches) == len(groups)
	txn.status = "Pending"
	txn.prepared_on = now_datetime()
	txn.preview_hash = preview_hash([b.as_dict() for b in batches]) if ready else None
	txn.last_error = None if ready else _("One or more business sites could not prepare an invoice.")
	txn.flags.ignore_permissions = True
	txn.save()
	commit()
	return build_preview(txn)


def _prepare_site(txn, site: str, rows: list, kind: str, resolution: dict | None = None) -> None:
	batch = None
	try:
		conn = get_connection(site, purpose="invoice")
		original = _original_batch(txn, site) if kind == "Return" else None
		batch = invoice_service.get_or_create_batch(
			txn, conn, kind, return_against_invoice=original.remote_invoice if original else None)
		if batch.status == "Submitted":
			raise InvalidStateError(_("{0} is already invoiced for this transaction.").format(conn.site_name))
		client = SiteClient(conn, transaction=txn.name, batch=batch.name)

		if kind == "Sale":
			if txn.customer:
				_require_resolved(txn, conn, resolution)
			batch.remote_customer = resolve_remote_customer(txn.customer, conn)
			if txn.customer and resolution["remote_customer"] != batch.remote_customer:
				raise CustomerMappingRequired(_("The customer on {0} changed while this checkout was prepared. Review again.").format(conn.site_name))
			if not txn.customer:
				customer_service.verify_walk_in(client, conn)
			_check_stock(client, conn, rows)
		else:
			from sanvidhi_pos.services.return_service import refuse_unposted

			refuse_unposted(site, original.remote_invoice, conn.site_name)
			batch.remote_customer = original.remote_customer

		invoice_service.delete_remote_drafts(client, conn, batch)
		doc = invoice_service.create_draft_for_batch(client, conn, batch, txn)
		summary = invoice_service.apply_remote_doc(batch, doc, txn)
		if kind == "Sale":
			# The cashier's bill discount is added once every site is priced; here the draft may carry only what a
			# bill-level scheme of the business gave.
			discount_service.verify_sale(conn.site_name, rows, summary["items"], summary["discount_amount"], 0,
				scheme_bill=batch.scheme_discount_amount, site=conn.name)
			scheme_service.check_warehouses(conn, summary)
		else:
			_verify_return_discount(conn, summary, invoice_service.return_bill_discount(txn, site))
		batch.status = "Draft Created"
		batch.draft_created_on = now_datetime()
		batch.confirmed_grand_total = None
		batch.error_type = None
		batch.last_error = None
	except (RemoteSiteError, SanvidhiPOSError) as e:
		if batch is None:
			# No batch yet (site unavailable, missing original...): record the error on a fresh one
			# only if the site exists, so the preview can show it.
			if frappe.db.exists("Sanvidhi Site Connection", site):
				conn = frappe.get_doc("Sanvidhi Site Connection", site)
				original = _original_batch(txn, site, required=False) if kind == "Return" else None
				batch = invoice_service.get_or_create_batch(
					txn, conn, kind, return_against_invoice=original.remote_invoice if original else None)
			else:
				raise
		batch.status = "Pending"
		batch.error_type = getattr(e, "error_type", "Validation")
		batch.last_error = str(e)[:1000]
		log_operation("Checkout Prepare", "Failed", site=site, transaction=txn.name, batch=batch.name, message=str(e))
	finally:
		if batch is not None:
			batch.save(ignore_permissions=True)
			commit()


def _resolve_customer(txn, sites: list[str]) -> dict:
	"""Find or create the cart's customer on exactly the businesses in the cart, reading each business now: a
	Linked mapping counts only after the business confirmed in this checkout that the customer exists and is
	enabled. One result per business; a business without a ready result gets no draft (_require_resolved), the
	others go on."""
	try:
		rows = customer_service.ensure_everywhere(txn.customer, sites)
	except SanvidhiPOSError as e:  # another counter is setting the customer up: nothing is ready yet
		log_operation("Customer Mapping", "Failed", transaction=txn.name, message=str(e))
		return {site: {"site_connection": site, "state": "busy", "message": str(e), "remote_customer": None} for site in sites}
	return {r["site_connection"]: r for r in rows}


def _require_resolved(txn, conn, resolution: dict | None) -> None:
	if resolution and resolution["state"] in ("linked", "created") and resolution.get("remote_customer"):
		return
	message = (resolution or {}).get("message") or _("The customer is not ready on {0}. Retry before checkout.").format(conn.site_name)
	raise CustomerMappingRequired(message)


def _verify_return_discount(conn, summary: dict, expected) -> None:
	if expected is None:
		return
	applied = abs(flt(summary.get("discount_amount")))
	if abs(applied - flt(expected)) > discount_service.TOLERANCE:
		raise SanvidhiPOSError(_("{0} returned a bill discount of {1} on the credit note, not the {2} these items carried. The return is blocked.").format(
			conn.site_name, applied, flt(expected)))


def _apply_bill_discount(txn, groups) -> None:
	"""Share the bill discount between the sites, set each share on its draft and check what the site did with it."""
	if not txn.bill_discount_type:
		return
	batches = [b for b in invoice_service.batches_of(txn.name) if b.site_connection in groups]
	if len(batches) != len(groups) or any(b.status != "Draft Created" for b in batches):
		return  # some site has no draft: the preview is not ready, and the next prepare starts again
	# A business whose invoice carries a bill-level scheme cannot take a manual bill discount too: ERPNext puts the
	# scheme's discount back over it. Nothing is removed for the cashier; they choose.
	conflicts = []
	for b in batches:
		label = scheme_service.bill_scheme_label(b, invoice_service.site_items(txn, b.site_connection))
		if label:
			conflicts.append(b)
			name = site_names_map([b.site_connection]).get(b.site_connection, b.site_connection)
			_hold(b, "Scheme Conflict", _("{0} applies its bill-level scheme {1} to this invoice, and ERPNext would replace a manual bill discount with it. "
				"Remove the bill discount to check out with the scheme, or move {0}'s items to a separate sale.").format(name, label))
	if conflicts:
		log_operation("Checkout Prepare", "Failed", transaction=txn.name,
			message="Manual bill discount refused: bill-level scheme on " + ", ".join(b.site_connection for b in conflicts))
		return
	profile = frappe.get_cached_doc("Sanvidhi POS Profile", txn.pos_profile)
	eligible = {b.site_connection: flt(b.eligible_total) for b in batches}
	try:
		amount = discount_service.bill_amount(profile, txn.bill_discount_type, txn.bill_discount_value, sum(eligible.values()))
		shares = discount_service.allocate_bill(amount, eligible)
	except SanvidhiPOSError as e:
		for b in batches:
			_hold(b, "Validation", str(e))
		log_operation("Checkout Prepare", "Failed", transaction=txn.name, message=str(e))
		return
	for b in batches:
		portion = shares.get(b.site_connection) or 0
		if not portion:
			continue
		try:
			conn = get_connection(b.site_connection, purpose="invoice")
			client = SiteClient(conn, transaction=txn.name, batch=b.name)
			doc = remote.set_bill_discount(client, b.remote_invoice, discount_service.bill_fields(portion))
			summary = invoice_service.apply_remote_doc(b, doc, txn)
			if scheme_service.bill_scheme_label(b, invoice_service.site_items(txn, b.site_connection)):
				# A bill-level scheme appeared only once the discount was set: never let one silently replace the other.
				raise SanvidhiPOSError(_("{0} applied a bill-level scheme when the bill discount was added; a manual bill discount cannot be combined with it. "
					"Remove the bill discount to check out with the scheme.").format(conn.site_name))
			discount_service.verify_sale(conn.site_name, invoice_service.site_items(txn, b.site_connection), summary["items"],
				summary["discount_amount"], portion, site=conn.name)
			scheme_service.check_warehouses(conn, summary)
		except (RemoteSiteError, SanvidhiPOSError) as e:
			_hold(b, getattr(e, "error_type", "Validation"), str(e))
			log_operation("Checkout Prepare", "Failed", site=b.site_connection, transaction=txn.name, batch=b.name, message=str(e))
		finally:
			b.save(ignore_permissions=True)
			commit()


def _hold(batch, error_type: str, message: str) -> None:
	batch.status = "Pending"
	batch.error_type = error_type
	batch.last_error = message[:1000]
	batch.save(ignore_permissions=True)
	commit()


def _original_batch(txn, site: str, required: bool = True):
	name = invoice_service.batch_name(txn.return_against, site)
	if frappe.db.exists(BATCH, name):
		batch = frappe.get_doc(BATCH, name)
		if batch.status == "Submitted" and batch.remote_invoice:
			return batch
	if required:
		raise SanvidhiPOSError(_("The original sale has no submitted invoice on {0} to return against.").format(site))
	return None


def _check_stock(client, conn, rows) -> None:
	if not conn.update_stock:
		return
	stock_items = {r.item_code for r in rows if frappe.db.get_value("Sanvidhi Product Cache", r.product, "is_stock_item")}
	if not stock_items:
		return
	available = live_stock(conn, sorted(stock_items), client=client)
	needed: dict[str, float] = {}
	for r in rows:
		if r.item_code in stock_items:
			needed[r.item_code] = needed.get(r.item_code, 0) + flt(r.qty) * flt(r.conversion_factor or 1)
	short = [f"{code} (need {qty:g}, have {available.get(code, 0):g})" for code, qty in needed.items() if available.get(code, 0) < qty]
	if short:
		raise SanvidhiPOSError(_("Not enough stock in {0}: {1}").format(conn.default_warehouse, ", ".join(short)))


def build_preview(txn) -> dict:
	batches = invoice_service.batches_of(txn.name)
	names = site_names_map({b.site_connection for b in batches} | {r.site_connection for r in txn.items})
	sites = []
	for b in batches:
		rows = invoice_service.site_items(txn, b.site_connection)
		schemes = scheme_service.batch_view(b, rows)
		sites.append({
			"batch": b.name,
			"site_connection": b.site_connection,
			"site_name": names.get(b.site_connection, b.site_connection),
			"company": b.company,
			"status": b.status,
			"remote_invoice": b.remote_invoice,
			"remote_customer": b.remote_customer,
			"currency": b.currency,
			"gross_total": b.gross_total,
			"item_discount_total": b.item_discount_total,
			"scheme_item_discount_total": b.scheme_item_discount_total,
			"eligible_total": b.eligible_total,
			"bill_discount_amount": b.bill_discount_amount,
			"scheme_discount_amount": b.scheme_discount_amount,
			"bill_schemes": schemes["bill_schemes"],
			"free_items": schemes["free_items"],
			"net_total": b.net_total,
			**discount_service.tax_breakdown(frappe.parse_json(b.taxes_json or "[]")),
			"total_taxes": b.total_taxes,
			"grand_total": b.grand_total,
			"rounded_total": b.rounded_total,
			"taxes": frappe.parse_json(b.taxes_json or "[]"),
			"error": b.last_error if b.status != "Draft Created" else None,
			"error_type": b.error_type if b.status != "Draft Created" else None,
			"items": [{"item_code": r.item_code, "item_name": r.item_name, "qty": r.qty, "uom": r.uom,
				"discount_type": r.discount_type, "discount_value": r.discount_value, "discount_percentage": r.discount_percentage,
				"price_list_rate": r.remote_price_list_rate, "rate": r.remote_rate, "amount": r.remote_amount,
				"bill_discount": r.remote_bill_discount, "net_amount": r.remote_net_amount,
				"schemes": schemes["line_schemes"].get(r.name) or [],
				"scheme_discount": schemes["line_scheme_discount"].get(r.name) or 0} for r in rows],
		})
	totals: dict[str, float] = {}
	for s in sites:
		if s["status"] == "Draft Created" and s["currency"]:
			totals[s["currency"]] = totals.get(s["currency"], 0) + flt(s["rounded_total"] or s["grand_total"])
	expires_at = add_to_date(get_datetime(txn.prepared_on), minutes=_expiry_minutes()) if txn.prepared_on else None
	return {
		"transaction": txn.name,
		"status": txn.status,
		"is_return": txn.is_return,
		"customer": txn.customer,
		"customer_name": txn.customer_name,
		"ready": bool(txn.preview_hash),
		"preview_hash": txn.preview_hash,
		"expires_at": expires_at,
		"sites": sites,
		"discounts": {
			"bill_discount": {"discount_type": txn.bill_discount_type, "discount_value": txn.bill_discount_value,
				"reason": txn.bill_discount_reason} if txn.bill_discount_type else None,
			"gross_total": flt(sum(flt(s["gross_total"]) for s in sites), 2),
			"item_discount_total": txn.item_discount_total,
			"bill_discount_amount": txn.bill_discount_amount,
			"discount_total": txn.discount_total,
			"scheme_item_discount_total": flt(sum(flt(s["scheme_item_discount_total"]) for s in sites), 2),
			"scheme_discount_amount": flt(sum(flt(s["scheme_discount_amount"]) for s in sites), 2),
			"free_item_count": sum(len(s["free_items"]) for s in sites),
		},
		"totals_by_currency": totals,
		"payments": payment_service.tenders_of(txn.payments),
	}


# ------------------------------------------------------------------------------------ confirm


@guarded
def confirm(transaction: str, preview_hash_value: str, request_id: str | None = None, payments=None, due_amount=None) -> dict:
	txn = _lock_txn(transaction)
	require_transaction_access(txn, write=True)

	if request_id and txn.confirm_request_id == request_id and txn.status != "Pending":
		return status_payload(txn)  # the same click arriving twice
	if txn.status != "Pending":
		raise InvalidStateError(_("Transaction {0} is {1}; only a prepared checkout can be confirmed.").format(txn.name, txn.status))
	if not txn.preview_hash or preview_hash_value != txn.preview_hash:
		raise InvalidStateError(_("The checkout changed since it was reviewed. Review it again."))
	if txn.prepared_on and get_datetime(txn.prepared_on) < add_to_date(now_datetime(), minutes=-_expiry_minutes()):
		raise InvalidStateError(_("The preview expired. Review the checkout again."))
	if not txn.is_return:
		txn.counter_session = counter_service.require_checkout_session(txn, hold=True)

	batches = invoice_service.batches_of(txn.name)
	if not batches or any(b.status != "Draft Created" for b in batches):
		raise InvalidStateError(_("Every business site must have a prepared invoice before confirming."))
	if not txn.is_return:
		payment_service.apply_confirmed(txn, payments, due_amount)
		discount_service.record(txn, batches)
	for b in batches:
		b.confirmed_grand_total = b.grand_total
		b.save(ignore_permissions=True)

	txn.status = "Processing"
	txn.confirmed_on = now_datetime()
	txn.confirm_request_id = request_id
	txn.flags.ignore_permissions = True
	txn.save()
	log_operation("Checkout Confirmed", "Info", transaction=txn.name, message=", ".join(f"{b.site_connection}={b.grand_total}" for b in batches)
		+ ("" if txn.is_return else f"; collected {txn.collected_amount}, due {txn.due_amount}"))
	commit()
	enqueue_processing(txn.name)
	return status_payload(frappe.get_doc(TXN, txn.name))


def enqueue_processing(transaction: str) -> None:
	if frappe.in_test or frappe.flags.sanvidhi_pos_sync:
		process(transaction)
		return
	frappe.enqueue(
		"sanvidhi_pos.services.checkout_service.process",
		queue="short",
		timeout=900,
		job_id=f"sanvidhi_pos::process::{transaction}",
		deduplicate=True,
		enqueue_after_commit=True,
		transaction=transaction,
	)


# ------------------------------------------------------------------------------------ process


def process(transaction: str) -> None:
	for batch in invoice_service.batches_of(transaction):
		if batch.status not in ("Submitted", "Discarded"):
			invoice_service.submit_batch(batch.name)
	finalize(transaction, post_inline=True)


def finalize(transaction: str, post_inline: bool = False) -> None:
	"""Record the result of the invoices, then post the payments of the businesses that issued theirs.

	post_inline: post now, in this job, right after the invoices (the checkout's own processing). Otherwise the
	posting is queued. Either way a payment is posted only against its submitted invoice, and the scheduler and a
	manager's retry pick up whatever is left."""
	txn = _lock_txn(transaction)
	batches = invoice_service.batches_of(txn.name)
	submitted = [b for b in batches if b.status == "Submitted"]
	failed = [b for b in batches if b.status == "Failed"]
	in_flight = [b for b in batches if b.status in ("Submitting", "Draft Created", "Pending")]

	if batches and len(submitted) == len(batches):
		txn.status = "Completed"
		txn.completed_on = txn.completed_on or now_datetime()
		txn.last_error = None
	elif submitted and not in_flight:
		txn.status = "Partially Completed"
	elif failed and not in_flight:
		txn.status = "Failed"
	if failed:
		txn.last_error = "; ".join(f"{b.site_connection}: {b.last_error}" for b in failed)[:1000]

	txn.invoice_references = ", ".join(f"{b.site_connection}: {b.remote_invoice}" for b in submitted) or None
	currencies = {b.currency for b in submitted}
	if len(currencies) == 1:
		txn.currency = currencies.pop()
		txn.invoice_total = sum(flt(b.rounded_total or b.grand_total) for b in submitted)
	else:
		txn.invoice_total = None
		txn.currency = None
	if not txn.is_return:
		payment_service.after_invoicing(txn)
	txn.flags.ignore_permissions = True
	txn.save()

	if txn.is_return and submitted:
		from sanvidhi_pos.services.return_service import update_original_returns

		update_original_returns(txn.return_against)
		balance_service.refresh_due(txn.return_against)
	log_operation("Checkout Finalised", "Info", transaction=txn.name, message=f"{txn.status}: {txn.invoice_references or '-'}")
	commit()
	frappe.publish_realtime("sanvidhi_pos_transaction", {"name": txn.name, "status": txn.status}, user=txn.cashier, after_commit=True)
	if not post_inline:
		posting_service.enqueue(TXN, txn.name)
		return
	try:
		posting_service.post_all(TXN, txn.name)
	except Exception:
		# The invoices are recorded; a payment left half-way is found by the scheduler (Posting → Outcome Unknown →
		# asked on the site before anything is repeated).
		frappe.log_error(title="Sanvidhi POS: inline payment posting", reference_doctype=TXN, reference_name=txn.name)
		log_operation("Payment Posting", "Failed", transaction=txn.name, message="Inline posting stopped; the scheduler continues it.")
	commit()
	frappe.publish_realtime("sanvidhi_pos_transaction", {"name": txn.name, "status": txn.status, "payments": True}, user=txn.cashier, after_commit=True)


def _site_payments(txn, batches) -> tuple[dict, bool]:
	"""Per business: what was paid with which method and where its Payment Entry stands; and whether a posting that
	started with this checkout is still running. No posting errors: those are for managers (Invoice Recovery)."""
	issued = {b.site_connection for b in batches if b.status == "Submitted"}
	out: dict[str, list] = {}
	pending = False
	for p in txn.get("payments") or []:
		if not p.intended_site or not payment_service.is_received(p):
			continue
		state = p.posting_status or payment_service.NOT_POSTED
		if p.posting_due and p.intended_site in issued and (state == "Posting" or (state == payment_service.NOT_POSTED and not p.posting_attempts)):
			pending = True
		out.setdefault(p.intended_site, []).append({
			"mode_of_payment": p.mode_of_payment,
			"amount": p.amount,
			"posting": state if p.posting_due or state != payment_service.NOT_POSTED else "Off",
			"payment_entry": p.remote_payment_entry if state == posting_service.POSTED else None,
		})
	return out, pending


def status_payload(txn) -> dict:
	batches = invoice_service.batches_of(txn.name)
	names = site_names_map({b.site_connection for b in batches})
	balances = [] if txn.is_return or not batches else balance_service.sale_balances(txn)
	by_site = {r["site_connection"]: r for r in balances}
	payments, posting_pending = ({}, False) if txn.is_return else _site_payments(txn, batches)
	return {
		"transaction": txn.name,
		"status": txn.status,
		"is_return": txn.is_return,
		"invoice_references": txn.invoice_references,
		"invoice_total": txn.invoice_total,
		"currency": txn.currency,
		"last_error": txn.last_error,
		"balances": balances,
		"collected_amount": txn.collected_amount,
		"due_amount": txn.due_amount,
		"posting_pending": posting_pending,
		"batches": [{
			"batch": b.name,
			"site_connection": b.site_connection,
			"site_name": names.get(b.site_connection, b.site_connection),
			"status": b.status,
			"remote_invoice": b.remote_invoice,
			"grand_total": b.grand_total,
			"rounded_total": b.rounded_total,
			"currency": b.currency,
			"error_type": b.error_type,
			"last_error": b.last_error,
			"attempts": b.attempts,
			"collected": by_site.get(b.site_connection, {}).get("collected"),
			"remaining_due": by_site.get(b.site_connection, {}).get("remaining"),
			"payments": payments.get(b.site_connection, []),
		} for b in batches],
	}


# ------------------------------------------------------------------------------------ back out


@guarded
def back_to_cart(transaction: str) -> dict:
	"""Leave the preview: delete the remote drafts, keep the cart."""
	txn = _lock_txn(transaction)
	require_transaction_access(txn, write=True)
	if txn.status != "Pending":
		raise InvalidStateError(_("Only a checkout under review can go back to the cart."))
	_discard_all(txn)
	txn.status = CART_STATUS[_kind(txn)]
	txn.preview_hash = None
	txn.prepared_on = None
	txn.flags.ignore_permissions = True
	txn.save()
	commit()
	return status_payload(txn)


@guarded
def cancel(transaction: str) -> dict:
	"""Cancel a transaction that has no submitted invoice. Submitted invoices need a return."""
	txn = _lock_txn(transaction)
	require_transaction_access(txn, write=True)
	if txn.status not in ("Draft", "Pending", "Failed", "Return Pending"):
		raise InvalidStateError(_("A {0} transaction cannot be cancelled. Use a return for invoiced items.").format(txn.status))
	if any(b.status == "Submitted" for b in invoice_service.batches_of(txn.name)):
		raise InvalidStateError(_("Part of this transaction is already invoiced. Use a return instead."))
	_discard_all(txn)
	txn.status = "Cancelled"
	txn.preview_hash = None
	txn.flags.ignore_permissions = True
	txn.save()
	log_operation("Transaction Cancelled", "Info", transaction=txn.name)
	commit()
	return status_payload(txn)


def _discard_all(txn) -> None:
	errors = []
	for batch in invoice_service.batches_of(txn.name):
		if batch.status == "Submitted":
			continue
		try:
			invoice_service.discard_batch(batch.name)
		except (RemoteSiteError, InvalidStateError) as e:
			errors.append(f"{batch.site_connection}: {e}")
	if errors:
		commit()
		raise InvalidStateError(_("Could not remove every draft invoice: {0}").format("; ".join(errors)))
