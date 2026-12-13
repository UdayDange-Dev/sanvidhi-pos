# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Idempotent setup: roles exist with Desk access. Creates no business data."""

import frappe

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


def after_install() -> None:
	ensure_roles()


def after_migrate() -> None:
	ensure_roles()
