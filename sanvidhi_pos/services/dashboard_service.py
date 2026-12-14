# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Dashboard figures.

Two kinds of number are kept apart on purpose:
- counts of local POS transactions and invoice operations (what this POS did);
- invoice totals as reported by each business site, per site and per currency. They are never
  added across businesses or currencies into one "consolidated sales" figure, which would not be an
  accounting figure of any company.
"""

import frappe
from frappe.utils import flt, getdate, now_datetime, today

from sanvidhi_pos.integrations.site_registry import get_enabled_sites, site_names_map

TXN = "Sanvidhi POS Transaction"
BATCH = "Sanvidhi Invoice Batch"


def get_dashboard(cashier: str | None = None) -> dict:
	day_start = getdate(today())
	txn_filters = {"creation": [">=", day_start]}
	if cashier:
		txn_filters["cashier"] = cashier

	counts = {}
	for row in frappe.get_all(TXN, filters={**txn_filters, "is_return": 0}, fields=["status", {"COUNT": "*", "as": "n"}], group_by="status"):
		counts[row.status] = row.n

	txn_names = frappe.get_all(TXN, filters=txn_filters, pluck="name")
	batch_rows = frappe.get_all(BATCH, filters={"transaction": ["in", txn_names or [""]]},
		fields=["site_connection", "status", "batch_type", "currency", "grand_total", "rounded_total"])
	ops = {"submitted": 0, "failed": 0, "in_progress": 0}
	per_site: dict[tuple, dict] = {}
	for b in batch_rows:
		if b.status == "Submitted":
			ops["submitted"] += 1
			key = (b.site_connection, b.currency)
			entry = per_site.setdefault(key, {"site_connection": b.site_connection, "currency": b.currency,
				"sales": 0.0, "returns": 0.0, "invoices": 0})
			amount = flt(b.rounded_total or b.grand_total)
			if b.batch_type == "Return":
				entry["returns"] += amount
			else:
				entry["sales"] += amount
			entry["invoices"] += 1
		elif b.status == "Failed":
			ops["failed"] += 1
		elif b.status in ("Submitting", "Draft Created", "Pending"):
			ops["in_progress"] += 1

	sales_by_currency: dict[str, float] = {}
	for entry in per_site.values():
		cur = entry["currency"] or ""
		sales_by_currency[cur] = flt(sales_by_currency.get(cur, 0) + entry["sales"] - entry["returns"], 2)

	names = site_names_map({k[0] for k in per_site})
	site_totals = []
	for entry in per_site.values():
		entry["site_name"] = names.get(entry["site_connection"], entry["site_connection"])
		site_totals.append(entry)

	sites = get_enabled_sites()
	recent = frappe.get_all(TXN, filters={"cashier": cashier} if cashier else {},
		fields=["name", "status", "customer_name", "posting_datetime", "invoice_total", "currency", "is_return", "invoice_references", "sites_involved"],
		order_by="creation desc", limit=10)
	recent_invoices = frappe.get_all(BATCH, filters={"status": "Submitted", "transaction": ["in", [r.name for r in recent] or [""]]},
		fields=["transaction", "site_connection", "remote_invoice", "grand_total", "currency", "batch_type", "submitted_on"],
		order_by="submitted_on desc", limit=10)

	return {
		"generated_at": now_datetime(),
		"local": {
			"transactions_today": sum(counts.values()),
			"completed": counts.get("Completed", 0),
			"partially_completed": counts.get("Partially Completed", 0),
			"failed": counts.get("Failed", 0),
			"processing": counts.get("Processing", 0) + counts.get("Pending", 0),
			"invoices_submitted": ops["submitted"],
			"invoice_failures": ops["failed"],
			"invoice_in_progress": ops["in_progress"],
		},
		"site_totals": site_totals,
		"sites": [{
			"name": s.name,
			"site_name": s.site_name,
			"company": s.company,
			"connection_status": s.connection_status,
			"last_connection_test": s.last_connection_test,
			"last_successful_sync": s.last_successful_sync,
			"invoice_creation_enabled": s.invoice_creation_enabled,
		} for s in sites],
		"recent_transactions": recent,
		"recent_invoices": recent_invoices,
		"open_failures": frappe.db.count(BATCH, {"status": "Failed"}),
		# Net of credit notes, per currency, as invoiced by the businesses. Never added across currencies.
		"sales_by_currency": [{"currency": c, "amount": a} for c, a in sorted(sales_by_currency.items())],
		"open_counters": frappe.db.count("Sanvidhi POS Counter Session", {"status": "Open", "docstatus": 0, **({"cashier": cashier} if cashier else {})}),
	}
