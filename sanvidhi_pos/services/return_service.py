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

from sanvidhi_pos.integrations.site_registry import site_names_map
from sanvidhi_pos.services import invoice_service, scheme_service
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
			"is_free_item": 0,
			"schemes": scheme_service.rules_of(row.remote_pricing_rules),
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
	# Free items the business's schemes gave: returnable like any line, at the nil value they were invoiced at.
	for site, batch in batches.items():
		if batch.status != "Submitted":
			continue
		view = scheme_service.batch_view(batch, invoice_service.site_items(txn, site))
		for free in view["free_items"]:
			already = returned.get(free["name"], 0)
			lines.append({
				"is_free_item": 1,
				"schemes": [s["rule"] for s in free["schemes"]],
				"scheme_titles": [s["title"] for s in free["schemes"]],
				"original_item": free["name"],
				"site_connection": site,
				"item_code": free["item_code"],
				"item_name": free["item_name"],
				"uom": free["uom"],
				"qty": free["qty"],
				"rate": free["rate"],
				"price_list_rate": free["rate"],
				"discount_type": None,
				"discount_value": 0,
				"discount_percentage": 0,
				"net_rate": free["rate"],
				"returned_qty": already,
				"returnable_qty": max(flt(free["qty"]) - already, 0) if free["remote_item_row"] else 0,
				"remote_invoice": batch.remote_invoice,
				"invoiced": bool(free["remote_item_row"]),
			})
	return lines


def _free_for(paid: dict, lines: list[dict]) -> list[dict]:
	"""Free lines a paid line earned: those from a rule on the paid line, and bill-level free items (a rule on no paid
	line of that business), which every paid line of the business helped to earn."""
	site_paid_rules = {r for l in lines if not l["is_free_item"] and l["site_connection"] == paid["site_connection"] for r in l["schemes"]}
	out = []
	for free in lines:
		if not free["is_free_item"] or free["site_connection"] != paid["site_connection"]:
			continue
		rules = set(free["schemes"])
		if rules & set(paid["schemes"]) or not (rules & site_paid_rules):
			out.append(free)
	return out


def check_scheme_policy(original: str, lines: list[dict], wanted: dict[str, float], site_names: dict | None = None) -> None:
	"""The approved return policy for promotional schemes. Raises with the reason; never adjusts anything.

	- Free items may be returned on their own.
	- Paid items that earned free items may be returned only if the customer keeps none of those free items afterwards
	  (they come back in this return, or came back earlier). ERPNext does not reverse a scheme on a credit note.
	- A business whose invoice had a bill-level scheme discount: ERPNext's return copies that whole discount onto any
	  credit note, so only a return of everything still with the customer from that business, at once, is safe.
	"""
	names = site_names or {}
	by_key = {l["original_item"]: l for l in lines}
	left = {k: flt(l["returnable_qty"]) - flt(wanted.get(k, 0)) for k, l in by_key.items()}
	for site in sorted({by_key[k]["site_connection"] for k in wanted if k in by_key}):
		batch = frappe.get_doc("Sanvidhi Invoice Batch", invoice_service.batch_name(original, site))
		if flt(batch.scheme_discount_amount):
			site_lines = [l for l in lines if l["site_connection"] == site]
			partial = any(left[l["original_item"]] > 1e-9 for l in site_lines) or any(flt(l["returned_qty"]) for l in site_lines)
			if partial:
				label = scheme_service.bill_scheme_label(batch, invoice_service.site_items(frappe.get_doc(TXN, original), site))
				raise SanvidhiPOSError(_("{0}'s invoice {1} had a bill-level scheme discount ({2}). ERPNext would put that whole discount on any "
					"partial credit note, so the refund would be wrong. Return every item from {0} on this sale together, in one return.").format(
					names.get(site, site), batch.remote_invoice, label or _("a bill-level scheme")))
	for key, qty in wanted.items():
		paid = by_key.get(key)
		if not paid or paid["is_free_item"] or not qty:
			continue
		kept = [f for f in _free_for(paid, lines) if left[f["original_item"]] > 1e-9]
		if kept:
			raise SanvidhiPOSError(_("{0} earned free {1} from the business's scheme. Returning {0} while the customer keeps the free items is not "
				"allowed, because ERPNext does not take a scheme back on a credit note. Return the free items in the same return, or return only the free items.").format(
				paid["item_name"] or paid["item_code"],
				", ".join(f"{left[f['original_item']]:g} {f['uom'] or ''} {f['item_name'] or f['item_code']}".replace("  ", " ") for f in kept)))


def src_company(original: str, site: str) -> str | None:
	return frappe.db.get_value("Sanvidhi Invoice Batch", invoice_service.batch_name(original, site), "company")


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

	all_lines = returnable_lines(original)
	available = {line["original_item"]: line for line in all_lines}
	wanted = {}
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
		wanted[key] = qty
		if info["is_free_item"]:
			free = frappe.get_doc(invoice_service.FREE_ITEM, key)
			items.append({
				"site_connection": info["site_connection"],
				"item_code": free.item_code,
				"item_name": free.item_name,
				"qty": qty,
				"uom": free.uom,
				# Given free by the business's scheme: credited at the value it was invoiced at (normally nil).
				"estimated_rate": flt(free.rate),
				"company": src_company(original, info["site_connection"]),
				"warehouse": free.warehouse,
				"product": frappe.db.get_value("Sanvidhi Product Cache", {"site_connection": info["site_connection"], "item_code": free.item_code}, "name"),
				"remote_pricing_rules": free.pricing_rule,
				"original_item": free.name,
			})
			continue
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

	check_scheme_policy(original, all_lines, wanted, site_names_map({l["site_connection"] for l in all_lines}))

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
