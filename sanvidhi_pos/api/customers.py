# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Customer selection and cross-site mapping. The businesses a customer is set up on are taken from the server:
the cart (prepare_customer, ensure_customer with a transaction) or the POS profile, never from the browser.

A business's customer IDs never reach the counter. Wherever the counter may choose one (a search result, a
candidate to confirm), it gets an opaque selection token instead (utils/selection_token.py), bound to the user,
the POS profile, the customer, the cart and the business, and it sends the token back. The manual link tool,
which works with the IDs, is for managers only."""

import json
import re

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from sanvidhi_pos.api import as_int, remote_errors
from sanvidhi_pos.integrations.site_registry import get_enabled_sites
from sanvidhi_pos.services import customer_service
from sanvidhi_pos.utils import selection_token as tokens
from sanvidhi_pos.utils.permissions import SELL_ROLES, VIEW_ROLES, is_manager, require_profile, require_roles, require_transaction_access
from sanvidhi_pos.utils.phone import normalize_mobile


def _require_manager(action: str) -> None:
	if not is_manager():
		frappe.throw(_("Only a manager can {0}.").format(action), frappe.PermissionError)


def _require_site_access(site_connection: str, pos_profile: str | None) -> None:
	if is_manager():
		return
	if not pos_profile:
		frappe.throw(_("A POS profile is required."), frappe.PermissionError)
	profile = require_profile(pos_profile)
	if site_connection not in {row.site_connection for row in profile.sites}:
		frappe.throw(_("Site {0} is not part of your POS profile.").format(site_connection), frappe.PermissionError)


def _masked(mobile) -> str | None:
	"""Enough of a number to confirm it with the customer at the counter: the last four digits."""
	digits = re.sub(r"\D", "", str(mobile or ""))
	return "••••••" + digits[-4:] if len(digits) >= 4 else None


def _public_row(row: dict, *, txn=None, profile: str | None = None, customer: str | None = None) -> dict:
	"""A resolution row as the counter may see it: no business customer ID, no technical detail for cashiers, and
	candidates as name, masked mobile and (for a cart) a token to choose them with."""
	out = {k: row.get(k) for k in ("site_connection", "site_name", "state", "message")}
	if is_manager():
		out["detail"] = row.get("detail")
	out["candidates"] = [{
		"customer_name": c.get("customer_name"),
		"mobile_no": _masked(c.get("mobile_no")),
		"token": tokens.issue(tokens.MATCH, site=row["site_connection"], remote=c["name"], profile=txn.pos_profile, customer=txn.customer,
			transaction=txn.name) if txn else None,
	} for c in row.get("candidates") or []]
	return out


@frappe.whitelist(methods=["GET"])
def search_customers(query: str | None = None, limit=20) -> list[dict]:
	require_roles(SELL_ROLES)
	return customer_service.search_local_customers(query, as_int(limit, 20))


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=30, seconds=60, user_based=True)
def create_customer(customer_name: str, mobile_no: str | None = None, email_id: str | None = None, address: str | None = None) -> dict:
	"""A new customer at the counter: name and mobile number required, address optional (kept on this site only)."""
	require_roles(SELL_ROLES)
	return customer_service.create_local_customer(customer_name, mobile_no, email_id, address)


def _profile_sites(pos_profile: str | None) -> list[str]:
	if pos_profile:
		return [row.site_connection for row in require_profile(pos_profile).sites]
	if is_manager():
		return [s.name for s in get_enabled_sites()]
	frappe.throw(_("A POS profile is required."), frappe.PermissionError)


def _cart(transaction: str):
	txn = frappe.get_doc("Sanvidhi POS Transaction", transaction)
	require_transaction_access(txn, write=True)
	sites = list(dict.fromkeys(row.site_connection for row in txn.items if row.site_connection))
	allowed = set(_profile_sites(txn.pos_profile))
	if any(s not in allowed for s in sites):
		frappe.throw(_("The cart has items from a business that is not part of its POS profile."), frappe.PermissionError)
	return txn, sites


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60, user_based=True)
def find_customers(query: str | None = None, pos_profile: str | None = None) -> dict:
	"""One result per customer, from this site and the businesses of the profile, by name or mobile number.

	A customer found only on businesses comes with selection tokens (one per business) instead of their IDs, and
	with a masked mobile number unless the cashier searched for that very number."""
	require_roles(SELL_ROLES)
	result = customer_service.find_customers(query, _profile_sites(pos_profile))
	searched = normalize_mobile(result["query"])
	for n, entry in enumerate(result["results"]):
		if entry["customer"]:
			entry["sources"] = []
			continue
		entry["key"] = f"R:{n}"
		if not searched or normalize_mobile(entry.get("mobile_no")) != searched:
			entry["mobile_no"] = _masked(entry.get("mobile_no"))
		entry["sources"] = [{"site_connection": s["site_connection"],
			"token": tokens.issue(tokens.SELECT, site=s["site_connection"], remote=s["remote_customer"], profile=pos_profile)}
			for s in entry["sources"]]
	return result


def _redeem_sources(value, pos_profile: str | None, allowed: set[str]) -> list[dict]:
	"""Selection tokens from find_customers, back to the businesses' customers. A bare customer ID is refused."""
	items = value
	if isinstance(value, str):
		try:
			items = json.loads(value or "[]")
		except ValueError:
			items = []
	if not isinstance(items, list):
		items = []
	out = []
	for item in items[:10]:
		token = item.get("token") if isinstance(item, dict) else item
		chosen = tokens.redeem(token, tokens.SELECT, profile=pos_profile, allowed_sites=allowed)
		out.append({"site_connection": chosen["site"], "remote_customer": chosen["remote"]})
	return out


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=30, seconds=60, user_based=True)
def select_customer(sources, pos_profile: str | None = None) -> dict:
	"""Choose a customer found only on businesses (by the tokens find_customers gave): returns this site's customer
	for them."""
	require_roles(SELL_ROLES)
	allowed = set(_profile_sites(pos_profile))
	chosen = _redeem_sources(sources, pos_profile, allowed)
	with remote_errors():
		return customer_service.select_remote(chosen, allowed)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=60, user_based=True)
