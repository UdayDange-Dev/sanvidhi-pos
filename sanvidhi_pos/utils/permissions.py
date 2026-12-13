# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Permission helpers for Sanvidhi POS."""

import frappe

# Roles that may open Sanvidhi POS. Kept in step with the roles on the
# `sanvidhi-pos-home` Page and the `Sanvidhi POS` Workspace.
POS_ROLES = frozenset({"System Manager", "Sales Manager", "Sales User"})


def has_app_permission() -> bool:
	"""Whether the current user sees Sanvidhi POS on the Apps screen."""
	if frappe.session.user == "Administrator":
		return True
	return bool(POS_ROLES.intersection(frappe.get_roles()))
