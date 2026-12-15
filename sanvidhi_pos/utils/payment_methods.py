# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Payment methods offered at the POS counter (POS Settings > Payment Methods)."""

import frappe

SETTINGS = "Sanvidhi POS Settings"
METHOD = "Sanvidhi POS Payment Method"
MODE = "Mode of Payment"

# (name, ERPNext type, transaction ID required)
DEFAULT_METHODS = (
	("Cash", "Cash", 0),
	("UPI", "Bank", 1),
	("Debit Card", "Bank", 1),
	("Credit Card", "Bank", 1),
	("Bank Transfer", "Bank", 1),
)


def active() -> list[dict]:
	"""Enabled methods in the configured order. Drawer cash is the ERPNext type *Cash*, never the name."""
	rows = frappe.get_all(METHOD, filters={"parent": SETTINGS, "parenttype": SETTINGS, "enabled": 1},
		fields=["mode_of_payment", "require_reference"], order_by="idx asc")
	types = {m.name: m.type for m in frappe.get_all(MODE, filters={"enabled": 1}, fields=["name", "type"])}
	return [{
		"name": r.mode_of_payment,
		"type": types[r.mode_of_payment],
		"is_cash": types[r.mode_of_payment] == "Cash",
		"require_reference": bool(r.require_reference),
	} for r in rows if r.mode_of_payment in types]


def rename_wire_transfer() -> None:
	"""Wire Transfer is now called Bank Transfer. Frappe's rename updates every record that links to it."""
	if frappe.db.exists(MODE, "Wire Transfer") and not frappe.db.exists(MODE, "Bank Transfer"):
		frappe.rename_doc(MODE, "Wire Transfer", "Bank Transfer", show_alert=False)


def seed_defaults() -> None:
	"""Create the missing modes and fill the Settings table if it is empty. Never changes an existing mode."""
	if frappe.db.count(METHOD, {"parent": SETTINGS, "parenttype": SETTINGS}):
		return
	settings = frappe.get_single(SETTINGS)
	for name, kind, reference in DEFAULT_METHODS:
		if not frappe.db.exists(MODE, name):
			frappe.get_doc({"doctype": MODE, "mode_of_payment": name, "type": kind, "enabled": 1}).insert(ignore_permissions=True)
		settings.append("payment_methods", {"mode_of_payment": name, "enabled": 1, "require_reference": reference})
	settings.flags.ignore_mandatory = True
	settings.save(ignore_permissions=True)
