# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Product aggregation: a read-only cache of every business site's sellable items.

The cache exists for fast search at the counter. It is never the authority: checkout asks each site
to price its own draft invoice, and `refresh_items` re-reads live price and stock on demand.
A product is identified by (site connection, item code); the same code on two sites is two products.
"""

import json

import frappe
from frappe import _
from frappe.utils import flt, getdate, now_datetime, today

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.integrations.site_registry import get_connection
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import RemoteSiteError
from sanvidhi_pos.utils.validators import clean_text

CACHE = "Sanvidhi Product Cache"
ITEM_FIELDS = ["name", "item_name", "item_group", "brand", "stock_uom", "description", "image", "is_stock_item"]
PRICE_FIELDS = ["item_code", "price_list_rate", "currency", "uom", "valid_from", "valid_upto"]


def _settings():
	return frappe.get_cached_doc("Sanvidhi POS Settings")


def sync_site_products(site: str) -> dict:
	"""Refresh the cache for one site. Returns counts. Raises RemoteSiteError on failure."""
	conn = get_connection(site, purpose="products")
	client = SiteClient(conn)
	page = max(int(_settings().sync_page_size or 200), 20)
	started = now_datetime()

	try:
		items = client.get_all_pages(
			"Item", fields=ITEM_FIELDS, page_size=page,
			filters={"disabled": 0, "is_sales_item": 1, "has_variants": 0}, operation="Product Sync",
		)
		codes = {i["name"] for i in items}
		prices = _price_map(client, conn, page)
		stock = _stock_map(client, conn, page)
		barcodes = _child_map(client, "Item Barcode", ["parent", "barcode"], page)
		uoms = _child_map(client, "UOM Conversion Detail", ["parent", "uom", "conversion_factor"], page)
	except RemoteSiteError as e:
		log_operation("Product Sync", "Failed", site=conn.name, message=str(e))
		commit()
		raise

	existing = dict(frappe.get_all(CACHE, filters={"site_connection": conn.name}, fields=["item_code", "name"], as_list=True))
	created = updated = 0
	for item in items:
		values = _cache_values(conn, item, prices.get(item["name"]), stock.get(item["name"]),
			barcodes.get(item["name"], []), uoms.get(item["name"], []), started)
		if item["name"] in existing:
			frappe.db.set_value(CACHE, existing[item["name"]], values, update_modified=False)
			updated += 1
		else:
			frappe.get_doc({"doctype": CACHE, "site_connection": conn.name, "item_code": item["name"], **values}).insert(ignore_permissions=True)
			created += 1

	removed = [name for code, name in existing.items() if code not in codes]
	if removed:
		frappe.db.set_value(CACHE, {"name": ["in", removed]}, {"disabled": 1, "fetched_at": started}, update_modified=False)

	frappe.db.set_value("Sanvidhi Site Connection", conn.name, "last_successful_sync", started, update_modified=False)
	stats = {"site": conn.name, "items": len(items), "created": created, "updated": updated, "disabled": len(removed)}
	log_operation("Product Sync", "Success", site=conn.name,
		message=_("{items} items: {created} new, {updated} updated, {disabled} no longer sold").format(**stats))
	commit()
	return stats


def _price_map(client, conn, page) -> dict:
	rows = client.get_all_pages(
		"Item Price", fields=PRICE_FIELDS, page_size=page,
		filters=[["price_list", "=", conn.selling_price_list], ["selling", "=", 1], ["customer", "is", "not set"]],
		operation="Product Sync",
	)
	current = getdate(today())
	by_item: dict[str, list] = {}
	for row in rows:
		if row.get("valid_from") and getdate(row["valid_from"]) > current:
			continue
		if row.get("valid_upto") and getdate(row["valid_upto"]) < current:
			continue
		by_item.setdefault(row["item_code"], []).append(row)
	return by_item


def _stock_map(client, conn, page) -> dict:
	rows = client.get_all_pages("Bin", fields=["item_code", "actual_qty"], page_size=page,
		filters={"warehouse": conn.default_warehouse}, operation="Product Sync")
	return {r["item_code"]: flt(r.get("actual_qty")) for r in rows}


def _child_map(client, doctype, fields, page) -> dict:
	rows = client.get_all_pages(doctype, fields=fields, page_size=page, parent="Item", operation="Product Sync")
	out: dict[str, list] = {}
	for r in rows:
		out.setdefault(r.pop("parent"), []).append(r)
	return out


def _pick_price(price_rows, stock_uom):
	"""Prefer the price for the stock UOM, then a price with no UOM."""
	if not price_rows:
		return None
	for row in price_rows:
		if row.get("uom") == stock_uom:
			return row
	for row in price_rows:
		if not row.get("uom"):
			return row
	return None


def _image_url(conn, image: str | None) -> str | None:
	"""Only public files on the business site itself are shown."""
	if not image:
		return None
	image = image.strip()
	if image.startswith("/files/"):
		return conn.base_url.rstrip("/") + image
	return None


def _cache_values(conn, item, price_rows, stock_qty, barcodes, uoms, fetched_at) -> dict:
	price = _pick_price(price_rows, item.get("stock_uom"))
	barcode_list = [b["barcode"] for b in barcodes if b.get("barcode")]
	uom_list = [{"uom": item.get("stock_uom"), "conversion_factor": 1}]
	uom_list += [{"uom": u["uom"], "conversion_factor": flt(u.get("conversion_factor")) or 1}
		for u in uoms if u.get("uom") and u.get("uom") != item.get("stock_uom")]
	search_text = " ".join(filter(None, [item["name"], item.get("item_name"), item.get("item_group"), *barcode_list])).lower()
	return {
		"item_name": item.get("item_name") or item["name"],
		"item_group": item.get("item_group"),
		"brand": item.get("brand"),
		"stock_uom": item.get("stock_uom"),
		"description": frappe.utils.strip_html(item.get("description") or "")[:2000],
		"image_url": _image_url(conn, item.get("image")),
		"is_stock_item": 1 if item.get("is_stock_item") else 0,
		"selling_rate": flt(price["price_list_rate"]) if price else 0,
		"has_price": 1 if price else 0,
		"currency": (price or {}).get("currency") or conn.currency,
		"price_list": conn.selling_price_list,
		"stock_qty": flt(stock_qty),
		"warehouse": conn.default_warehouse,
		"barcodes": "\n".join(barcode_list),
		"uoms_json": json.dumps(uom_list),
		"search_text": search_text[:5000],
		"disabled": 0,
		"fetched_at": fetched_at,
	}


def refresh_items(site: str, item_codes: list[str]) -> dict:
	"""Re-read live price and stock for some items of one site and update the cache."""
	conn = get_connection(site, purpose="products")
	codes = sorted({clean_text(c) for c in item_codes if c})[:200]
	if not codes:
		return {}
	client = SiteClient(conn)
	prices = client.get_list("Item Price", fields=PRICE_FIELDS, limit=1000, operation="Product Refresh",
		filters=[["price_list", "=", conn.selling_price_list], ["selling", "=", 1], ["customer", "is", "not set"], ["item_code", "in", codes]])
	bins = client.get_list("Bin", fields=["item_code", "actual_qty"], limit=1000, operation="Product Refresh",
		filters=[["warehouse", "=", conn.default_warehouse], ["item_code", "in", codes]])
	stock = {b["item_code"]: flt(b.get("actual_qty")) for b in bins}
	price_map: dict[str, list] = {}
	for p in prices:
		price_map.setdefault(p["item_code"], []).append(p)

	out = {}
	for row in frappe.get_all(CACHE, filters={"site_connection": conn.name, "item_code": ["in", codes]},
		fields=["name", "item_code", "stock_uom", "is_stock_item"]):
		price = _pick_price(price_map.get(row.item_code), row.stock_uom)
		values = {
			"selling_rate": flt(price["price_list_rate"]) if price else 0,
			"has_price": 1 if price else 0,
			"stock_qty": stock.get(row.item_code, 0),
			"fetched_at": now_datetime(),
		}
		frappe.db.set_value(CACHE, row.name, values, update_modified=False)
		out[row.item_code] = {**values, "is_stock_item": row.is_stock_item}
	commit()
	return out


def live_stock(conn, item_codes: list[str], client: SiteClient | None = None) -> dict[str, float]:
	"""Current stock in the site's default warehouse, read directly from the site."""
	client = client or SiteClient(conn)
	bins = client.get_list("Bin", fields=["item_code", "actual_qty"], limit=1000, operation="Stock Check",
		filters=[["warehouse", "=", conn.default_warehouse], ["item_code", "in", sorted(set(item_codes))]])
	return {b["item_code"]: flt(b.get("actual_qty")) for b in bins}


