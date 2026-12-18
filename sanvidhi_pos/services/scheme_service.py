# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Promotional schemes and pricing rules of the business sites.

Each business site's ERPNext is the only authority for its schemes. Nothing here decides who qualifies or what a
scheme is worth; it reads what the site says, shows it, and checks that the invoice the site saved is the one the
cashier sees.

Offers        Each site's active selling Pricing Rules (Promotional Schemes generate them), read with the
              integration user's read access to Pricing Rule and cached for a few minutes. Used for two things only:
              to say a product has an offer, and to know which next quantity to ask the site about.
Cart preview  Per site, the site's own `apply_pricing_rule` is asked about *that site's* lines only (quantities are
              never combined across businesses), with the customer mapped on that site, the site's warehouse and
              price list. Nothing is created on the site. For a line below a scheme's threshold, the site is asked
              again about the threshold quantity: only an answer the site confirms becomes "add N more".
Checkout      The draft Sales Invoice each site saves stays the authority: its free rows (is_free_item), item-level
              scheme discounts, transaction-level (bill) scheme discount, taxes and totals. invoice_service records it
              and the checks below run before the cashier can confirm and again before the invoice is submitted.

Approved rules
- A manual item discount is refused on a line where a scheme applies: ERPNext's qualifying item-level pricing rule
  replaces a manual discount, so both cannot reach the invoice.
- A manual bill discount may go with item-level schemes; both are shown separately.
- A manual bill discount is refused for a business whose invoice carries a bill-level (Transaction) scheme: ERPNext
  puts the scheme's discount back over it.
- Returns: see return_service (free goods must not be kept when the paid goods that earned them go back).
"""

import hashlib
import json
import math
from collections import OrderedDict

import frappe
from frappe import _
from frappe.utils import cint, flt, fmt_money, getdate, now_datetime, today

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.integrations.site_registry import get_connection, site_names_map
from sanvidhi_pos.utils.exceptions import RemotePermissionError, RemoteSiteError, SanvidhiPOSError

PRICING_API = "erpnext.accounts.doctype.pricing_rule.pricing_rule.apply_pricing_rule"
DOC_NAME = "new-sales-invoice-sanvidhi-pos"
RULE_FIELDS = [
	"name", "title", "promotional_scheme", "rule_description", "apply_on", "price_or_product_discount", "min_qty", "max_qty",
	"min_amt", "max_amt", "rate_or_discount", "discount_percentage", "discount_amount", "rate", "apply_discount_on", "same_item",
	"free_item", "free_qty", "free_item_rate", "is_recursive", "recurse_for", "round_free_qty", "apply_recursion_over",
	"valid_from", "valid_upto", "company", "warehouse", "applicable_for", "customer", "customer_group", "territory", "priority",
	"coupon_code_based", "mixed_conditions", "apply_rule_on_other", "for_price_list",
]
CHILD_TABLES = (("Pricing Rule Item Code", "item_code"), ("Pricing Rule Item Group", "item_group"), ("Pricing Rule Brand", "brand"))
RULES_TTL = 300  # seconds an answer about a site's rules is reused
FAILED_RULES_TTL = 60
PREVIEW_TTL = 600
BILL_RULES_TTL = 7 * 24 * 3600


# ------------------------------------------------------------------------------------------------ helpers


def rules_of(value) -> list[str]:
	"""Pricing rule names from an invoice row's `pricing_rules` (JSON list, or comma separated)."""
	if not value:
		return []
	if isinstance(value, (list, tuple)):
		return [str(v) for v in value if v]
	text = str(value).strip()
	if text.startswith("["):
		try:
			return [str(v) for v in json.loads(text) if v]
		except ValueError:
			return []
	return [v.strip() for v in text.split(",") if v.strip()]


def _money(value, currency=None) -> str:
	return fmt_money(flt(value), currency=currency)


def title_of(rule: dict | None, name: str) -> str:
	if not rule:
		return name
	return rule.get("title") or rule.get("promotional_scheme") or name


