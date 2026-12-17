# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""The unified cart. A cart is a `Sanvidhi POS Transaction` in status Draft.

The browser sends only what the cashier chose: (site, item code, quantity, UOM, item discount) and the bill
discount. Discount figures are worked out here (discount_service).
Everything else comes from the server: the product cache supplies the estimate shown while
shopping, and each business site prices its own invoice at checkout. Prices sent by a browser are
ignored.
"""

import json

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from sanvidhi_pos.integrations.site_registry import get_connection, profile_sites
from sanvidhi_pos.services import discount_service, scheme_service
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError, SiteUnavailableError
from sanvidhi_pos.utils.locks import guarded, transaction_guard
from sanvidhi_pos.utils.idempotency import new_transaction_uuid
from sanvidhi_pos.utils.permissions import require_profile, require_transaction_access
from sanvidhi_pos.utils.validators import MAX_CART_LINES, clean_text, validate_qty

TXN = "Sanvidhi POS Transaction"
EDITABLE_STATUSES = ("Draft",)


def save_cart(pos_profile: str, items: list[dict], customer: str | None = None, terminal: str | None = None,
	transaction: str | None = None, bill_discount: dict | None = None) -> "frappe.model.document.Document":
	"""bill_discount: {discount_type, discount_value, reason}; an empty value removes it, None keeps the cart's."""
	if not transaction:
		return _save_cart(pos_profile, items, customer, terminal, None, bill_discount)
	# An edit must not land while a checkout of this cart is being prepared on the business sites.
	with transaction_guard(transaction):
		return _save_cart(pos_profile, items, customer, terminal, transaction, bill_discount)


def _save_cart(pos_profile, items, customer, terminal, transaction, bill_discount=None):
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
	# A line the business's scheme applies to (as its site said for these very lines) takes no manual discount.
	scheme_service.refuse_manual_discounts(txn)
	if bill_discount is not None:
		set_bill_discount(txn, bill_discount)
	update_totals(txn, profile)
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
		discount_type, discount_value = discount_service.parse(raw.get("discount_type"), raw.get("discount_value"), raw.get("discount_percentage"))
		reason = clean_text(raw.get("discount_reason")) if discount_type else ""

		uoms = {u["uom"]: flt(u.get("conversion_factor")) or 1 for u in json.loads(product.uoms_json or "[]")}
		uom = clean_text(raw.get("uom")) or product.stock_uom
		if uom not in uoms:
			raise SanvidhiPOSError(_("UOM {0} is not allowed for {1}.").format(uom, item_code))

		# Equal lines merge. A rupee discount belongs to the line it was typed on, so such lines never merge.
		key = (site, item_code, uom, discount_type, discount_value, reason, len(merged) if discount_type == "Amount" else 0)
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
			"discount_type": discount_type,
			"discount_value": discount_value,
			"discount_reason": reason,
			"company": conn.company,
			"warehouse": conn.default_warehouse,
			"price_list": conn.selling_price_list,
			"stock_qty_at_add": product.stock_qty,
			"product": product.name,
		}
	lines = list(merged.values())
	for line in lines:
		line.update(discount_service.item_discount(profile, line["item_code"], line.pop("discount_type"), line.pop("discount_value"),
			line["qty"], line["estimated_rate"], line.pop("discount_reason")))
	return lines


def set_bill_discount(txn, bill_discount) -> None:
	if isinstance(bill_discount, str):
		bill_discount = json.loads(bill_discount) if bill_discount.strip() else {}
	if not isinstance(bill_discount, dict):
		raise SanvidhiPOSError(_("Invalid bill discount."))
	discount_type, value = discount_service.parse(bill_discount.get("discount_type"), bill_discount.get("discount_value"))
	txn.bill_discount_type = discount_type
	txn.bill_discount_value = value
	txn.bill_discount_reason = (clean_text(bill_discount.get("reason")) or None) if discount_type else None


def update_totals(txn, profile=None) -> None:
	"""Estimates for the cart, before tax. The business sites decide the real figures at checkout."""
	txn.total_qty = sum(flt(i.qty) for i in txn.items)
	gross = sum(flt(flt(i.estimated_rate) * flt(i.qty), 2) for i in txn.items)
	item_discounts = sum(flt(i.line_discount) for i in txn.items)
	bill = 0
	if txn.bill_discount_type and not txn.is_return:
		profile = profile or frappe.get_cached_doc("Sanvidhi POS Profile", txn.pos_profile)
		bill = float(discount_service.bill_amount(profile, txn.bill_discount_type, txn.bill_discount_value, gross - item_discounts))
	txn.item_discount_total = flt(item_discounts, 2)
	txn.bill_discount_amount = flt(bill, 2)
	txn.discount_total = flt(item_discounts + bill, 2)
	txn.estimated_total = flt(gross - item_discounts - bill, 2)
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
			{k: row.get(k) for k in ("site_connection", "item_code", "item_name", "qty", "uom", "discount_type", "discount_value",
				"discount_percentage", "discount_amount", "line_discount", "discount_reason",
				"estimated_rate", "remote_rate", "remote_amount", "stock_qty_at_add")}
			for row in txn.items
		],
		"bill_discount": {"discount_type": txn.bill_discount_type, "discount_value": txn.bill_discount_value,
			"reason": txn.bill_discount_reason} if txn.bill_discount_type else None,
		"gross_total": flt(sum(flt(flt(i.estimated_rate) * flt(i.qty), 2) for i in txn.items), 2),
		"item_discount_total": txn.item_discount_total,
		"bill_discount_amount": txn.bill_discount_amount,
		"discount_total": txn.discount_total,
		"estimated_total": txn.estimated_total,
	}
