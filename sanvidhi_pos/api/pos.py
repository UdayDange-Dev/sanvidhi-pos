# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""POS context and dashboard."""

import frappe
from frappe import _

from sanvidhi_pos.integrations.site_registry import SAFE_FIELDS, get_enabled_sites
from sanvidhi_pos.services.counter_service import cash_modes
from sanvidhi_pos.services.dashboard_service import get_dashboard as _dashboard
from sanvidhi_pos.utils.permissions import (
	MANAGE_ROLES,
	SELL_ROLES,
	VIEW_ROLES,
	can_use_profile,
	has_any_role,
	is_manager,
	require_profile,
	require_roles,
)


@frappe.whitelist(methods=["GET"])
def get_pos_context(pos_profile: str | None = None, terminal: str | None = None) -> dict:
	"""Everything the terminal page needs to start, without any credential."""
	require_roles(SELL_ROLES)
	profiles = [p for p in frappe.get_all("Sanvidhi POS Profile", filters={"enabled": 1}, pluck="name") if can_use_profile(p)]
	if terminal:
		term = frappe.db.get_value("Sanvidhi POS Terminal", terminal, ["name", "pos_profile", "enabled", "terminal_name"], as_dict=True)
		if not term or not term.enabled:
			frappe.throw(_("POS Counter {0} is not available.").format(terminal))
		pos_profile = term.pos_profile
	if not pos_profile and len(profiles) == 1:
		pos_profile = profiles[0]

	context = {
		"profiles": profiles,
		"is_manager": is_manager(),
		"modes_of_payment": frappe.get_all("Mode of Payment", filters={"enabled": 1}, pluck="name", order_by="name asc"),
		"cash_modes": cash_modes(),
		"expiry_minutes": frappe.get_cached_doc("Sanvidhi POS Settings").draft_expiry_minutes,
		"profile": None,
	}
	if not pos_profile:
		return context

	profile = require_profile(pos_profile)
	site_names = [row.site_connection for row in profile.sites]
	context["profile"] = {
		"name": profile.name,
		"allow_discount": profile.allow_discount,
		"max_discount_percentage": profile.max_discount_percentage,
		"allow_returns": profile.allow_returns,
		"require_counter_session": profile.require_counter_session,
		"default_customer": profile.default_customer,
		"default_customer_name": frappe.db.get_value("Customer", profile.default_customer, "customer_name") if profile.default_customer else None,
		"sites": get_enabled_sites(site_names),
		"terminals": frappe.get_all("Sanvidhi POS Terminal", filters={"pos_profile": profile.name, "enabled": 1},
			fields=["name", "terminal_name", "location", "require_counter_session"], order_by="terminal_name asc"),
		"terminal": terminal,
	}
	return context


@frappe.whitelist(methods=["GET"])
def get_dashboard() -> dict:
	require_roles(VIEW_ROLES)
	# A cashier sees their own figures; managers, administrators and auditors see everything.
	cashier = None if has_any_role(MANAGE_ROLES | {"Sanvidhi POS Auditor"}) else frappe.session.user
	data = _dashboard(cashier=cashier)
	data["scope"] = "mine" if cashier else "all"
	return data


@frappe.whitelist(methods=["GET"])
def list_sites() -> list[dict]:
	require_roles(VIEW_ROLES)
	return get_enabled_sites()