def describe(rule: dict | None, currency=None, item_names: dict | None = None) -> str:
	"""What a rule gives, in words, from the site's own rule. Empty when the rule is not known here."""
	if not rule:
		return ""
	names = item_names or {}
	qty = flt(rule.get("min_qty"))
	if rule.get("price_or_product_discount") == "Product":
		free_qty = flt(rule.get("free_qty")) or 1
		what = _("free") if rule.get("same_item") or not rule.get("free_item") else _("{0} free").format(names.get(rule["free_item"], rule["free_item"]))
		if rule.get("apply_on") == "Transaction":
			text = _("{0:g} {1} with the bill").format(free_qty, what)
		elif qty:
			text = _("Buy {0:g}, get {1:g} {2}").format(qty, free_qty, what)
		else:
			text = _("{0:g} {1}").format(free_qty, what)
		if cint(rule.get("is_recursive")) and rule.get("apply_on") != "Transaction":
			text += _(", for every {0:g}").format(flt(rule.get("recurse_for")) or qty or 1)
	else:
		kind = rule.get("rate_or_discount")
		on_bill = rule.get("apply_on") == "Transaction"
		if kind == "Discount Percentage":
			text = _("{0:g}% off the bill").format(flt(rule.get("discount_percentage"))) if on_bill else _("{0:g}% off").format(flt(rule.get("discount_percentage")))
		elif kind == "Discount Amount":
			text = _("{0} off the bill").format(_money(rule.get("discount_amount"), currency)) if on_bill else _("{0} off each").format(_money(rule.get("discount_amount"), currency))
		elif kind == "Rate":
			text = _("Special price {0}").format(_money(rule.get("rate"), currency))
		else:
			text = _("Offer")
		if qty:
			text += _(" from {0:g} units").format(qty)
	if flt(rule.get("min_amt")):
		text += _(" on {0} or more").format(_money(rule.get("min_amt"), currency))
	return text


# ------------------------------------------------------------------------------------------------ site rules


def _rules_key(conn) -> str:
	return f"sanvidhi_pos:scheme_rules:{conn.name}:{conn.modified}"


def site_rules(conn, refresh: bool = False, fetch: bool = True) -> dict:
	"""{ok, rules: {name: rule}, groups: {item group: parent}, fetched_at, error} for one site."""
	key = _rules_key(conn)
	cached = frappe.cache.get_value(key)
	if cached and not refresh:
		return cached
	if not fetch:
		return cached or {"ok": False, "rules": {}, "groups": {}, "fetched_at": None, "error": None}

	client = SiteClient(conn)
	ttl = RULES_TTL
	try:
		rows = client.get_all_pages("Pricing Rule", fields=RULE_FIELDS, filters=[["disable", "=", 0], ["selling", "=", 1]],
			page_size=200, max_rows=2000, operation="Scheme Rules")
		children: dict[str, dict] = {}
		for doctype, field in CHILD_TABLES:
			for r in client.get_all_pages(doctype, fields=["parent", field, "uom"], parent="Pricing Rule", page_size=500,
					max_rows=20000, operation="Scheme Rules"):
				children.setdefault(r.get("parent"), {}).setdefault(field + "s", []).append({"value": r.get(field), "uom": r.get("uom")})
		try:
			groups = {g["name"]: g.get("parent_item_group") for g in client.get_all_pages(
				"Item Group", fields=["name", "parent_item_group"], page_size=500, max_rows=20000, operation="Scheme Rules")}
		except RemoteSiteError:
			groups = {}  # without the tree, only a rule on the item's own group is recognised
		current = getdate(today())
		rules = {}
		for r in rows:
			if r.get("company") and r["company"] != conn.company:
				continue
			if r.get("valid_upto") and getdate(r["valid_upto"]) < current:
				continue
			if r.get("valid_from") and getdate(r["valid_from"]) > current:
				continue
			if r.get("for_price_list") and r["for_price_list"] != conn.selling_price_list:
				continue
			r.update(children.get(r["name"], {}))
			rules[r["name"]] = r
		value = {"ok": True, "rules": rules, "groups": groups, "fetched_at": str(now_datetime()), "error": None}
	except RemotePermissionError:
		ttl = FAILED_RULES_TTL
		value = {"ok": False, "rules": {}, "groups": {}, "fetched_at": None,
			"error": _("{0} does not let the POS read its Pricing Rules, so offers cannot be shown. The site still applies its schemes at checkout.").format(conn.site_name)}
	except RemoteSiteError as e:
		ttl = FAILED_RULES_TTL
		value = {"ok": False, "rules": {}, "groups": {}, "fetched_at": None,
			"error": _("Offers from {0} are unavailable right now: {1}").format(conn.site_name, e)}
	frappe.cache.set_value(key, value, expires_in_sec=ttl)
	return value


