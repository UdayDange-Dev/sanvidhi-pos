# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""The unified cart. A cart is a `Sanvidhi POS Transaction` in status Draft.

The browser sends only what the cashier chose: (site, item code, quantity, UOM, discount %).
Everything else comes from the server: the product cache supplies the estimate shown while
shopping, and each business site prices its own invoice at checkout. Prices sent by a browser are
ignored.
"""

import json

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from sanvidhi_pos.integrations.site_registry import get_connection, profile_sites
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError, SiteUnavailableError
from sanvidhi_pos.utils.locks import guarded, transaction_guard
from sanvidhi_pos.utils.idempotency import new_transaction_uuid
from sanvidhi_pos.utils.permissions import require_profile, require_transaction_access
from sanvidhi_pos.utils.validators import MAX_CART_LINES, clean_text, validate_percentage, validate_qty

TXN = "Sanvidhi POS Transaction"
EDITABLE_STATUSES = ("Draft",)


def save_cart(pos_profile: str, items: list[dict], customer: str | None = None, terminal: str | None = None,
	transaction: str | None = None) -> "frappe.model.document.Document":
	if not transaction:
		return _save_cart(pos_profile, items, customer, terminal, None)
	# An edit must not land while a checkout of this cart is being prepared on the business sites.
	with transaction_guard(transaction):
		return _save_cart(pos_profile, items, customer, terminal, transaction)


def _save_cart(pos_profile, items, customer, terminal, transaction):
	profile = require_profile(pos_profile)
	if terminal:
		term = frappe.db.get_value("Sanvidhi POS Terminal", terminal, ["pos_profile", "enabled"], as_dict=True)
		if not term or not term.enabled or term.pos_profile != profile.name:
			raise SanvidhiPOSError(_("POS Counter {0} is not an enabled POS counter of profile {1}.").format(terminal, profile.name))
	if customer and not frappe.db.exists("Customer", {"name": customer, "disabled": 0}):
		raise SanvidhiPOSError(_("Customer {0} does not exist or is disabled.").format(customer))

	if transaction:
		txn = frappe.get_doc(TXN, transaction)
		require_transaction_access(txn, write=True)
		if txn.is_return:
			raise InvalidStateError(_("A return is edited from the Returns page."))
		if txn.status not in EDITABLE_STATUSES:
			raise InvalidStateError(_("Transaction {0} is {1} and can no longer be edited.").format(txn.name, txn.status))
		if txn.pos_profile != profile.name:
			raise SanvidhiPOSError(_("A cart cannot move to a different POS profile."))
	else:
		txn = frappe.new_doc(TXN)
		txn.pos_profile = profile.name
		txn.cashier = frappe.session.user
		txn.status = "Draft"
		txn.transaction_uuid = new_transaction_uuid()
		txn.naming_series = "SPOS-.YYYY.-"

	txn.terminal = terminal or txn.terminal
	txn.customer = customer or None
	txn.posting_datetime = now_datetime()
	txn.set("items", validated_lines(profile, items))
	update_totals(txn)
	txn.flags.ignore_permissions = True
	txn.save() if not txn.is_new() else txn.insert()
	if terminal:
		frappe.db.set_value("Sanvidhi POS Terminal", terminal, {"last_used_by": frappe.session.user, "last_used_on": now_datetime()}, update_modified=False)
	return txn


def validated_lines(profile, items) -> list[dict]:
	if isinstance(items, str):
		items = json.loads(items)
	if not isinstance(items, list):
		raise SanvidhiPOSError(_("Cart items must be a list."))
	if len(items) > MAX_CART_LINES:
		raise SanvidhiPOSError(_("A cart can hold at most {0} lines.").format(MAX_CART_LINES))

	allowed_sites = set(profile_sites(profile))
	max_discount = flt(profile.max_discount_percentage) if profile.allow_discount else 0
	merged: dict[tuple, dict] = {}
	connections = {}

	for raw in items:
		if not isinstance(raw, dict):
			raise SanvidhiPOSError(_("Invalid cart line."))
		site = clean_text(raw.get("site_connection") or raw.get("site"))
		item_code = clean_text(raw.get("item_code"))
		if site not in allowed_sites:
			raise SanvidhiPOSError(_("Business site {0} is not part of profile {1}.").format(site, profile.name))
		if site not in connections:
			try:
				connections[site] = get_connection(site, purpose="invoice")
			except SiteUnavailableError as e:
				raise SanvidhiPOSError(str(e))
		conn = connections[site]

		product = frappe.db.get_value("Sanvidhi Product Cache", {"site_connection": site, "item_code": item_code},
			["name", "item_name", "stock_uom", "uoms_json", "selling_rate", "stock_qty", "disabled", "price_list"], as_dict=True)
		if not product or product.disabled:
			raise SanvidhiPOSError(_("Item {0} is not available from {1}.").format(item_code, conn.site_name))

		qty = validate_qty(raw.get("qty"))
		discount = validate_percentage(raw.get("discount_percentage"), maximum=max_discount) if raw.get("discount_percentage") else 0
		if discount and not profile.allow_discount:
			raise SanvidhiPOSError(_("Discounts are not allowed on profile {0}.").format(profile.name))

		uoms = {u["uom"]: flt(u.get("conversion_factor")) or 1 for u in json.loads(product.uoms_json or "[]")}
		uom = clean_text(raw.get("uom")) or product.stock_uom
		if uom not in uoms:
			raise SanvidhiPOSError(_("UOM {0} is not allowed for {1}.").format(uom, item_code))

		key = (site, item_code, uom, discount)
		if key in merged:
			merged[key]["qty"] = validate_qty(merged[key]["qty"] + qty)
			continue
		merged[key] = {
			"site_connection": site,
			"item_code": item_code,
			"item_name": product.item_name,
			"qty": qty,
			"uom": uom,
			"conversion_factor": uoms[uom],
			"estimated_rate": flt(product.selling_rate) * uoms[uom],
			"discount_percentage": discount,
			"company": conn.company,
			"warehouse": conn.default_warehouse,
			"price_list": conn.selling_price_list,
			"stock_qty_at_add": product.stock_qty,
			"product": product.name,
		}
	return list(merged.values())


def update_totals(txn) -> None:
	txn.total_qty = sum(flt(i.qty) for i in txn.items)
	txn.estimated_total = sum(flt(i.estimated_rate) * flt(i.qty) * (1 - flt(i.discount_percentage) / 100) for i in txn.items)
	sites = sorted({i.site_connection for i in txn.items})
	txn.sites_involved = ", ".join(sites)


@guarded
def discard_cart(transaction: str) -> None:
	txn = frappe.get_doc(TXN, transaction)
	require_transaction_access(txn, write=True)
	if txn.status != "Draft" or frappe.db.exists("Sanvidhi Invoice Batch", {"transaction": txn.name}):
		raise InvalidStateError(_("Only a draft cart that never reached checkout can be discarded. Cancel it instead."))
	frappe.delete_doc(TXN, txn.name, ignore_permissions=True)


def held_carts(pos_profile: str) -> list[dict]:
	require_profile(pos_profile)
	return frappe.get_all(TXN, filters={"pos_profile": pos_profile, "status": "Draft", "is_return": 0, "cashier": frappe.session.user},
		fields=["name", "customer_name", "total_qty", "estimated_total", "modified", "sites_involved"], order_by="modified desc", limit=20)


def cart_payload(txn) -> dict:
	"""A cart as the terminal page needs it to restore."""
	return {
		"name": txn.name,
		"status": txn.status,
		"pos_profile": txn.pos_profile,
		"terminal": txn.terminal,
		"customer": txn.customer,
		"customer_name": txn.customer_name,
		"items": [
			{k: row.get(k) for k in ("site_connection", "item_code", "item_name", "qty", "uom", "discount_percentage",
				"estimated_rate", "remote_rate", "remote_amount", "stock_qty_at_add")}
			for row in txn.items
		],
		"estimated_total": txn.estimated_total,
	}
