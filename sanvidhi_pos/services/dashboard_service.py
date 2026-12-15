# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Dashboard figures.

Two kinds of number are kept apart on purpose:
- counts of local POS transactions and invoice operations (what this POS did);
- invoice totals as reported by each business site, per site and per currency. They are never
  added across currencies into one "consolidated sales" figure, which would not be an accounting
  figure of any company.

Date boundaries. "Today" is the site's calendar day, [today 00:00, tomorrow 00:00) in the system
time zone, and each figure is dated by the event it measures:
- invoiced sales and credit notes: when the business site's invoice was submitted (`submitted_on`);
- checkouts: when the cashier confirmed them (`confirmed_on`). Carts that were never confirmed
  (Draft, Pending review, Cancelled) are not transactions and are not counted.

Credit notes come back from ERPNext with negative totals, so net sales = sales + returns.

Scope. A cashier sees figures for their own transactions and counter sessions; managers,
administrators and auditors see everything (decided by the caller, `api.pos.get_dashboard`).
"""

import frappe
from frappe.query_builder.functions import Count
from frappe.utils import add_days, flt, getdate, now_datetime, today

from sanvidhi_pos.integrations.site_registry import get_enabled_sites, site_names_map

TXN = "Sanvidhi POS Transaction"
BATCH = "Sanvidhi Invoice Batch"
SESSION = "Sanvidhi POS Counter Session"
LOG = "Sanvidhi Operation Log"

# Statuses of a checkout the cashier confirmed. Draft / Pending / Cancelled carts are not transactions.
CONFIRMED_STATUSES = ("Processing", "Completed", "Partially Completed", "Failed")


def count(doctype: str, filters: list) -> int:
	"""SELECT COUNT(*) with list-style filters (frappe.db.count accepts dict filters only)."""
	return int(frappe.get_all(doctype, filters=filters, fields=[{"COUNT": "*", "as": "n"}])[0].n or 0)


def day_bounds(day=None) -> tuple:
	start = getdate(day or today())
	return start, add_days(start, 1)


def _batch_query(cashier: str | None):
	b = frappe.qb.DocType(BATCH)
	t = frappe.qb.DocType(TXN)
	q = frappe.qb.from_(b).join(t).on(t.name == b.transaction)
	if cashier:
		q = q.where(t.cashier == cashier)
	return q, b


def _today_batches(start, end, cashier: str | None) -> list[dict]:
	"""Invoices and credit notes submitted on the business sites in [start, end)."""
	q, b = _batch_query(cashier)
	return (
		q.select(b.site_connection, b.batch_type, b.currency, b.grand_total, b.rounded_total)
		.where((b.status == "Submitted") & (b.submitted_on >= start) & (b.submitted_on < end))
		.run(as_dict=True)
	)


def _recovery_batches(cashier: str | None) -> int:
	"""Invoice operations that failed and still need a retry or a decision (any date)."""
	q, b = _batch_query(cashier)
	return int(q.select(Count(b.name)).where(b.status == "Failed").run()[0][0] or 0)


def summarize_batches(batches: list[dict]) -> tuple[list[dict], list[dict]]:
	"""Per business site and currency: invoices, credit notes, sales, returns (negative) and net."""
	per_site: dict[tuple, dict] = {}
	for b in batches:
		key = (b.site_connection, b.currency)
		entry = per_site.setdefault(key, {"site_connection": b.site_connection, "currency": b.currency,
			"sales": 0.0, "returns": 0.0, "invoices": 0, "credit_notes": 0})
		amount = flt(b.rounded_total or b.grand_total)
		if b.batch_type == "Return":
			entry["returns"] += -abs(amount)  # a credit note reduces sales, whatever sign it was stored with
			entry["credit_notes"] += 1
		else:
			entry["sales"] += amount
			entry["invoices"] += 1
	by_currency: dict[str, float] = {}
	for e in per_site.values():
		e["sales"], e["returns"] = flt(e["sales"], 2), flt(e["returns"], 2)
		e["net"] = flt(e["sales"] + e["returns"], 2)
		by_currency[e["currency"] or ""] = flt(by_currency.get(e["currency"] or "", 0) + e["net"], 2)
	names = site_names_map({k[0] for k in per_site})
	site_totals = []
	for e in per_site.values():
		e["site_name"] = names.get(e["site_connection"], e["site_connection"])
		site_totals.append(e)
	site_totals.sort(key=lambda x: (x["site_name"] or "", x["currency"] or ""))
	return site_totals, [{"currency": c, "amount": a} for c, a in sorted(by_currency.items())]


def get_dashboard(cashier: str | None = None, day=None) -> dict:
	start, end = day_bounds(day)
	own = [["cashier", "=", cashier]] if cashier else []

	# Checkouts confirmed today, by outcome.
	counts = {}
	for row in frappe.get_all(TXN, filters=own + [["is_return", "=", 0], ["status", "in", CONFIRMED_STATUSES],
			["confirmed_on", ">=", start], ["confirmed_on", "<", end]], fields=["status", {"COUNT": "*", "as": "n"}], group_by="status"):
		counts[row.status] = row.n

	site_totals, sales_by_currency = summarize_batches(_today_batches(start, end, cashier))

	tolerance = flt(frappe.get_cached_doc("Sanvidhi POS Settings").variance_tolerance)
	pending_review = frappe.get_all(SESSION, filters=own + [["status", "=", "Closed"], ["docstatus", "=", 1],
		["review_status", "=", "Pending Review"]], fields=["adjusted_variance", "variance"])
	cash_review = sum(1 for s in pending_review
		if abs(flt(s.adjusted_variance if s.adjusted_variance is not None else s.variance)) > tolerance + 0.005)

	log_filters = [["status", "=", "Failed"], ["creation", ">=", start], ["creation", "<", end]]
	if cashier:
		log_filters.append(["user", "=", cashier])

	sites = get_enabled_sites()
	kpis = {
		"sales_today": sales_by_currency,
		"invoices_today": sum(e["invoices"] for e in site_totals),
		"credit_notes_today": sum(e["credit_notes"] for e in site_totals),
		"transactions_today": sum(counts.values()),
		"completed_today": counts.get("Completed", 0),
		"open_counters": count(SESSION, own + [["status", "=", "Open"], ["docstatus", "=", 0]]),
		"pending_recovery": _recovery_batches(cashier),
		"partially_completed": count(TXN, own + [["status", "=", "Partially Completed"]]),
		"failed_operations_today": count(LOG, log_filters),
		"cash_pending_review": cash_review,
		"sessions_pending_review": len(pending_review),
		"businesses_connected": sum(1 for s in sites if s.connection_status == "Connected"),
		"businesses_enabled": len(sites),
	}

	recent = frappe.get_all(TXN, filters=own + [["status", "!=", "Draft"]],
		fields=["name", "status", "customer_name", "posting_datetime", "confirmed_on", "invoice_total", "currency", "is_return",
			"invoice_references", "sites_involved"], order_by="modified desc", limit=8)

	return {
		"generated_at": now_datetime(),
		"day": str(start),
		"kpis": kpis,
		# Kept for existing callers.
		"local": {
			"transactions_today": kpis["transactions_today"],
			"completed": counts.get("Completed", 0),
			"partially_completed": counts.get("Partially Completed", 0),
			"failed": counts.get("Failed", 0),
			"processing": counts.get("Processing", 0),
			"invoices_submitted": kpis["invoices_today"],
		},
		"site_totals": site_totals,
		"sales_by_currency": sales_by_currency,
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
		"open_failures": kpis["pending_recovery"],
		"open_counters": kpis["open_counters"],
	}