def _ancestors(group: str | None, groups: dict) -> list[str]:
	out, seen = [], set()
	while group and group not in seen and len(out) < 50:
		out.append(group)
		seen.add(group)
		group = groups.get(group)
	return out


def item_rules(rules: dict, groups: dict, item_code: str, item_group: str | None = None, brand: str | None = None) -> list[dict]:
	"""Item-level rules naming this item, one of its groups or its brand. Coupon and mixed-condition rules are left out:
	they depend on more than the item, and the site decides them at checkout anyway."""
	parents = set(_ancestors(item_group, groups))
	out = []
	for rule in rules.values():
		if rule.get("coupon_code_based") or rule.get("mixed_conditions") or rule.get("apply_rule_on_other"):
			continue
		apply_on = rule.get("apply_on")
		if apply_on == "Item Code":
			hit = any(c["value"] == item_code for c in rule.get("item_codes") or [])
		elif apply_on == "Item Group":
			hit = any(c["value"] in parents for c in rule.get("item_groups") or [])
		elif apply_on == "Brand":
			hit = bool(brand) and any(c["value"] == brand for c in rule.get("brands") or [])
		else:
			hit = False
		if hit:
			out.append(rule)
	return out


def bill_rules(rules: dict) -> list[dict]:
	return [r for r in rules.values() if r.get("apply_on") == "Transaction" and not r.get("coupon_code_based")]


def offer_view(rule: dict, currency=None) -> dict:
	return {"rule": rule["name"], "title": title_of(rule, rule["name"]), "text": describe(rule, currency),
		"description": rule.get("rule_description") or "", "restricted": bool(rule.get("applicable_for")),
		"kind": rule.get("price_or_product_discount")}


def offers_for_products(rows: list[dict]) -> None:
	"""Adds `offers` and `offers_status` to product search rows. Read-only; cached per site."""
	by_site: dict[str, list] = {}
	for r in rows:
		by_site.setdefault(r.get("site_connection"), []).append(r)
	for site, items in by_site.items():
		try:
			conn = get_connection(site, purpose="products")
			value = site_rules(conn)
		except (SanvidhiPOSError, RemoteSiteError):
			value = {"ok": False, "rules": {}, "groups": {}}
		for r in items:
			if not value.get("ok"):
				r["offers"], r["offers_status"] = [], "unavailable"
				continue
			found = item_rules(value["rules"], value.get("groups") or {}, r.get("item_code"), r.get("item_group"), r.get("brand"))
			r["offers"] = [offer_view(rule, r.get("currency")) for rule in found]
			r["offers_status"] = "ok"


# ------------------------------------------------------------------------------------------------ cart preview


def signature(txn) -> str:
	"""What decides the schemes: customer and each line's site, item, UOM and quantity. Not the discounts."""
	data = [txn.customer or ""] + sorted([r.site_connection, r.item_code, r.uom or "", flt(r.qty, 6)] for r in txn.items)
	return hashlib.sha256(json.dumps(data, default=str).encode()).hexdigest()[:32]


def _preview_key(txn) -> str:
	return f"sanvidhi_pos:scheme_preview:{txn.name}:{txn.creation}"


def cached_preview(txn) -> dict | None:
	"""The last preview of this cart, only if it was made for exactly these lines and this customer."""
	if not txn.name or txn.is_new():
		return None
	value = frappe.cache.get_value(_preview_key(txn))
	return value if value and value.get("signature") == signature(txn) else None