def search_products(sites: list[str], query: str | None = None, site: str | None = None, item_group: str | None = None,
	start: int = 0, page_length: int = 40, in_stock_only: bool = False) -> dict:
	"""Search the cache across the given sites. `sites` is the caller's permitted list."""
	allowed = set(sites)
	if site:
		if site not in allowed:
			return {"items": [], "has_more": False}
		allowed = {site}
	if not allowed:
		return {"items": [], "has_more": False}

	page_length = min(max(int(page_length or 40), 1), 100)
	start = max(int(start or 0), 0)
	filters = [["site_connection", "in", sorted(allowed)], ["disabled", "=", 0]]
	if item_group:
		filters.append(["item_group", "=", clean_text(item_group)])
	if in_stock_only:
		filters.append(["stock_qty", ">", 0])
	or_filters = None
	raw = clean_text(query, 100)
	q = raw.lower()
	if q:
		or_filters = [["search_text", "like", f"%{q}%"], ["item_code", "=", raw]]

	rows = frappe.get_all(
		CACHE,
		filters=filters,
		or_filters=or_filters,
		fields=["name", "site_connection", "item_code", "item_name", "item_group", "brand", "stock_uom", "selling_rate", "has_price",
			"currency", "stock_qty", "warehouse", "image_url", "barcodes", "is_stock_item", "uoms_json", "fetched_at", "description"],
		order_by="item_name asc",
		limit_start=start,
		limit_page_length=page_length + 1,
	)
	from sanvidhi_pos.integrations.site_registry import site_names_map

	has_more = len(rows) > page_length
	names = site_names_map({r.site_connection for r in rows})
	for r in rows:
		r["site_name"] = names.get(r.site_connection, r.site_connection)
		r["uoms"] = json.loads(r.pop("uoms_json") or "[]")
		r["barcodes"] = [b for b in (r.barcodes or "").split("\n") if b]
		r["description"] = (r.description or "")[:300]
	rows = rows[:page_length]
	from sanvidhi_pos.services.scheme_service import offers_for_products

	offers_for_products(rows)  # read-only; the site decides at checkout
	return {"items": rows, "has_more": has_more}


