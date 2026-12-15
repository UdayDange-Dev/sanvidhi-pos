# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""How money collected from a customer is shared between businesses. The only place this is calculated.

Policy (approved): proportional to what is outstanding at each business.

    share of a business = amount x outstanding of the business / total outstanding

- All arithmetic is in whole minor units (paise), from Decimal values. Never binary floating point.
- Each share is rounded down; the units left over go to the largest fractions first. Ties go to the larger
  outstanding amount, then to the business code, so the same input always gives the same result.
- No business gets more than its outstanding amount. What it cannot take is shared among the others, in the
  same proportions. Money that fits nowhere is returned as `unallocated`; it is never dropped or forced in.
- Inside one business the oldest invoice is paid first.

Pure functions: no database, no network. `METHOD` is stored with every allocation.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import frappe
from frappe import _

from sanvidhi_pos.utils.exceptions import SanvidhiPOSError

METHOD = "Proportional v1"


def digits_of(currency: str | None) -> int:
	"""Decimal places of a currency: INR 2, JPY 0, KWD 3. Unknown: 2."""
	units = frappe.db.get_value("Currency", currency, "fraction_units", cache=True) if currency else None
	if units is None:
		return 2
	return {0: 0, 1: 0, 10: 1, 100: 2, 1000: 3}.get(int(units), 2)


def to_decimal(value) -> Decimal:
	try:
		number = Decimal(str(value if value not in (None, "") else 0))
	except InvalidOperation:
		raise SanvidhiPOSError(_("Invalid amount."))
	if not number.is_finite():
		raise SanvidhiPOSError(_("Invalid amount."))
	return number


def to_units(value, digits: int = 2) -> int:
	return int((to_decimal(value) * 10**digits).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def from_units(units: int, digits: int = 2) -> Decimal:
	return Decimal(units).scaleb(-digits)


def share(total: int, weights: dict[str, int], caps: dict[str, int]) -> dict[str, int]:
	"""Share `total` units by weight, never above a cap. The rest, if the caps are too small, is left over."""
	if total < 0 or any(v < 0 for v in weights.values()) or any(v < 0 for v in caps.values()):
		raise SanvidhiPOSError(_("Amounts to allocate cannot be negative."))
	out = dict.fromkeys(caps, 0)
	open_keys = [k for k in caps if caps[k] > 0]
	left = min(total, sum(caps.values()))
	while left and open_keys:
		base = {k: weights.get(k, 0) for k in open_keys}
		if not sum(base.values()):
			base = {k: caps[k] for k in open_keys}  # only businesses without weight have room left
		whole = sum(base.values())
		full = [k for k in open_keys if left * base[k] >= caps[k] * whole]
		if full:  # fill these up to their cap, then share what remains among the others
			for k in full:
				out[k] = caps[k]
			left -= sum(caps[k] for k in full)
			open_keys = [k for k in open_keys if k not in full]
			continue
		for k in open_keys:
			out[k] = left * base[k] // whole
		spare = left - sum(out[k] for k in open_keys)
		for k in sorted(open_keys, key=lambda k: (-(left * base[k] % whole), -base[k], k))[:spare]:
			out[k] += 1
		left = 0
	return out


def allocate(amount, outstanding: dict, digits: int = 2, weights: dict | None = None) -> dict:
	"""Share `amount` between businesses. `outstanding`: {business: amount it can still take}. `weights`: what
	the proportions are based on, if that is not the outstanding amount."""
	total = to_units(amount, digits)
	caps = {k: to_units(v, digits) for k, v in outstanding.items()}
	base = {k: to_units(v, digits) for k, v in (weights or outstanding).items()}
	got = share(total, base, caps)
	applied = sum(got.values())
	if applied > total or any(got[k] < 0 or got[k] > caps[k] for k in got) or applied != min(total, sum(caps.values())):
		raise SanvidhiPOSError(_("The payment could not be allocated exactly. Nothing was recorded."))
	m = lambda units: from_units(units, digits)  # noqa: E731
	return {
		"method": METHOD,
		"collected": m(total),
		"allocated": m(applied),
		"unallocated": m(total - applied),
		"total_outstanding": m(sum(caps.values())),
		"remaining_due": m(sum(caps.values()) - applied),
		"rows": [{"key": k, "outstanding": m(caps[k]), "allocated": m(got[k]), "remaining": m(caps[k] - got[k])} for k in caps],
	}


def split_tenders(amounts: list, allocated: dict, digits: int = 2) -> list[dict]:
	"""Which part of each tender (cash, UPI, ...) goes to which business: [{business: amount}] in tender order.
	Every tender is used completely and every business gets exactly its allocated amount."""
	room = {k: to_units(v, digits) for k, v in allocated.items()}
	parts = [to_units(a, digits) for a in amounts]
	if sum(parts) != sum(room.values()):
		raise SanvidhiPOSError(_("The payment could not be allocated exactly. Nothing was recorded."))
	out = []
	for part in parts:
		got = share(part, room, room)
		for k, units in got.items():
			room[k] -= units
		out.append({k: from_units(u, digits) for k, u in got.items() if u})
	return out


def oldest_first(amount, invoices: list[tuple], digits: int = 2) -> list[tuple]:
	"""Pay the invoices of one business in the given (oldest first) order: [(invoice, amount)]."""
	left, out = to_units(amount, digits), []
	for name, outstanding in invoices:
		take = min(left, max(to_units(outstanding, digits), 0))
		if take:
			out.append((name, from_units(take, digits)))
			left -= take
	if left:
		raise SanvidhiPOSError(_("The payment is more than the outstanding invoices. Nothing was recorded."))
	return out
