# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Returns. A return is a `Sanvidhi POS Transaction` with `is_return` set, against a completed sale.

Every returned line goes back to the business site that sold it and becomes a credit note against
that site's original invoice, made by ERPNext's own `make_sales_return`. The rest (draft, preview,
confirm, submit, reconcile, retry) is the same machinery as a sale.

Returnable quantity = sold quantity − quantity on every return that is not Cancelled or Failed,
so the same line cannot be returned twice, even while an earlier return is still being processed.

Discounts: the credit note copies the original invoice's rates, so item discounts and the tax treatment of the
sale are kept; today's prices and taxes play no part. The bill discount is given back in proportion to the
returned quantity (discount_service.return_shares).
"""

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from sanvidhi_pos.services import invoice_service
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError
from sanvidhi_pos.utils.idempotency import new_transaction_uuid
from sanvidhi_pos.utils.permissions import require_profile
from sanvidhi_pos.utils.validators import validate_qty

TXN = "Sanvidhi POS Transaction"
TXN_ITEM = "Sanvidhi POS Transaction Item"
COUNTING_RETURN_STATUSES = ("Return Pending", "Pending", "Processing", "Completed", "Partially Completed")


def _returned_quantities(original: str, exclude: str | None = None) -> dict[str, float]:
	"""original item row name -> quantity on returns that still count."""
	filters = {"return_against": original, "is_return": 1, "status": ["in", COUNTING_RETURN_STATUSES]}
	if exclude:
		filters["name"] = ["!=", exclude]
	out: dict[str, float] = {}
	for ret in frappe.get_all(TXN, filters=filters, pluck="name"):
		for row in frappe.get_all(TXN_ITEM, filters={"parent": ret, "parenttype": TXN}, fields=["original_item", "qty"]):
			if row.original_item:
				out[row.original_item] = out.get(row.original_item, 0) + flt(row.qty)
	return out


def returnable_lines(original: str) -> list[dict]:
	txn = frappe.get_doc(TXN, original)
	if txn.is_return:
		raise SanvidhiPOSError(_("{0} is itself a return.").format(original))
	returned = _returned_quantities(original)
	batches = {b.site_connection: b for b in invoice_service.batches_of(original)}
	lines = []
	for row in txn.items:
		batch = batches.get(row.site_connection)
		invoiced = bool(batch and batch.status == "Submitted" and row.remote_item_row)
		already = returned.get(row.name, 0)
		lines.append({
			"original_item": row.name,
			"site_connection": row.site_connection,
			"item_code": row.item_code,
			"item_name": row.item_name,
			"uom": row.uom,
			"qty": row.qty,
			"rate": row.remote_rate,
			"price_list_rate": row.remote_price_list_rate,
			"discount_type": row.discount_type,
			"discount_value": row.discount_value,
			"discount_percentage": row.discount_percentage,
			"net_rate": flt(flt(row.remote_net_amount) / flt(row.qty), 2) if row.remote_net_amount and row.qty else row.remote_rate,
			"returned_qty": already,
			"returnable_qty": max(flt(row.qty) - already, 0) if invoiced else 0,
			"remote_invoice": batch.remote_invoice if batch else None,
			"invoiced": invoiced,
		})
	return lines


def create_return(original: str, lines: list[dict]) -> "frappe.model.document.Document":
	"""Create a return transaction (status Return Pending). `lines`: [{original_item, qty}]."""
	src = frappe.get_doc(TXN, original)
	if src.is_return:
		raise SanvidhiPOSError(_("A return cannot be returned."))
	if src.status not in ("Completed", "Partially Completed"):
		raise InvalidStateError(_("Only completed sales can be returned ({0} is {1}).").format(src.name, src.status))
	profile = require_profile(src.pos_profile)
	if not profile.allow_returns:
		raise SanvidhiPOSError(_("Returns are not allowed on profile {0}.").format(profile.name))
	if isinstance(lines, str):
		lines = frappe.parse_json(lines)
	if not lines:
		raise SanvidhiPOSError(_("Select at least one item to return."))

	available = {line["original_item"]: line for line in returnable_lines(original)}
	items, seen = [], set()
	for line in lines:
		key = line.get("original_item")
		if key in seen:
			raise SanvidhiPOSError(_("Each original line can appear only once in a return."))
		seen.add(key)
		info = available.get(key)
		if not info:
			raise SanvidhiPOSError(_("Line {0} does not belong to {1}.").format(key, original))
		qty = validate_qty(line.get("qty"))
		if not info["invoiced"]:
			raise SanvidhiPOSError(_("{0} was never invoiced on its business site, so it cannot be returned.").format(info["item_code"]))
		if qty > info["returnable_qty"] + 1e-9:
			raise SanvidhiPOSError(_("At most {0} of {1} can still be returned.").format(info["returnable_qty"], info["item_code"]))
		row = frappe.get_doc(TXN_ITEM, key)
		items.append({
			"site_connection": row.site_connection,
			"item_code": row.item_code,
			"item_name": row.item_name,
			"qty": qty,
			"uom": row.uom,
			"conversion_factor": row.conversion_factor,
			# What one unit was finally sold for, after the item and the bill discount, before tax.
			"estimated_rate": flt(flt(row.remote_net_amount) / flt(row.qty), 2) if row.remote_net_amount and row.qty else row.remote_rate,
			"discount_type": row.discount_type,
			"discount_value": row.discount_value,
			"discount_percentage": row.discount_percentage,
			"discount_amount": row.discount_amount,
			"company": row.company,
			"warehouse": row.warehouse,
			"price_list": row.price_list,
			"product": row.product,
			"original_item": row.name,
		})

	ret = frappe.new_doc(TXN)
	ret.update({
		"naming_series": "SPOS-RET-.YYYY.-",
		"is_return": 1,
		"return_against": src.name,
		"status": "Return Pending",
		"pos_profile": src.pos_profile,
		"terminal": src.terminal,
		"cashier": frappe.session.user,
		"customer": src.customer,
		"posting_datetime": now_datetime(),
		"transaction_uuid": new_transaction_uuid(),
	})
	ret.set("items", items)
	ret.total_qty = sum(flt(i["qty"]) for i in items)
	ret.estimated_total = sum(flt(i["estimated_rate"]) * flt(i["qty"]) for i in items)
	ret.sites_involved = ", ".join(sorted({i["site_connection"] for i in items}))
	ret.flags.ignore_permissions = True
	ret.insert()
	return ret


def refuse_unposted(site: str, invoice: str, site_name: str) -> None:
	"""A credit note and a payment that is still on its way would each change the same balance."""
	from sanvidhi_pos.services.balance_service import waiting_to_post

	if waiting_to_post(site, invoice):
		raise InvalidStateError(_("A payment of invoice {0} is not posted to {1} yet. Finish it in Invoice Recovery before returning items.").format(invoice, site_name))


def update_original_returns(original: str) -> None:
	"""Recompute returned quantities on the sale from returns whose credit note was submitted."""
	returned: dict[str, float] = {}
	for ret in frappe.get_all(TXN, filters={"return_against": original, "is_return": 1}, pluck="name"):
		submitted_sites = set(frappe.get_all("Sanvidhi Invoice Batch", filters={"transaction": ret, "status": "Submitted"}, pluck="site_connection"))
		for row in frappe.get_all(TXN_ITEM, filters={"parent": ret, "parenttype": TXN}, fields=["original_item", "qty", "site_connection"]):
			if row.original_item and row.site_connection in submitted_sites:
				returned[row.original_item] = returned.get(row.original_item, 0) + flt(row.qty)
	any_returned, all_returned = False, True
	for row in frappe.get_all(TXN_ITEM, filters={"parent": original, "parenttype": TXN}, fields=["name", "qty"]):
		qty = returned.get(row.name, 0)
		frappe.db.set_value(TXN_ITEM, row.name, "returned_qty", qty, update_modified=False)
		any_returned = any_returned or qty > 0
		all_returned = all_returned and qty >= flt(row.qty) - 1e-9
	status = "Returned" if any_returned and all_returned else ("Partly Returned" if any_returned else "")
	frappe.db.set_value(TXN, original, "return_status", status, update_modified=False)
