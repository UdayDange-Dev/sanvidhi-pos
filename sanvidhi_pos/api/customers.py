# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Customer selection and cross-site mapping."""

import frappe
from frappe import _

from sanvidhi_pos.api import as_int, remote_errors
from sanvidhi_pos.integrations.site_registry import get_enabled_sites
from sanvidhi_pos.services import customer_service
from sanvidhi_pos.utils.permissions import SELL_ROLES, VIEW_ROLES, is_manager, require_profile, require_roles


def _require_site_access(site_connection: str, pos_profile: str | None) -> None:
	if is_manager():
		return
	if not pos_profile:
		frappe.throw(_("A POS profile is required."), frappe.PermissionError)
	profile = require_profile(pos_profile)
	if site_connection not in {row.site_connection for row in profile.sites}:
		frappe.throw(_("Site {0} is not part of your POS profile.").format(site_connection), frappe.PermissionError)


@frappe.whitelist(methods=["GET"])
def search_customers(query: str | None = None, limit=20) -> list[dict]:
	require_roles(SELL_ROLES)
	return customer_service.search_local_customers(query, as_int(limit, 20))


@frappe.whitelist(methods=["POST"])
def create_customer(customer_name: str, mobile_no: str | None = None, email_id: str | None = None) -> dict:
	require_roles(SELL_ROLES)
	return customer_service.create_local_customer(customer_name, mobile_no, email_id)


@frappe.whitelist(methods=["GET"])
def get_customer_sites(customer: str, pos_profile: str | None = None) -> list[dict]:
	"""Is this customer known on each business site of the profile (or every site for managers)?"""
	require_roles(VIEW_ROLES)
	if pos_profile:
		profile = require_profile(pos_profile)
		sites = [row.site_connection for row in profile.sites]
	else:
		require_roles({"Sanvidhi POS Administrator", "Sanvidhi POS Manager", "System Manager", "Sanvidhi POS Auditor"})
		sites = [s.name for s in get_enabled_sites()]
	names = {s.name: s for s in get_enabled_sites(sites)}
	out = customer_service.get_mappings(customer, sites)
	for row in out:
		site = names.get(row["site_connection"])
		row["site_name"] = site.site_name if site else row["site_connection"]
		row["allow_customer_creation"] = bool(site and site.allow_customer_creation)
	return out


@frappe.whitelist(methods=["GET"])
def search_remote_customers(site_connection: str, query: str | None = None, pos_profile: str | None = None) -> list[dict]:
	require_roles(SELL_ROLES)
	_require_site_access(site_connection, pos_profile)
	with remote_errors():
		return customer_service.search_remote_customers(site_connection, query)


@frappe.whitelist(methods=["POST"])
def link_remote_customer(customer: str, site_connection: str, remote_customer: str, pos_profile: str | None = None) -> dict:
	require_roles(SELL_ROLES)
	_require_site_access(site_connection, pos_profile)
	with remote_errors():
		return customer_service.map_customer(customer, site_connection, remote_customer, allow_replace=is_manager())


@frappe.whitelist(methods=["POST"])
def create_remote_customer(customer: str, site_connection: str, pos_profile: str | None = None) -> dict:
	require_roles(SELL_ROLES)
	_require_site_access(site_connection, pos_profile)
	with remote_errors():
		return customer_service.create_remote_customer(customer, site_connection)


@frappe.whitelist(methods=["POST"])
def ensure_customer(customer: str, pos_profile: str | None = None) -> list[dict]:
	"""Create or link the customer on every business of the profile (managers without a profile: every enabled
	business). Safe to repeat: only what is missing is done."""
	require_roles(SELL_ROLES)
	if pos_profile:
		sites = [row.site_connection for row in require_profile(pos_profile).sites]
	elif is_manager():
		sites = [s.name for s in get_enabled_sites()]
	else:
		frappe.throw(_("A POS profile is required."), frappe.PermissionError)
	return customer_service.ensure_everywhere(customer, sites)