def prepare_customer(transaction: str) -> dict:
	"""Set up the cart's customer on exactly the businesses in the cart. Without a customer: each business's
	walk-in customer is read there and must exist and be enabled. Safe to repeat: only what is missing is done, and
	a business that confirmed the customer moments ago is not asked again."""
	require_roles(SELL_ROLES)
	txn, sites = _cart(transaction)
	if not sites:
		return {"customer": txn.customer, "ready": True, "rows": []}
	if not txn.customer:
		rows = [customer_service.check_walk_in(site) for site in sites]
		return {"customer": None, "ready": all(r["state"] == "walk_in" for r in rows), "rows": [_public_row(r) for r in rows]}
	rows = customer_service.ensure_everywhere(txn.customer, sites, fresh_seconds=customer_service.FRESH_SECONDS)
	return {"customer": txn.customer, "ready": all(r["state"] in ("linked", "created") for r in rows),
		"rows": [_public_row(r, txn=txn) for r in rows]}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=30, seconds=60, user_based=True)
def resolve_customer_match(transaction: str, site_connection: str, choice: str) -> dict:
	"""A person confirms who the cart's customer is on one business: a candidate's token from prepare_customer,
	or "__new__" (none of them: create one)."""
	require_roles(SELL_ROLES)
	txn, sites = _cart(transaction)
	if not txn.customer:
		frappe.throw(_("Choose a customer first."))
	if site_connection not in sites:
		frappe.throw(_("{0} has no items in this cart.").format(site_connection), frappe.PermissionError)
	if choice != customer_service.NEW:
		choice = tokens.redeem(choice, tokens.MATCH, profile=txn.pos_profile, customer=txn.customer, transaction=txn.name,
			site=site_connection)["remote"]
	with remote_errors():
		row = customer_service.decide(txn.customer, site_connection, choice)
	return _public_row(row, txn=txn)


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
	manager = is_manager()
	out = customer_service.get_mappings(customer, sites)
	for row in out:
		site = names.get(row["site_connection"])
		row["site_name"] = site.site_name if site else row["site_connection"]
		row["allow_customer_creation"] = bool(site and site.allow_customer_creation)
		if not manager:
			row["remote_customer"] = row["remote_customer_name"] = None  # a business's own references are for managers
	return out


# ------------------------------------------------------------------ the manual link tool (managers)


@frappe.whitelist(methods=["GET"])
def search_remote_customers(site_connection: str, query: str | None = None, pos_profile: str | None = None) -> list[dict]:
	"""Managers: a business's customers, for linking by hand. Each comes with a token to link it with."""
	require_roles(SELL_ROLES)
	_require_manager(_("search a business's customers"))
	_require_site_access(site_connection, pos_profile)
	with remote_errors():
		rows = customer_service.search_remote_customers(site_connection, query)
	for r in rows:
		r["token"] = tokens.issue(tokens.LINK, site=site_connection, remote=r["name"], profile=pos_profile)
	return rows


@frappe.whitelist(methods=["POST"])
def link_remote_customer(customer: str, site_connection: str, remote_customer: str | None = None, pos_profile: str | None = None,
		token: str | None = None) -> dict:
	"""Managers: link the customer to a business's customer, chosen by its token from search_remote_customers (or,
	for compatibility, its ID). Verified on the business before it is saved."""
	require_roles(SELL_ROLES)
	_require_manager(_("link a customer by hand"))
	_require_site_access(site_connection, pos_profile)
	if token:
		remote_customer = tokens.redeem(token, tokens.LINK, profile=pos_profile, site=site_connection)["remote"]
	if not remote_customer:
		frappe.throw(_("Choose the customer on {0}.").format(site_connection))
	with remote_errors():
		return customer_service.map_customer(customer, site_connection, remote_customer, allow_replace=True)


@frappe.whitelist(methods=["POST"])
def create_remote_customer(customer: str, site_connection: str, pos_profile: str | None = None) -> dict:
	"""Managers: create the customer on one business unless it may exist there already (then: the candidates)."""
	require_roles(SELL_ROLES)
	_require_manager(_("create a customer on one business by hand"))
	_require_site_access(site_connection, pos_profile)
	with remote_errors():
		return customer_service.create_remote_customer(customer, site_connection)


@frappe.whitelist(methods=["POST"])
def ensure_customer(customer: str, pos_profile: str | None = None, transaction: str | None = None) -> list[dict]:
	"""Create or link the customer. With a transaction: on the businesses in that cart only (what checkout uses).
	Without: on every business of the profile (managers without a profile: every enabled business), for the
	customer pages. Safe to repeat: only what is missing is done. Business customer IDs only for managers."""
	require_roles(SELL_ROLES)
	txn = None
	if transaction:
		txn, sites = _cart(transaction)
		if txn.customer != customer:
			frappe.throw(_("{0} is not the customer of this cart.").format(customer))
	else:
		sites = _profile_sites(pos_profile)
	rows = customer_service.ensure_everywhere(customer, sites)
	if is_manager():
		return rows
	return [_public_row(r, txn=txn) for r in rows]
