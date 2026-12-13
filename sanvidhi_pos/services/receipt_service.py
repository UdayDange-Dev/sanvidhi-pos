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
from sanvidhi_pos.services import invoice_service

BRAND = "Sanvidhi POS"
TAGLINE = "One Checkout. Multiple Businesses. One Experience."


def get_receipt(txn) -> dict:
	batches = invoice_service.batches_of(txn.name)
	names = site_names_map({b.site_connection for b in batches})
	businesses, pending = [], []
	for b in batches:
		rows = invoice_service.site_items(txn, b.site_connection)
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
				"rate": r.remote_rate,
				"amount": r.remote_amount,
			} for r in rows],
			"net_total": b.net_total,
			"taxes": frappe.parse_json(b.taxes_json or "[]"),
			"total_taxes": b.total_taxes,
			"grand_total": b.grand_total,
			"rounded_total": b.rounded_total,
			"outstanding_amount": b.outstanding_amount,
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
	notes.append(_("Payment recorded at the counter has not been settled with the businesses."))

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
		"businesses": businesses,
		"pending": pending,
		"totals_by_currency": totals,
		"payments": [{"mode_of_payment": p.mode_of_payment, "amount": p.amount, "reference_no": p.reference_no} for p in txn.payments],
		"notes": notes,
	}
