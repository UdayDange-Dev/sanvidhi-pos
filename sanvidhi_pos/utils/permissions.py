# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Roles and server-side permission checks for Sanvidhi POS.

Every whitelisted API calls one of these before doing anything. DocType permissions alone are not
enough: services write with `ignore_permissions` after these checks, and service-owned DocTypes are
read-only for every role so that nothing can be changed by calling the REST API directly.
"""

import frappe
from frappe import _

ADMINISTRATOR = "Sanvidhi POS Administrator"
MANAGER = "Sanvidhi POS Manager"
CASHIER = "Sanvidhi POS Cashier"
AUDITOR = "Sanvidhi POS Auditor"
SYSTEM_MANAGER = "System Manager"

ALL_ROLES = (ADMINISTRATOR, MANAGER, CASHIER, AUDITOR)
ADMIN_ROLES = frozenset({ADMINISTRATOR, SYSTEM_MANAGER})
MANAGE_ROLES = frozenset({ADMINISTRATOR, MANAGER, SYSTEM_MANAGER})
SELL_ROLES = frozenset({ADMINISTRATOR, MANAGER, CASHIER, SYSTEM_MANAGER})
VIEW_ROLES = frozenset({ADMINISTRATOR, MANAGER, CASHIER, AUDITOR, SYSTEM_MANAGER})

# Roles that may open Sanvidhi POS at all (apps screen, workspace, pages).
POS_ROLES = VIEW_ROLES


def user_roles(user: str | None = None) -> set[str]:
	user = user or frappe.session.user
	if user == "Administrator":
		return set(ALL_ROLES) | {SYSTEM_MANAGER}
	return set(frappe.get_roles(user))


def has_any_role(roles, user: str | None = None) -> bool:
	return bool(user_roles(user) & set(roles))


def require_roles(roles, user: str | None = None) -> None:
	if not has_any_role(roles, user):
		frappe.throw(_("You are not permitted to perform this action in Sanvidhi POS."), frappe.PermissionError)


def is_manager(user: str | None = None) -> bool:
	return has_any_role(MANAGE_ROLES, user)


def has_app_permission() -> bool:
	"""Whether the current user sees Sanvidhi POS on the Apps screen."""
	return has_any_role(POS_ROLES)


def can_use_profile(profile, user: str | None = None) -> bool:
	"""Managers and administrators use every profile; cashiers only profiles that list them."""
	user = user or frappe.session.user
	if is_manager(user):
		return True
	if not has_any_role({CASHIER}, user):
		return False
	if isinstance(profile, str):
		profile = frappe.get_cached_doc("Sanvidhi POS Profile", profile)
	return any(row.user == user for row in profile.users)


def require_profile(profile_name: str):
	if not profile_name or not frappe.db.exists("Sanvidhi POS Profile", profile_name):
		frappe.throw(_("POS Profile {0} does not exist.").format(profile_name or ""), frappe.DoesNotExistError)
	profile = frappe.get_cached_doc("Sanvidhi POS Profile", profile_name)
	if not profile.enabled:
		frappe.throw(_("POS Profile {0} is disabled.").format(profile_name))
	if not can_use_profile(profile):
		frappe.throw(_("You are not assigned to POS Profile {0}.").format(profile_name), frappe.PermissionError)
	return profile


def require_transaction_access(txn, write: bool = False) -> None:
	"""Read: viewers see all, cashiers see their own. Write: managers, or the cashier who owns it."""
	user = frappe.session.user
	roles = user_roles(user)
	if roles & MANAGE_ROLES:
		return
	own = user in (txn.cashier, txn.owner)
	if write:
		if CASHIER in roles and own:
			return
	elif (AUDITOR in roles) or (CASHIER in roles and own):
		return
	frappe.throw(_("You are not permitted to access transaction {0}.").format(txn.name), frappe.PermissionError)