def preview(txn, refresh: bool = False) -> dict:
	"""Schemes for the cart, per business. Never final: the saved draft invoice is checked at checkout."""
	sig = signature(txn)
	key = _preview_key(txn)
	if not refresh:
		cached = frappe.cache.get_value(key)
		if cached and cached.get("signature") == sig:
			return cached
	groups: "OrderedDict[str, list]" = OrderedDict()
	for row in txn.items:
		groups.setdefault(row.site_connection, []).append(row)
	names = site_names_map(set(groups))
	sites = [_preview_site(txn, site, rows, names.get(site, site), refresh) for site, rows in groups.items()]
	result = {"transaction": txn.name, "signature": sig, "refreshed_at": str(now_datetime()), "sites": sites,
		"lines": [line for s in sites for line in s.pop("lines")],
		"verified": all(s["status"] == "ok" for s in sites)}
	frappe.cache.set_value(key, result, expires_in_sec=PREVIEW_TTL)
	return result


def _pricing_item(conn, row, n: int, qty=None) -> dict:
	qty = flt(qty if qty is not None else row.qty)
	factor = flt(row.conversion_factor) or 1
	return {
		"doctype": "Sales Invoice Item", "name": f"sanvidhi-pos-row-{n}", "child_docname": f"sanvidhi-pos-row-{n}",
		"parenttype": "Sales Invoice", "parent": DOC_NAME, "item_code": row.item_code, "qty": qty, "stock_qty": qty * factor,
		"uom": row.uom, "conversion_factor": factor, "warehouse": conn.default_warehouse,
		# The cart's estimate of the site's price list rate: ERPNext needs it for amount thresholds and to express a
		# percentage as an amount. It decides nothing that reaches the invoice; the invoice is priced by the site.
		"price_list_rate": flt(row.estimated_rate), "is_free_item": 0,
	}


def _ask_site(client, conn, customer: str, items: list[dict]) -> list[dict]:
	args = {"items": items, "customer": customer, "company": conn.company, "price_list": conn.selling_price_list,
		"currency": conn.currency, "conversion_rate": 1, "plc_conversion_rate": 1, "transaction_date": today(),
		"doctype": "Sales Invoice", "name": DOC_NAME, "transaction_type": "selling"}
	# Recursive (buy X, get Y for every X) rules read the whole invoice, so it is sent too; it is never saved.
	doc = {"doctype": "Sales Invoice", "name": DOC_NAME, "company": conn.company, "customer": customer, "currency": conn.currency,
		"selling_price_list": conn.selling_price_list, "posting_date": today(), "set_warehouse": conn.default_warehouse,
		"items": [{k: i[k] for k in ("doctype", "name", "item_code", "qty", "stock_qty", "uom", "conversion_factor", "warehouse",
			"price_list_rate", "is_free_item")} for i in items]}
	answers = client.call(PRICING_API, operation="Scheme Preview", args=json.dumps(args, default=str), doc=json.dumps(doc, default=str))
	if not isinstance(answers, list) or len(answers) != len(items):
		raise SanvidhiPOSError(_("{0} answered the scheme check in an unexpected form.").format(conn.site_name))
	return [a if isinstance(a, dict) else {} for a in answers]


def _benefit(answer: dict, rules: dict, currency, item_names: dict) -> dict:
	applied = rules_of(answer.get("pricing_rules"))
	free = [{"item_code": f.get("item_code"), "item_name": f.get("item_name") or item_names.get(f.get("item_code")) or f.get("item_code"),
		"qty": flt(f.get("qty")), "uom": f.get("uom"), "rule": f.get("pricing_rules")} for f in answer.get("free_item_data") or [] if flt(f.get("qty"))]
	return {
		"rules": applied,
		"schemes": [{"rule": r, "title": title_of(rules.get(r), r), "text": describe(rules.get(r), currency, item_names)} for r in applied],
		"kind": answer.get("price_or_product_discount") if applied else None,
		"discount_percentage": flt(answer.get("discount_percentage")) if applied else 0,
		"discount_per_unit": flt(answer.get("discount_amount")) if applied else 0,
		"special_rate": flt(answer.get("price_list_rate")) if applied and answer.get("price_list_rate") not in (None, "") else None,
		"free": free,
	}


