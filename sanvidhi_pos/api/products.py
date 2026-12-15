# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Product search across business sites (from the cache) and live refresh."""

import frappe

from sanvidhi_pos.api import as_int, parse_list, remote_errors
from sanvidhi_pos.integrations.site_registry import get_enabled_sites
from sanvidhi_pos.services import product_service
from sanvidhi_pos.utils.permissions import (
	SELL_ROLES,
	VIEW_ROLES,
	can_use_profile,
	is_manager,
	has_any_role,
	require_profile,
	require_roles,
)


def _profile_sites(pos_profile: str) -> list[str]:
	profile = require_profile(pos_profile)
	enabled = {s.name for s in get_enabled_sites()}
	return [row.site_connection for row in profile.sites if row.site_connection in enabled]


def _visible_sites() -> list[str]:
	"""Sites a user may browse: all for managers/auditors, their profiles' sites for cashiers."""
	enabled = [s.name for s in get_enabled_sites()]
	if is_manager() or has_any_role({"Sanvidhi POS Auditor"}):
		return enabled
	sites = set()
	for name in frappe.get_all("Sanvidhi POS Profile", filters={"enabled": 1}, pluck="name"):
		if can_use_profile(name):
			sites.update(row.site_connection for row in frappe.get_cached_doc("Sanvidhi POS Profile", name).sites)
	return [s for s in enabled if s in sites]


@frappe.whitelist(methods=["GET"])
def search_products(pos_profile: str, query: str | None = None, site: str | None = None, item_group: str | None = None,
	start=0, page_length=40, in_stock_only=0) -> dict:
	require_roles(SELL_ROLES)
	return product_service.search_products(_profile_sites(pos_profile), query=query, site=site, item_group=item_group,
		start=as_int(start), page_length=as_int(page_length, 40), in_stock_only=bool(as_int(in_stock_only)))


@frappe.whitelist(methods=["GET"])
def browse_products(query: str | None = None, site: str | None = None, item_group: str | None = None,
	start=0, page_length=50, in_stock_only=0) -> dict:
	require_roles(VIEW_ROLES)
	return product_service.search_products(_visible_sites(), query=query, site=site, item_group=item_group,
		start=as_int(start), page_length=as_int(page_length, 50), in_stock_only=bool(as_int(in_stock_only)))


@frappe.whitelist(methods=["GET"])
def scan_barcode(pos_profile: str, barcode: str) -> list[dict]:
	"""Every product with this barcode or item code; several sites may share one."""
	require_roles(SELL_ROLES)
	sites = _profile_sites(pos_profile)
	matches = product_service.find_by_barcode(sites, barcode)
	if not matches:
		return []
	results = []
	for m in matches:
		found = product_service.search_products(sites, site=m.site_connection, query=m.item_code, page_length=20)["items"]
		results.extend(r for r in found if r.item_code == m.item_code)
	return results


@frappe.whitelist(methods=["GET"])
def item_groups(pos_profile: str | None = None) -> list[str]:
	require_roles(VIEW_ROLES)
	sites = _profile_sites(pos_profile) if pos_profile else _visible_sites()
	return product_service.item_groups(sites)


@frappe.whitelist(methods=["POST"])
def refresh_items(pos_profile: str, lines) -> dict:
	"""Live price and stock for cart lines: {site: {item_code: {...}}}."""
	require_roles(SELL_ROLES)
	sites = set(_profile_sites(pos_profile))
	by_site: dict[str, list[str]] = {}
	for line in parse_list(lines)[:200]:
		site = (line or {}).get("site_connection")
		if site in sites and line.get("item_code"):
			by_site.setdefault(site, []).append(line["item_code"])
	out = {}
	with remote_errors():
		for site, codes in by_site.items():
			out[site] = product_service.refresh_items(site, codes)
	return out
