# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Which business sites exist, and whether one may be used for a given purpose."""

import frappe
from frappe import _

from sanvidhi_pos.utils.exceptions import SiteUnavailableError
from sanvidhi_pos.utils.validators import parse_base_url

DOCTYPE = "Sanvidhi Site Connection"

# Fields that are safe to send to a browser. Never add api_key / api_secret here.
SAFE_FIELDS = (
	"name",
	"site_name",
	"site_code",
	"enabled",
	"company",
	"currency",
	"connection_status",
	"last_connection_test",
	"last_successful_sync",
	"invoice_creation_enabled",
	"product_sync_enabled",
	"customer_sync_enabled",
	"allow_customer_creation",
)


def get_connection(site: str, *, purpose: str | None = None):
	"""Return the site connection, checking it may be used for `purpose`.

	purpose: None (any read), "invoice", "dues" (read balances), "payments" (create Payment Entries), "products",
	"customers", "create_customer".
	"""
	if not site or not frappe.db.exists(DOCTYPE, site):
		raise SiteUnavailableError(_("Business site {0} is not configured.").format(site or ""))
	conn = frappe.get_doc(DOCTYPE, site)
	if not conn.enabled:
		raise SiteUnavailableError(_("Business site {0} is disabled.").format(conn.site_name))

	if purpose == "payments" and not conn.post_payments:
		raise SiteUnavailableError(_("Posting payments is switched off for {0}.").format(conn.site_name))
	if purpose in ("invoice", "dues", "payments"):
		if purpose == "invoice" and not conn.invoice_creation_enabled:
			raise SiteUnavailableError(_("Invoice creation is switched off for {0}.").format(conn.site_name))
		if conn.connection_status != "Connected":
			raise SiteUnavailableError(_("{0} has not passed a connection test. Test the connection first.").format(conn.site_name))
		if not host_matches_verified(conn):
			raise SiteUnavailableError(_("The URL of {0} changed after its last successful test. Test the connection again.").format(conn.site_name))
	elif purpose == "products" and not conn.product_sync_enabled:
		raise SiteUnavailableError(_("Product synchronisation is switched off for {0}.").format(conn.site_name))
	elif purpose in ("customers", "create_customer") and not conn.customer_sync_enabled:
		raise SiteUnavailableError(_("Customer lookup is switched off for {0}.").format(conn.site_name))
	if purpose == "create_customer" and not conn.allow_customer_creation:
		raise SiteUnavailableError(_("Creating customers is not allowed on {0}.").format(conn.site_name))
	return conn


def host_matches_verified(conn) -> bool:
	try:
		_url, _scheme, host, _port = parse_base_url(conn.base_url)
	except Exception:
		return False
	return bool(conn.verified_host) and conn.verified_host == host


def get_enabled_sites(site_names=None) -> list[dict]:
	filters = {"enabled": 1}
	if site_names is not None:
		filters["name"] = ["in", list(site_names) or [""]]
	return frappe.get_all(DOCTYPE, filters=filters, fields=list(SAFE_FIELDS), order_by="site_name asc")


def profile_sites(profile) -> list[str]:
	return [row.site_connection for row in profile.sites]


def site_names_map(names) -> dict[str, str]:
	if not names:
		return {}
	return dict(frappe.get_all(DOCTYPE, filters={"name": ["in", list(names)]}, fields=["name", "site_name"], as_list=True))
