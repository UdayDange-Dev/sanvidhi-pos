# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Cash denominations: the single place that defines them, validates a count and totals it.

The active set is the *Cash Denominations* table in Sanvidhi POS Settings (seeded with the defaults
below on install/migrate). A denomination is identified by its type and value together, because a
₹20 or ₹10 can be a note or a coin. Totals are always calculated here, on the server; a total sent by
the browser is only compared against it.
"""

import json

import frappe
from frappe import _
from frappe.utils import flt

from sanvidhi_pos.utils.exceptions import SanvidhiPOSError

SETTINGS = "Sanvidhi POS Settings"
NOTE, COIN = "Note", "Coin"
TYPES = (NOTE, COIN)

# Current Indian notes and coins. ₹2000 is not active by default; add it in Settings if still needed.
DEFAULT_DENOMINATIONS = (
	(NOTE, 500), (NOTE, 200), (NOTE, 100), (NOTE, 50), (NOTE, 20), (NOTE, 10),
	(COIN, 20), (COIN, 10), (COIN, 5), (COIN, 2), (COIN, 1),
)
MAX_QUANTITY = 100_000  # pieces of one denomination in one drawer


def _sorted(rows):
	return sorted(rows, key=lambda r: (TYPES.index(r["currency_type"]), -flt(r["denomination"])))


def active() -> list[dict]:
	"""Enabled denominations, notes first, highest value first."""
	rows = frappe.get_all("Sanvidhi Cash Denomination", filters={"parent": SETTINGS, "parenttype": SETTINGS, "enabled": 1},
		fields=["currency_type", "denomination"], ignore_permissions=True)
	if not frappe.db.count("Sanvidhi Cash Denomination", {"parent": SETTINGS, "parenttype": SETTINGS}):
		rows = [{"currency_type": t, "denomination": v} for t, v in DEFAULT_DENOMINATIONS]
	if not rows:
		raise SanvidhiPOSError(_("No cash denomination is enabled. Enable at least one in Sanvidhi POS Settings."))
	return _sorted([{"currency_type": r["currency_type"], "denomination": flt(r["denomination"], 2)} for r in rows])


def seed_defaults() -> None:
	"""Fill the Settings table with the default set if it is empty (install / migrate). Never overwrites."""
	if frappe.db.count("Sanvidhi Cash Denomination", {"parent": SETTINGS, "parenttype": SETTINGS}):
		return
	settings = frappe.get_single(SETTINGS)
	for currency_type, value in DEFAULT_DENOMINATIONS:
		settings.append("cash_denominations", {"currency_type": currency_type, "denomination": value, "enabled": 1})
	settings.flags.ignore_mandatory = True
	settings.save(ignore_permissions=True)


def _key(currency_type, value) -> tuple[str, float]:
	return (currency_type, flt(value, 2))


def _quantity(value, label) -> int:
	# Whole pieces only. Booleans, text, fractions and negatives are refused rather than rounded.
	if value is None or value == "":
		return 0
	if isinstance(value, bool):
		raise SanvidhiPOSError(_("Quantity for {0} must be a whole number.").format(label))
	if isinstance(value, int):
		qty = value
	elif isinstance(value, float):
		if not value.is_integer():
			raise SanvidhiPOSError(_("Quantity for {0} must be a whole number, not {1}.").format(label, value))
		qty = int(value)
	else:
		text = str(value).strip()
		if not text.isdigit():
			raise SanvidhiPOSError(_("Quantity for {0} must be a whole number, not {1}.").format(label, text[:20]))
		qty = int(text)
	if qty < 0:
		raise SanvidhiPOSError(_("Quantity for {0} cannot be negative.").format(label))
	if qty > MAX_QUANTITY:
		raise SanvidhiPOSError(_("Quantity for {0} is too large.").format(label))
	return qty


def label(currency_type, value) -> str:
	return f"₹{flt(value):g} {_(currency_type).lower()}"


def count(rows, client_total=None) -> tuple[list[dict], float]:
	"""Validate a denomination count and return (rows for every active denomination, total).

	`rows`: list (or JSON list) of {currency_type, denomination, quantity}. Missing denominations count as
	zero. Unknown or disabled denominations, duplicates and invalid quantities are refused. If the
	browser also sent a total, it must equal the server's total.
	"""
	if rows is None:
		raise SanvidhiPOSError(_("Count the cash by denomination."))
	if isinstance(rows, str):
		try:
			rows = json.loads(rows)
		except ValueError:
			raise SanvidhiPOSError(_("Invalid denomination count."))
	if not isinstance(rows, list) or len(rows) > 100:
		raise SanvidhiPOSError(_("Invalid denomination count."))

	allowed = {_key(r["currency_type"], r["denomination"]): r for r in active()}
	quantities = {}
	for row in rows:
		if not isinstance(row, dict):
			raise SanvidhiPOSError(_("Invalid denomination count."))
		currency_type = row.get("currency_type")
		try:
			value = float(row.get("denomination"))
		except (TypeError, ValueError):
			raise SanvidhiPOSError(_("Invalid denomination {0}.").format(str(row.get("denomination"))[:20]))
		key = _key(currency_type, value)
		if key not in allowed:
			raise SanvidhiPOSError(_("{0} is not an accepted denomination.").format(label(currency_type, value)
				if currency_type in TYPES else str(row.get("denomination"))[:20]))
		if key in quantities:
			raise SanvidhiPOSError(_("{0} is counted twice.").format(label(*key)))
		quantities[key] = _quantity(row.get("quantity"), label(*key))

	result, total = [], 0.0
	for key, den in allowed.items():
		qty = quantities.get(key, 0)
		amount = flt(den["denomination"] * qty, 2)
		total += amount
		result.append({"currency_type": den["currency_type"], "denomination": den["denomination"], "quantity": qty, "amount": amount})
	total = flt(total, 2)

	if client_total not in (None, ""):
		try:
			sent = flt(float(str(client_total).strip()), 2)
		except (TypeError, ValueError):
			raise SanvidhiPOSError(_("Invalid amount."))
		if abs(sent - total) > 0.005:
			raise SanvidhiPOSError(_("The total {0} does not match the denomination count {1}.").format(sent, total))
	return _sorted(result), total
