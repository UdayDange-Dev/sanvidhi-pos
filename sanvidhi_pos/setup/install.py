# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Idempotent setup: roles exist with Desk access; default cash denominations and payment methods. Creates no business data."""

import frappe

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from sanvidhi_pos.utils import payment_methods
from sanvidhi_pos.utils.denominations import seed_defaults

ROLES = (
	"Sanvidhi POS Administrator",
	"Sanvidhi POS Manager",
	"Sanvidhi POS Cashier",
	"Sanvidhi POS Auditor",
)


def ensure_roles() -> None:
	for role in ROLES:
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)


# The cashier's free-text address stays on the POS site's own Customer. It is never sent to a business site: ERPNext needs a
# city and country for an Address, and the POS does not invent them.
CUSTOM_FIELDS = {
	"Customer": [{
		"fieldname": "spos_address", "label": "Sanvidhi POS Address", "fieldtype": "Small Text", "insert_after": "customer_details",
		"description": "Free-text address entered at the POS counter. Kept on this site only.", "translatable": 0,
	}, {
		"fieldname": "spos_mobile_normalized", "label": "Sanvidhi POS Mobile (normalised)", "fieldtype": "Data", "insert_after": "spos_address",
		"read_only": 1, "search_index": 1, "no_copy": 1, "translatable": 0,
		"description": "Mobile number used to match this customer across businesses, e.g. 919876543210. Set on every save.",
	}, {
		"fieldname": "spos_source", "label": "Sanvidhi POS Source", "fieldtype": "Data", "insert_after": "spos_mobile_normalized",
		"read_only": 1, "no_copy": 1, "translatable": 0,
		"description": "The business this customer was imported from, if it came from one.",
	}],
}


def ensure_custom_fields() -> None:
	create_custom_fields(CUSTOM_FIELDS, ignore_validate=True, update=True)


def after_install() -> None:
	ensure_roles()
	ensure_custom_fields()
	seed_defaults()
	payment_methods.rename_wire_transfer()
	payment_methods.seed_defaults()


def after_migrate() -> None:
	ensure_roles()
	ensure_custom_fields()
	seed_defaults()
	payment_methods.seed_defaults()
