# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""The consolidated customer-facing receipt.

It summarises one checkout across businesses. It is not a tax invoice: each business issued its own
legal Sales Invoice (or credit note) on its own site, and the receipt lists them. Every amount on it
is a figure the business site calculated; nothing is recalculated here.
"""

import frappe
from frappe import _
from frappe.utils import flt

from sanvidhi_pos.integrations.site_registry import site_names_map
from sanvidhi_pos.services import balance_service, discount_service, invoice_service, payment_service, scheme_service

BRAND = "Sanvidhi POS"
TAGLINE = "One Checkout. Multiple Businesses. One Experience."


def get_receipt(txn) -> dict:
	batches = invoice_service.batches_of(txn.name)
	names = site_names_map({b.site_connection for b in batches})
	balances = {} if txn.is_return else {r["site_connection"]: r for r in balance_service.sale_balances(txn)}
	businesses, pending = [], []
	for b in batches:
		rows = invoice_service.site_items(txn, b.site_connection)
		schemes = scheme_service.batch_view(b, rows)
		entry = {
			"site_connection": b.site_connection,
			"site_name": names.get(b.site_connection, b.site_connection),
			"company": b.company,
			"invoice": b.remote_invoice if b.status == "Submitted" else None,
			"status": b.status,
			"currency": b.currency,
			"items": [{
				"item_code": r.item_code,
				"item_name": r.item_name,
				"qty": r.qty,
				"uom": r.uom,
				"price_list_rate": r.remote_price_list_rate,
				"discount_type": r.discount_type,
				"discount_value": r.discount_value,
				"rate": r.remote_rate,
				"amount": r.remote_amount,
				"schemes": schemes["line_schemes"].get(r.name) or [],
				"scheme_discount": schemes["line_scheme_discount"].get(r.name) or 0,
			} for r in rows],
			"gross_total": b.gross_total,
			"item_discount_total": b.item_discount_total,
			"bill_discount_amount": b.bill_discount_amount,
			"scheme_item_discount_total": b.scheme_item_discount_total,
			"scheme_discount_amount": b.scheme_discount_amount,
			"bill_schemes": schemes["bill_schemes"],
			"free_items": schemes["free_items"],
			"net_total": b.net_total,
			**discount_service.tax_breakdown(frappe.parse_json(b.taxes_json or "[]")),
			"taxes": frappe.parse_json(b.taxes_json or "[]"),
			"total_taxes": b.total_taxes,
			"grand_total": b.grand_total,
			"rounded_total": b.rounded_total,
			"outstanding_amount": b.outstanding_amount,
			"collected": balances.get(b.site_connection, {}).get("at_sale"),
			"remaining_due": balances.get(b.site_connection, {}).get("remaining"),
			# Only entries read back from the site and matched; a payment still being posted is not listed.
			"payment_entries": [{"mode_of_payment": p.mode_of_payment, "amount": p.amount, "payment_entry": p.remote_payment_entry}
				for p in txn.payments if p.intended_site == b.site_connection and payment_service.is_received(p)
				and p.posting_status == "Posted" and p.remote_payment_entry] if b.status == "Submitted" else [],
		}
		(businesses if b.status == "Submitted" else pending).append(entry)

	totals: dict[str, float] = {}
	for b in businesses:
		if b["currency"]:
			totals[b["currency"]] = totals.get(b["currency"], 0) + flt(b["rounded_total"] or b["grand_total"])

	notes = [_("Each business listed above has issued its own tax invoice. This receipt is a summary of your purchase, not a tax invoice.")]
	if txn.is_return:
		notes = [_("Each business listed above has issued its own credit note against its original invoice. This receipt is a summary, not a tax document.")]
	if pending:
		notes.append(_("Some items are not invoiced yet: {0}. They will appear on a separate receipt once invoiced.").format(
			", ".join(p["site_name"] for p in pending)))

	return {
		"brand": BRAND,
		"tagline": TAGLINE,
		"title": _("Return Receipt") if txn.is_return else _("Receipt"),
		"transaction": txn.name,
		"is_return": txn.is_return,
		"return_against": txn.return_against,
		"status": txn.status,
		"posting_datetime": txn.posting_datetime,
		"cashier": frappe.utils.get_fullname(txn.cashier) if txn.cashier else None,
		"customer": txn.customer,
		"customer_name": txn.customer_name or _("Walk-in customer"),
		"customer_address": frappe.db.get_value("Customer", txn.customer, "spos_address") if txn.customer else None,
		"businesses": businesses,
		"pending": pending,
		"totals_by_currency": totals,
		"discount_total": flt(sum(abs(flt(b["item_discount_total"])) + abs(flt(b["bill_discount_amount"])) for b in businesses), 2),
		"scheme_savings": flt(sum(abs(flt(b["scheme_item_discount_total"])) + abs(flt(b["scheme_discount_amount"])) for b in businesses), 2),
		"payments": [{k: t[k] for k in ("mode_of_payment", "amount", "reference_no")}
			for t in payment_service.tenders_of([p for p in txn.payments if payment_service.is_received(p)])],
		"collected": flt(sum(flt(p.amount) for p in txn.payments if payment_service.is_received(p)), 3),
		"due": flt(sum(r["remaining"] for r in balances.values()), 3) if txn.payment_status in ("Unpaid", "Partly Paid") else 0,
		"notes": notes,
	}
