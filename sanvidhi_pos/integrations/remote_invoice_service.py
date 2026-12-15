# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Sales Invoice operations on a business site, through its standard API.

Nothing here calculates a price, a tax or a total. The business site does all of that when the draft
invoice is saved; we only read the results back.
"""

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.utils.exceptions import RemoteNotFoundError
from sanvidhi_pos.utils.idempotency import marker, remarks_for

DOCTYPE = "Sales Invoice"
LOOKUP_FIELDS = ["name", "docstatus", "grand_total", "is_return", "remarks", "company", "customer"]


def build_sale_payload(conn, batch, items, transaction_name: str) -> dict:
	"""Draft Sales Invoice for one site. Only item identity, quantity and discount input are sent."""
	payload = {
		"doctype": DOCTYPE,
		"company": conn.company,
		"customer": batch.remote_customer,
		"selling_price_list": conn.selling_price_list,
		"update_stock": 1 if conn.update_stock else 0,
		"remarks": remarks_for(batch.idempotency_key, transaction_name),
		"items": [],
	}
	if conn.update_stock:
		payload["set_warehouse"] = conn.default_warehouse
	if conn.taxes_and_charges:
		payload["taxes_and_charges"] = conn.taxes_and_charges
	for row in items:
		line = {
			"item_code": row.item_code,
			"qty": row.qty,
			"uom": row.uom,
			"warehouse": conn.default_warehouse,
		}
		if row.discount_percentage:
			line["discount_percentage"] = row.discount_percentage
		payload["items"].append(line)
	return payload


def build_return_payload(client: SiteClient, conn, batch, lines: list[dict], transaction_name: str,
	reduce_original: bool = False) -> dict:
	"""Credit note against the original invoice, produced by ERPNext's own `make_sales_return`.

	`lines` holds {"remote_item_row": <original Sales Invoice Item name>, "qty": <positive qty>}.
	Rows not being returned are dropped, quantities are set (negative), everything else is ERPNext's.
	reduce_original: apply the credit to the original invoice's outstanding amount. ERPNext keeps it on the credit
	note anyway if it is more than that.
	"""
	doc = client.call(
		"erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return",
		operation="Return Draft",
		source_name=batch.return_against_invoice,
	)
	wanted = {line["remote_item_row"]: line["qty"] for line in lines}
	kept = []
	for item in doc.get("items") or []:
		qty = wanted.get(item.get("sales_invoice_item"))
		if qty:
			item["qty"] = -abs(qty)
			item.pop("stock_qty", None)
			kept.append(item)
	if len(kept) != len(wanted):
		raise RemoteNotFoundError("Some returned lines were not found on the original invoice.", site=conn.name)
	doc["items"] = kept
	doc["remarks"] = remarks_for(batch.idempotency_key, transaction_name)
	doc.pop("payments", None)
	if reduce_original:
		doc["update_outstanding_for_self"] = 0
	return doc


def find_by_key(client: SiteClient, conn, key: str) -> list[dict]:
	"""Invoices on the site that carry this idempotency key (normally zero or one)."""
	return client.get_list(
		DOCTYPE,
		fields=LOOKUP_FIELDS,
		filters=[["company", "=", conn.company], ["remarks", "like", f"%{marker(key)}%"]],
		order_by="creation asc",
		limit=20,
		operation="Invoice Reconcile",
	)


def fetch(client: SiteClient, name: str) -> dict | None:
	try:
		return client.get_doc(DOCTYPE, name, operation="Invoice Reconcile")
	except RemoteNotFoundError:
		return None


def create_draft(client: SiteClient, payload: dict, operation: str = "Invoice Draft") -> dict:
	return client.insert(payload, operation=operation)


def submit(client: SiteClient, doc: dict, operation: str = "Invoice Submit") -> dict:
	return client.submit(doc, operation=operation)


def delete_draft(client: SiteClient, name: str) -> None:
	client.delete(DOCTYPE, name, operation="Invoice Discard")


def summarize(doc: dict) -> dict:
	"""The figures a receipt and a preview need, exactly as the business site calculated them."""
	return {
		"name": doc.get("name"),
		"docstatus": int(doc.get("docstatus") or 0),
		"currency": doc.get("currency"),
		"net_total": doc.get("net_total"),
		"total_taxes": doc.get("total_taxes_and_charges"),
		"grand_total": doc.get("grand_total"),
		"rounded_total": doc.get("rounded_total"),
		"outstanding_amount": doc.get("outstanding_amount"),
		"is_return": doc.get("is_return"),
		"taxes": [
			{
				"description": t.get("description"),
				"rate": t.get("rate"),
				"tax_amount": t.get("tax_amount_after_discount_amount", t.get("tax_amount")),
			}
			for t in (doc.get("taxes") or [])
		],
		"items": [
			{
				"idx": i.get("idx"),
				"name": i.get("name"),
				"item_code": i.get("item_code"),
				"item_name": i.get("item_name"),
				"qty": i.get("qty"),
				"uom": i.get("uom"),
				"rate": i.get("rate"),
				"amount": i.get("amount"),
				"sales_invoice_item": i.get("sales_invoice_item"),
			}
			for i in sorted(doc.get("items") or [], key=lambda r: r.get("idx") or 0)
		],
	}