def find_by_barcode(sites: list[str], barcode: str) -> list[dict]:
	code = clean_text(barcode, 100)
	if not code or not sites:
		return []
	rows = frappe.get_all(CACHE, filters=[["site_connection", "in", sites], ["disabled", "=", 0],
		["barcodes", "like", f"%{code}%"]], fields=["name", "site_connection", "item_code", "barcodes"], limit=20)
	exact = [r for r in rows if code in (r.barcodes or "").split("\n")]
	exact += frappe.get_all(CACHE, filters=[["site_connection", "in", sites], ["disabled", "=", 0], ["item_code", "=", code]],
		fields=["name", "site_connection", "item_code", "barcodes"])
	seen, out = set(), []
	for r in exact:
		if r.name not in seen:
			seen.add(r.name)
			out.append(r)
	return out


def item_groups(sites: list[str]) -> list[str]:
	if not sites:
		return []
	return [g for g in frappe.get_all(CACHE, filters=[["site_connection", "in", sites], ["disabled", "=", 0]],
		pluck="item_group", distinct=True, order_by="item_group asc") if g]


def scheduled_sync() -> None:
	"""Hourly: refresh sites whose cache is older than the configured lifetime."""
	ttl = int(_settings().product_cache_ttl_minutes or 60)
	for site in frappe.get_all("Sanvidhi Site Connection",
		filters={"enabled": 1, "product_sync_enabled": 1, "connection_status": "Connected"}, fields=["name", "last_successful_sync"]):
		if site.last_successful_sync and (now_datetime() - site.last_successful_sync).total_seconds() < ttl * 60:
			continue
		try:
			sync_site_products(site.name)
		except Exception:
			frappe.log_error(title=f"Sanvidhi POS: product sync failed for {site.name}")