def _next_quantity(rule: dict, stock_qty: float) -> float | None:
	"""The next quantity (stock UOM) at which this rule would give more, or None when the site's rule has no such step."""
	if any(c.get("uom") for key in ("item_codes", "item_groups", "brands") for c in rule.get(key) or []):
		return None  # thresholds in another unit of measure: left to the site at checkout
	min_qty = flt(rule.get("min_qty"))
	if rule.get("price_or_product_discount") == "Product" and cint(rule.get("is_recursive")):
		step = flt(rule.get("recurse_for"))
		if not step or not cint(rule.get("round_free_qty")):
			return None  # fractional free quantities: no whole step to suggest
		base = flt(rule.get("apply_recursion_over"))
		if stock_qty < max(min_qty, base + step):
			target = max(min_qty, base + step)
		else:
			target = base + (math.floor((stock_qty - base) / step + 1e-9) + 1) * step
	elif min_qty and stock_qty < min_qty:
		target = min_qty
	else:
		return None
	if flt(rule.get("max_qty")) and target > flt(rule["max_qty"]):
		return None
	return target


def _preview_site(txn, site: str, rows: list, site_name: str, refresh: bool) -> dict:
	from sanvidhi_pos.services.customer_service import resolve_remote_customer

	out = {"site_connection": site, "site_name": site_name, "status": "ok", "message": None, "lines": [], "bill_offers": [],
		"rules_status": "unknown", "rules_error": None, "bill_discount_conflict": None}
	try:
		conn = get_connection(site, purpose="invoice")
		customer = resolve_remote_customer(txn.customer, conn)
	except SanvidhiPOSError as e:
		out.update(status="unavailable", message=str(e))
		return out
	rules_value = site_rules(conn, refresh=refresh)
	rules = rules_value.get("rules") or {}
	out["rules_status"] = "ok" if rules_value.get("ok") else "unavailable"
	out["rules_error"] = rules_value.get("error")
	currency = conn.currency
	products = {p.name: p for p in frappe.get_all("Sanvidhi Product Cache", filters={"name": ["in", [r.product for r in rows if r.product]]},
		fields=["name", "item_group", "brand"])}
	item_names = {r.item_code: r.item_name for r in rows}
	client = SiteClient(conn, transaction=txn.name)
	try:
		answers = _ask_site(client, conn, customer, [_pricing_item(conn, row, n) for n, row in enumerate(rows)])
	except (RemoteSiteError, SanvidhiPOSError) as e:
		out.update(status="unavailable", message=_("{0} could not check its schemes: {1}").format(site_name, e))
		return out

	lines = []
	asks = []  # (line, row, rule candidates, quantity to ask about)
	for row, answer in zip(rows, answers):
		benefit = _benefit(answer, rules, currency, item_names)
		line = {"site_connection": site, "site_name": site_name, "item_code": row.item_code, "uom": row.uom, "qty": flt(row.qty),
			**benefit, "hint": None, "manual_discount_blocked": bool(benefit["rules"]), "conflict": None}
		if benefit["rules"] and row.discount_type:
			line["conflict"] = manual_discount_message(site_name, row.item_name or row.item_code, line["schemes"])
		lines.append(line)
		product = products.get(row.product) or {}
		factor = flt(row.conversion_factor) or 1
		candidates = {}
		for rule in item_rules(rules, rules_value.get("groups") or {}, row.item_code, product.get("item_group"), product.get("brand")):
			target = _next_quantity(rule, flt(row.qty) * factor)
			if target is not None:
				candidates[rule["name"]] = target
		if candidates:
			target = min(candidates.values())
			qty = math.ceil(target / factor - 1e-9)
			if qty > flt(row.qty):
				asks.append((line, row, set(candidates), qty))
	if asks:
		try:
			whatif = _ask_site(client, conn, customer, [_pricing_item(conn, row, n, qty) for n, (_line, row, _c, qty) in enumerate(asks)])
		except (RemoteSiteError, SanvidhiPOSError):
			whatif = []  # no confirmed hint: say nothing rather than guess
		for (line, row, names, qty), answer in zip(asks, whatif):
			more = _benefit(answer, rules, currency, item_names)
			hit = [r for r in more["rules"] if r in names]
			if not hit:
				continue
			now_free = sum(f["qty"] for f in line["free"])
			new_free = sum(f["qty"] for f in more["free"])
			add = flt(qty - flt(row.qty), 6)
			if new_free > now_free:
				gained = new_free - now_free
				other = [f for f in more["free"] if f["item_code"] != row.item_code]
				text = _("Add {0:g} more to get {1:g} {2} free").format(add, gained, other[0]["item_name"] if other else "")
			elif more["discount_per_unit"] > line["discount_per_unit"] or more["discount_percentage"] > line["discount_percentage"]:
				text = _("Add {0:g} more for {1}").format(add, describe(rules.get(hit[0]), currency, item_names) or title_of(rules.get(hit[0]), hit[0]))
			else:
				continue
			line["hint"] = {"add_qty": add, "at_qty": qty, "uom": row.uom, "rule": hit[0], "title": title_of(rules.get(hit[0]), hit[0]),
				"text": " ".join(text.split())}
	out["lines"] = lines
	out["bill_offers"] = [offer_view(r, currency) for r in bill_rules(rules)]
	if out["bill_offers"] and txn.bill_discount_type:
		out["bill_discount_conflict"] = _("{0} has a bill-level scheme ({1}). If it applies at checkout, the manual bill discount cannot be added on {0}.").format(
			site_name, ", ".join(o["title"] for o in out["bill_offers"]))
	return out


