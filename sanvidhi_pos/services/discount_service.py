# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Item and bill discounts.

A cashier applies them directly, inside the limits an administrator set on the POS profile (allow_discount,
max_discount_percentage). No approval step exists. The server decides every figure; the browser only says what
the cashier chose (type, value, reason).

Item discount   Percentage: sent as the item's `discount_percentage`.
                Amount (rupees off the whole line): sent as the item's `discount_amount`, which ERPNext reads per
                unit. The line amount is spread over the quantity and rounded *down* to the paisa, so the discount
                never exceeds what the cashier typed; the cart shows the exact amount that will apply.
Bill discount   Applied after item discounts and before GST: ERPNext's `discount_amount` with
                `apply_discount_on = "Net Total"`. Across businesses it is shared in proportion to each business's
                net total after item discounts, as its own site calculated it, with the allocation service
                (largest remainder, deterministic ties, never above a business's amount). A percentage becomes one
                amount first, so the shares always add up to it exactly.
Verification    After each site prices its draft, what it applied is compared with what the POS asked for. A
                difference larger than half a paisa (the sites store currency to two decimals) blocks the checkout
                with the reason; nothing is adjusted silently.
Returns         ERPNext's own return copies the whole bill discount even onto a partial return. The POS sets the
                credit note's discount to the returned lines' share of what the site distributed to them, and the
                last return of a line takes what is left, so the returns never give back more than was discounted.
"""

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from sanvidhi_pos.services.allocation_service import share
from sanvidhi_pos.utils.exceptions import SanvidhiPOSError
from sanvidhi_pos.utils.validators import clean_text, validate_percentage

TYPES = ("Percentage", "Amount")
TOLERANCE = 0.005  # half a paisa: business sites keep currency amounts to two decimals
PAISA = Decimal("0.01")
LOG = "Sanvidhi POS Discount Log"
TXN_ITEM = "Sanvidhi POS Transaction Item"
NO_ITEM_DISCOUNT = {"discount_type": None, "discount_value": 0, "discount_percentage": 0, "discount_amount": 0,
	"line_discount": 0, "discount_reason": None}


def _dec(value) -> Decimal:
	try:
		number = Decimal(str(value if value not in (None, "") else 0))
	except (InvalidOperation, ValueError, TypeError):
		raise SanvidhiPOSError(_("Discount must be a number."))
	if not number.is_finite():
		raise SanvidhiPOSError(_("Discount must be a number."))
	return number


def _money(value) -> Decimal:
	return _dec(value).quantize(PAISA, rounding=ROUND_HALF_UP)


def limit_of(profile) -> float:
	return flt(profile.max_discount_percentage) if profile.allow_discount else 0.0


def parse(discount_type, value, legacy_percentage=None):
	"""(type, value) as entered, or (None, 0) for no discount. An old cart line sends only `discount_percentage`."""
	if not discount_type and legacy_percentage not in (None, "", 0, "0"):
		discount_type, value = "Percentage", legacy_percentage
	number = _dec(value)
	if number < 0:
		raise SanvidhiPOSError(_("A discount cannot be negative."))
	if not number:
		return None, 0.0
	if discount_type not in TYPES:
		raise SanvidhiPOSError(_("Choose a percentage or an amount for the discount."))
	return discount_type, float(number)


def _require_allowed(profile) -> None:
	if not profile.allow_discount:
		raise SanvidhiPOSError(_("Discounts are not allowed on profile {0}.").format(profile.name))


def item_discount(profile, item_code: str, discount_type, value, qty, rate, reason=None) -> dict:
	"""The figures of one cart line's discount, from its estimated price. Raises if it is not allowed."""
	discount_type, value = parse(discount_type, value)
	if not discount_type:
		return dict(NO_ITEM_DISCOUNT)
	_require_allowed(profile)
	limit = limit_of(profile)
	line_value = _money(_dec(rate) * _dec(qty))
	out = dict(NO_ITEM_DISCOUNT, discount_type=discount_type, discount_value=value,
		discount_reason=clean_text(reason, 140) or None)
	if discount_type == "Percentage":
		pct = validate_percentage(value, maximum=limit)
		out.update(discount_percentage=pct, line_discount=float(_money(line_value * _dec(pct) / 100)))
		return out
	if line_value <= 0:
		raise SanvidhiPOSError(_("{0} has no price yet, so an amount cannot be taken off it.").format(item_code))
	if _dec(value) > line_value:
		raise SanvidhiPOSError(_("A discount of {0} on {1} is more than the line value {2}.").format(value, item_code, line_value))
	per_unit = (_dec(value) / _dec(qty)).quantize(PAISA, rounding=ROUND_DOWN)
	if per_unit <= 0:
		raise SanvidhiPOSError(_("A discount of {0} is too small to spread over {1} units of {2}.").format(value, qty, item_code))
	line = _money(per_unit * _dec(qty))
	if line * 100 > line_value * _dec(limit) + PAISA / 100:
		raise SanvidhiPOSError(_("A discount of {0} on {1} is {2}% of the line; profile {3} allows at most {4}%.").format(
			line, item_code, (line * 100 / line_value).quantize(PAISA), profile.name, limit))
	out.update(discount_amount=float(per_unit), line_discount=float(line))
	return out


def bill_amount(profile, discount_type, value, eligible) -> Decimal:
	"""The whole-bill discount, in currency, for a bill worth `eligible` after item discounts."""
	discount_type, value = parse(discount_type, value)
	if not discount_type:
		return Decimal(0)
	_require_allowed(profile)
	limit = limit_of(profile)
	eligible = _money(eligible)
	if discount_type == "Percentage":
		pct = validate_percentage(value, maximum=limit)
		return _money(eligible * _dec(pct) / 100)
	amount = _money(value)
	if amount > eligible:
		raise SanvidhiPOSError(_("A bill discount of {0} is more than the bill after item discounts, {1}.").format(amount, eligible))
	if eligible and amount * 100 > eligible * _dec(limit) + PAISA / 100:
		raise SanvidhiPOSError(_("A bill discount of {0} is {1}% of the bill; profile {2} allows at most {3}%.").format(
			amount, (amount * 100 / eligible).quantize(PAISA), profile.name, limit))
	return amount


def allocate_bill(amount, eligible: dict) -> dict:
	"""{site: share}. In proportion to each site's eligible amount, largest remainder, never above it; sums to `amount`."""
	total = int(_money(amount) / PAISA)
	units = {site: max(int(_money(v) / PAISA), 0) for site, v in sorted(eligible.items())}
	if total > sum(units.values()):
		raise SanvidhiPOSError(_("The bill discount is more than the bill after item discounts."))
	got = share(total, units, units)
	if sum(got.values()) != total or any(got[k] > units[k] for k in got):
		raise SanvidhiPOSError(_("The bill discount could not be shared exactly. Nothing was changed."))
	return {site: Decimal(v) * PAISA for site, v in got.items()}


# ------------------------------------------------------------------------- what the site applied


def _pricing_rules(item: dict) -> list:
	rules = item.get("pricing_rules")
	if not rules:
		return []
	if isinstance(rules, str):
		try:
			rules = frappe.parse_json(rules)
		except Exception:
			return [rules]
	return [r for r in (rules or []) if r]


def verify_sale(site_name: str, rows: list, remote_items: list[dict], remote_bill: float, expected_bill,
	scheme_bill=0, site: str | None = None) -> None:
	"""Raise if the site did not apply exactly the discounts the POS asked for.

	scheme_bill: the bill discount of a bill-level scheme ERPNext applied (never set by the POS); the invoice's bill
	discount must be the cashier's share plus that.
	"""
	from sanvidhi_pos.services import scheme_service

	by_name = {i.get("name"): i for i in remote_items}
	problems = []
	for row in rows:
		item = by_name.get(row.remote_item_row)
		if not item:
			problems.append(_("{0}: the line is missing from the site's invoice").format(row.item_code))
			continue
		if row.discount_type and _pricing_rules(item):
			names = _pricing_rules(item)
			titles = scheme_service.rule_titles(site, names) if site else {}
			problems.append(_("{0}: the business's pricing rule {1} applies to this item and replaces a manual discount; remove the POS discount on it to keep the scheme").format(
				row.item_name or row.item_code, ", ".join(f"'{titles.get(n, n)}'" for n in names)))
			continue
		if row.discount_type == "Percentage" and abs(flt(item.get("discount_percentage")) - flt(row.discount_percentage)) > 0.0005:
			problems.append(_("{0}: asked {1}%, site applied {2}%").format(row.item_code, flt(row.discount_percentage), flt(item.get("discount_percentage"))))
		if row.discount_type == "Amount" and abs(flt(item.get("discount_amount")) - flt(row.discount_amount)) > TOLERANCE:
			problems.append(_("{0}: asked {1} off each unit, site applied {2}").format(row.item_code, flt(row.discount_amount), flt(item.get("discount_amount"))))
		if flt(item.get("rate")) < 0:
			problems.append(_("{0}: the discount is more than the site's price {1}").format(row.item_code, flt(item.get("price_list_rate"))))
	if abs(flt(remote_bill) - flt(expected_bill) - flt(scheme_bill)) > TOLERANCE:
		if flt(scheme_bill):
			problems.append(_("bill discount: the bill-level scheme gave {0} when reviewed, the site now applies {1}").format(
				flt(scheme_bill), flt(remote_bill) - flt(expected_bill)))
		else:
			problems.append(_("bill discount: asked {0}, site applied {1}").format(flt(expected_bill), flt(remote_bill)))
	if problems:
		raise SanvidhiPOSError(_("{0} calculated the discounts differently, so this checkout is blocked: {1}.").format(site_name, "; ".join(problems)))


def bill_fields(amount) -> dict:
	return {"apply_discount_on": "Net Total", "additional_discount_percentage": 0, "discount_amount": float(_money(amount))}


# ------------------------------------------------------------------------- returns


def return_shares(return_rows: list) -> dict:
	"""{return row name or idx: bill discount share} for the lines of one return on one site."""
	out = {}
	for row in return_rows:
		original = frappe.db.get_value(TXN_ITEM, row.original_item, ["qty", "remote_bill_discount"], as_dict=True) if row.original_item else None
		if not original or not flt(original.remote_bill_discount):
			out[row.name or row.idx] = Decimal(0)
			continue
		given = _money(abs(flt(original.remote_bill_discount)))
		before_qty, before_share = _returned_before(row)
		left = max(given - before_share, Decimal(0))
		if flt(before_qty) + flt(row.qty) >= flt(original.qty) - 1e-9:
			out[row.name or row.idx] = left
		else:
			out[row.name or row.idx] = min(_money(given * _dec(row.qty) / _dec(original.qty)), left)
	return out


def _returned_before(row):
	"""Quantity and bill discount already given back for this original line by submitted credit notes."""
	rows = frappe.db.sql(
		"""select ri.qty, ri.remote_bill_discount from `tabSanvidhi POS Transaction Item` ri
		join `tabSanvidhi POS Transaction` r on r.name = ri.parent
		join `tabSanvidhi Invoice Batch` b on b.transaction = r.name and b.site_connection = ri.site_connection
		where ri.original_item = %(original)s and ri.parenttype = 'Sanvidhi POS Transaction' and r.is_return = 1
			and r.name != %(this)s and b.status = 'Submitted'""",
		{"original": row.original_item, "this": row.parent or ""}, as_dict=True)
	return sum(flt(r.qty) for r in rows), sum((_money(abs(flt(r.remote_bill_discount))) for r in rows), Decimal(0))


# ------------------------------------------------------------------------- audit


def record(txn, batches) -> int:
	"""One log row per discount that is about to be invoiced. Called once, when the checkout is confirmed."""
	if frappe.db.exists(LOG, {"transaction": txn.name}):
		return 0
	by_site = {b.site_connection: b for b in batches}
	now = now_datetime()
	count = 0

	def add(**values):
		nonlocal count
		doc = frappe.get_doc({"doctype": LOG, "transaction": txn.name, "pos_profile": txn.pos_profile, "cashier": txn.cashier,
			"applied_on": now, **values})
		doc.insert(ignore_permissions=True)
		count += 1

	for row in txn.items:
		batch = by_site.get(row.site_connection)
		if not row.discount_type or not batch:
			continue
		original = _money(flt(row.remote_price_list_rate) * flt(row.qty))
		discounted = _money(row.remote_amount)
		amount = original - discounted
		add(site_connection=row.site_connection, invoice_batch=batch.name, remote_invoice=batch.remote_invoice, currency=batch.currency,
			discount_scope="Item", item_code=row.item_code, qty=row.qty, discount_type=row.discount_type, discount_value=row.discount_value,
			discount_percentage=float((amount * 100 / original).quantize(Decimal("0.001"))) if original else 0,
			discount_amount=float(amount), original_value=float(original), discounted_value=float(discounted), reason=row.discount_reason)
	for batch in batches:
		if not flt(batch.bill_discount_amount):
			continue
		eligible = _money(batch.eligible_total)
		amount = _money(batch.bill_discount_amount)
		add(site_connection=batch.site_connection, invoice_batch=batch.name, remote_invoice=batch.remote_invoice, currency=batch.currency,
			discount_scope="Bill", discount_type=txn.bill_discount_type, discount_value=txn.bill_discount_value,
			discount_percentage=float((amount * 100 / eligible).quantize(Decimal("0.001"))) if eligible else 0,
			discount_amount=float(amount), original_value=float(eligible), discounted_value=float(eligible - amount), reason=txn.bill_discount_reason)
	_record_schemes(txn, batches, add)
	return count


def _record_schemes(txn, batches, add) -> None:
	"""Scheme rows: what each business's own pricing rules gave, as its invoice shows it. Titles come from the rules
	already read for the cart (no call to the site here); an unknown title is left as the rule's name."""
	from sanvidhi_pos.services import scheme_service

	by_site = {b.site_connection: b for b in batches}

	def scheme(site, names):
		titles = scheme_service.rule_titles(site, names)
		return {"pricing_rule": ", ".join(names)[:140],
			"promotional_scheme": ", ".join(filter(None, (scheme_service.rule_scheme(site, n) for n in names)))[:140] or None,
			"reason": ", ".join(titles.get(n, n) for n in names)}

	for row in txn.items:
		batch = by_site.get(row.site_connection)
		names = scheme_service.rules_of(row.remote_pricing_rules)
		if not batch or not names or row.discount_type:
			continue
		original = _money(flt(row.remote_price_list_rate) * flt(row.qty))
		discounted = _money(row.remote_amount)
		amount = original - discounted
		if amount <= 0:
			continue
		add(site_connection=row.site_connection, invoice_batch=batch.name, remote_invoice=batch.remote_invoice, currency=batch.currency,
			discount_scope="Scheme", item_code=row.item_code, qty=row.qty,
			discount_percentage=float((amount * 100 / original).quantize(Decimal("0.001"))) if original else 0,
			discount_amount=float(amount), original_value=float(original), discounted_value=float(discounted), **scheme(row.site_connection, names))
	for batch in batches:
		for free in batch.get("free_items") or []:
			names = scheme_service.rules_of(free.pricing_rule)
			values = scheme(batch.site_connection, names)
			# The value of free goods is the business's: recorded as invoiced (normally nil), never estimated here.
			add(site_connection=batch.site_connection, invoice_batch=batch.name, remote_invoice=batch.remote_invoice, currency=batch.currency,
				discount_scope="Scheme", item_code=free.item_code, qty=free.qty, discount_amount=0,
				original_value=float(_money(free.amount)), discounted_value=float(_money(free.amount)), **values)
		if flt(batch.scheme_discount_amount):
			names = scheme_service.bill_scheme_rules(batch, _site_rows(txn, batch))
			eligible = _money(batch.eligible_total)
			amount = _money(batch.scheme_discount_amount)
			add(site_connection=batch.site_connection, invoice_batch=batch.name, remote_invoice=batch.remote_invoice, currency=batch.currency,
				discount_scope="Scheme", discount_percentage=float((amount * 100 / eligible).quantize(Decimal("0.001"))) if eligible else 0,
				discount_amount=float(amount), original_value=float(eligible), discounted_value=float(eligible - amount),
				**scheme(batch.site_connection, names))


def _site_rows(txn, batch) -> list:
	return [r for r in txn.items if r.site_connection == batch.site_connection]


# ------------------------------------------------------------------------- display


def tax_breakdown(taxes: list[dict]) -> dict:
	"""CGST, SGST (or UTGST), IGST and other taxes, as the site booked them."""
	out = {"cgst": 0.0, "sgst": 0.0, "igst": 0.0, "other_tax": 0.0}
	for t in taxes or []:
		kind = (t.get("gst_tax_type") or "").lower()
		label = f"{t.get('account_head') or ''} {t.get('description') or ''}".upper()
		if not kind:
			kind = next((k for k, words in (("cgst", ("CGST",)), ("sgst", ("SGST", "UTGST")), ("igst", ("IGST",))) if any(w in label for w in words)), "")
		if kind == "utgst":
			kind = "sgst"
		key = kind if kind in ("cgst", "sgst", "igst") else "other_tax"
		out[key] = flt(out[key] + flt(t.get("tax_amount")), 2)
	return out
