# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Site connection administration. Credentials are never accepted or returned here."""

import frappe
from frappe import _

from sanvidhi_pos.api import remote_errors
from sanvidhi_pos.integrations import payment_accounts
from sanvidhi_pos.integrations.connection_service import test_connection as _test
from sanvidhi_pos.services.product_service import sync_site_products
from sanvidhi_pos.utils.permissions import ADMIN_ROLES, MANAGE_ROLES, require_roles


@frappe.whitelist(methods=["POST"])
def test_connection(site_connection: str) -> dict:
	"""Checks transport, authentication, API, company, permissions, warehouse and price list.
	Creates nothing on the business site."""
	require_roles(MANAGE_ROLES)
	if not frappe.db.exists("Sanvidhi Site Connection", site_connection):
		frappe.throw(_("Site connection {0} does not exist.").format(site_connection))
	with remote_errors():
		return _test(site_connection)


@frappe.whitelist(methods=["POST"])
def sync_products(site_connection: str, background: int | str = 1) -> dict:
	require_roles(MANAGE_ROLES)
	if not frappe.db.exists("Sanvidhi Site Connection", site_connection):
		frappe.throw(_("Site connection {0} does not exist.").format(site_connection))
	if str(background) in ("1", "true", "True") and not frappe.in_test:
		frappe.enqueue(
			"sanvidhi_pos.services.product_service.sync_site_products",
			queue="long",
			timeout=3600,
			job_id=f"sanvidhi_pos::sync::{site_connection}",
			deduplicate=True,
			site=site_connection,
		)
		return {"queued": True}
	with remote_errors():
		return sync_site_products(site_connection)


@frappe.whitelist(methods=["GET"])
def payment_account_options(site_connection: str) -> dict:
	"""Modes of Payment and Cash/Bank accounts of the business site, to map payment methods. Read-only."""
	require_roles(ADMIN_ROLES)
	if not frappe.db.exists("Sanvidhi Site Connection", site_connection):
		frappe.throw(_("Site connection {0} does not exist.").format(site_connection))
	with remote_errors():
		return payment_accounts.options(frappe.get_doc("Sanvidhi Site Connection", site_connection))