def manual_discount_message(site_name: str, item: str, schemes: list[dict]) -> str:
	return _("{0} gets {1} from {2}. A manual discount cannot be added to this line: the business's pricing rule replaces it. Remove the manual discount to keep the scheme.").format(
		item, ", ".join(f"'{s['title']}'" for s in schemes) or _("a pricing rule"), site_name)


def refuse_manual_discounts(txn) -> None:
	"""Refuse a manual item discount on a line the latest preview of this very cart showed a scheme on."""
	value = cached_preview(txn)
	if not value:
		return  # not previewed for these lines: the checkout check decides
	by_line = {(l["site_connection"], l["item_code"], l["uom"]): l for l in value.get("lines") or []}
	for row in txn.items:
		line = by_line.get((row.site_connection, row.item_code, row.uom))
		if row.discount_type and line and line.get("rules"):
			raise SanvidhiPOSError(manual_discount_message(line["site_name"], row.item_name or row.item_code, line["schemes"]))


# ------------------------------------------------------------------------------------------------ the saved invoice


def is_free(item: dict) -> bool:
	return bool(cint(item.get("is_free_item")))


def transaction_rules(summary: dict) -> list[str]:
	"""Rules ERPNext applied to the whole invoice (Pricing Rule Detail rows without an item)."""
	return [r.get("pricing_rule") for r in summary.get("pricing_rules") or [] if r.get("pricing_rule") and not r.get("item_code") and not r.get("child_docname")]


def remember_bill_rules(batch, names: list[str]) -> None:
	"""The names of the bill-level rules on a draft, for the checkout review (display only)."""
	if batch.name:
		frappe.cache.set_value(_bill_rules_key(batch), list(names), expires_in_sec=BILL_RULES_TTL)


def _bill_rules_key(batch) -> str:
	return f"sanvidhi_pos:bill_rules:{batch.name}:{batch.creation}"


def remembered_bill_rules(batch) -> list[str]:
	return frappe.cache.get_value(_bill_rules_key(batch)) or []


def bill_scheme_rules(batch, rows) -> list[str]:
	"""Bill-level schemes on a batch's invoice: a bill scheme discount, or free goods from a rule no paid line carries."""
	paid_rules = {r for row in rows for r in rules_of(row.remote_pricing_rules)}
	names = [n for f in batch.get("free_items") or [] for n in rules_of(f.pricing_rule) if n not in paid_rules]
	names += [r for r in remembered_bill_rules(batch) if r not in names]
	return list(OrderedDict.fromkeys(names))


def bill_scheme_label(batch, rows) -> str:
	"""The bill-level schemes on a batch, by title, for messages and the review. Empty when there is none."""
	names = bill_scheme_rules(batch, rows)
	if not names:
		return _("a bill-level scheme") if flt(batch.scheme_discount_amount) else ""
	titles = rule_titles(batch.site_connection, names)
	return ", ".join(f"'{titles.get(n, n)}'" for n in names)


def batch_view(batch, rows) -> dict:
	"""Schemes on one business's invoice, as the invoice records them, for the review, receipt and history.
	On a credit note the free items given back are its own lines, so they are not listed again."""
	free = [] if batch.batch_type == "Return" else list(batch.get("free_items") or [])
	names = sorted({n for r in rows for n in rules_of(r.remote_pricing_rules)} | {n for f in free for n in rules_of(f.pricing_rule)}
		| set(bill_scheme_rules(batch, rows)))
	titles = rule_titles(batch.site_connection, names) if names else {}
	line_schemes, line_discount = {}, {}
	for r in rows:
		applied = rules_of(r.remote_pricing_rules)
		if not applied:
			continue
		line_schemes[r.name] = [{"rule": n, "title": titles.get(n, n)} for n in applied]
		if not r.discount_type and r.remote_price_list_rate is not None and r.remote_amount is not None:
			line_discount[r.name] = flt(flt(r.remote_price_list_rate) * flt(r.qty) - flt(r.remote_amount), 2)
	return {
		"line_schemes": line_schemes,
		"line_scheme_discount": line_discount,
		"free_items": [{"item_code": f.item_code, "item_name": f.item_name or f.item_code, "qty": flt(f.qty), "uom": f.uom,
			"warehouse": f.warehouse, "rate": flt(f.rate), "amount": flt(f.amount), "remote_item_row": f.remote_item_row, "name": f.name,
			"schemes": [{"rule": n, "title": titles.get(n, n)} for n in rules_of(f.pricing_rule)]} for f in free],
		"bill_schemes": [{"rule": n, "title": titles.get(n, n)} for n in bill_scheme_rules(batch, rows)],
	}


def check_warehouses(conn, summary: dict) -> None:
	"""With stock updated by the invoice, every row (paid and free) must take stock from the counter's warehouse."""
	if not conn.update_stock:
		return
	wrong = [i for i in summary.get("items") or [] if (i.get("warehouse") or "") != conn.default_warehouse]
	if wrong:
		first = wrong[0]
		raise SanvidhiPOSError(_("{0} put {1} in warehouse {2} instead of {3}, so stock would leave the wrong warehouse. The checkout is blocked; "
			"check the warehouse of the item and of the scheme on {0}.").format(
			conn.site_name, ", ".join(f"{i.get('item_code')}{' (' + _('free') + ')' if is_free(i) else ''}" for i in wrong),
			first.get("warehouse") or _("no warehouse"), conn.default_warehouse))


def free_signature(rows) -> list[tuple]:
	"""Free goods of an invoice, to compare what the cashier confirmed with what is submitted."""
	out = []
	for r in rows or []:  # invoice rows (dicts with is_free_item) or the batch's Free Item rows
		if isinstance(r, dict) and "is_free_item" in r and not is_free(r):
			continue
		rule = ",".join(sorted(rules_of(r.get("pricing_rule") or r.get("pricing_rules"))))
		out.append((r.get("item_code") or "", flt(r.get("qty"), 6), r.get("uom") or "", rule))
	return sorted(out)


def describe_free(signature_rows: list[tuple]) -> str:
	return ", ".join(f"{qty:g} {uom} {code}".replace("  ", " ") for code, qty, uom, _rule in signature_rows) or _("none")


def rule_titles(site: str, names: list[str]) -> dict:
	"""Titles of rules: from the site's rules (read once and cached for a few minutes), else from what the Discount Log
	recorded when a sale with the rule was confirmed, else the rule's name. Never raises."""
	if not names:
		return {}
	try:
		conn = frappe.get_cached_doc("Sanvidhi Site Connection", site)
		rules = (site_rules(conn) or {}).get("rules") or {}
	except Exception:
		rules = {}  # a title is only a label: never let it stop a checkout or a receipt
	out = {}
	for n in names:
		if n in rules:
			out[n] = title_of(rules[n], n)
			continue
		logged = frappe.get_all("Sanvidhi POS Discount Log", filters={"site_connection": site, "discount_scope": "Scheme", "pricing_rule": n},
			pluck="reason", order_by="creation desc", limit=1)
		out[n] = (logged[0] if logged else None) or n
	return out


def rule_scheme(site: str, name: str) -> str | None:
	try:
		conn = frappe.get_cached_doc("Sanvidhi Site Connection", site)
		return ((site_rules(conn) or {}).get("rules") or {}).get(name, {}).get("promotional_scheme")
	except Exception:
		return None
