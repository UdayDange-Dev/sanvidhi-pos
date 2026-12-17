# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Connection test for a business site. Read-only: it never creates or changes remote records."""

import frappe
from frappe import _
from frappe.utils import now_datetime

from sanvidhi_pos.integrations import payment_accounts
from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import RemoteSiteError, UnsafeDestinationError
from sanvidhi_pos.utils.validators import check_destination, parse_base_url

# DocTypes the integration user must be able to read for products, customers and invoices.
READ_CHECKS = ("Item", "Item Price", "Bin", "Customer", "Sales Invoice")


class _Report:
	def __init__(self):
		self.checks = []

	def add(self, key, label, ok, message="", warning=False):
		self.checks.append({"key": key, "label": label, "ok": bool(ok), "warning": bool(warning), "message": message})
		return ok

	@property
	def ok(self):
		return all(c["ok"] for c in self.checks)


def test_connection(site: str) -> dict:
	conn = frappe.get_doc("Sanvidhi Site Connection", site)
	report = _Report()
	client = SiteClient(conn)
	details = {}

	try:
		_run_checks(conn, client, report, details)
	except RemoteSiteError as e:
		# A failure that stops the remaining checks (unreachable, bad credentials, ...)
		report.add("stopped", _("Remaining checks skipped"), False, str(e))

	ok = report.ok
	summary = "; ".join(f"{'OK' if c['ok'] else 'FAILED'}{' (warning)' if c['warning'] else ''} - {c['label']}{': ' + c['message'] if c['message'] else ''}" for c in report.checks)

	values = {
		"connection_status": "Connected" if ok else "Failed",
		"last_connection_test": now_datetime(),
		"last_test_message": summary[:2000],
	}
	if ok:
		values["verified_host"] = parse_base_url(conn.base_url)[2]
		if details.get("currency"):
			values["currency"] = details["currency"]
		if details.get("frappe_version"):
			values["remote_frappe_version"] = details["frappe_version"]
	frappe.db.set_value("Sanvidhi Site Connection", conn.name, values, update_modified=False)
	log_operation("Connection Test", "Success" if ok else "Failed", site=conn.name, message=summary)
	commit()
	return {"ok": ok, "checks": report.checks, "status": values["connection_status"]}


def _run_checks(conn, client: SiteClient, report: _Report, details: dict) -> None:
	# 1. Destination and transport security
	try:
		check_destination(conn.base_url)
		scheme = parse_base_url(conn.base_url)[1]
		report.add("transport", _("Secure endpoint"), True,
			_("HTTPS with certificate verification") if scheme == "https" else _("Plain HTTP (trusted development host)"),
			warning=scheme != "https")
	except UnsafeDestinationError as e:
		report.add("transport", _("Secure endpoint"), False, str(e))
		return

	# 2. Authentication
	user = client.call("frappe.auth.get_logged_user", operation="Connection Test")
	if not user or user == "Guest":
		report.add("auth", _("Authentication"), False, _("The site did not accept the API key."))
		return
	report.add("auth", _("Authentication"), True, _("Signed in as {0}").format(user))
	if user == "Administrator":
		report.add("least_privilege", _("Least privilege"), True,
			_("The integration uses the Administrator account. Use a dedicated integration user."), warning=True)

	# 3. Remote API and versions
	try:
		versions = client.call("frappe.utils.change_log.get_versions", operation="Connection Test") or {}
		frappe_version = (versions.get("frappe") or {}).get("version")
		has_erpnext = "erpnext" in versions
		details["frappe_version"] = frappe_version
		report.add("api", _("Frappe API"), has_erpnext,
			_("Frappe {0}, ERPNext {1}").format(frappe_version or "?", (versions.get("erpnext") or {}).get("version") or _("not installed")))
		if not has_erpnext:
			return
	except RemoteSiteError as e:
		report.add("api", _("Frappe API"), False, str(e))
		return

	# 4. Company
	company = client.get_list("Company", fields=["name", "default_currency"], filters={"name": conn.company}, limit=1)
	if not report.add("company", _("Company"), bool(company),
		_("Found") if company else _("Company {0} does not exist on the site.").format(conn.company)):
		return

	# 5. Read permissions
	missing = []
	for doctype in READ_CHECKS:
		try:
			client.get_list(doctype, fields=["name"], limit=1)
		except RemoteSiteError:
			missing.append(doctype)
	report.add("read_permissions", _("Read permissions"), not missing,
		_("Missing read access to: {0}").format(", ".join(missing)) if missing else ", ".join(READ_CHECKS))
	# Promotional schemes: read-only access to Pricing Rule lets the POS show offers before checkout. Without it the
	# site still applies its schemes to every invoice; only the offer indicators are unavailable. Never a failure.
	try:
		client.get_list("Pricing Rule", fields=["name"], limit=1)
		report.add("scheme_permissions", _("Promotional schemes"), True, _("Can read Pricing Rules: offers can be shown before checkout"))
	except RemoteSiteError:
		report.add("scheme_permissions", _("Promotional schemes"), True,
			_("No read access to Pricing Rule. Give the integration user read-only access (no write) to show offers in the POS. "
				"Checkout still applies the site's schemes."), warning=True)

	# Create/submit permission on Sales Invoice can only be asked about an existing document.
	sample = client.get_list("Sales Invoice", fields=["name"], filters={"company": conn.company}, limit=1)
	if sample:
		perms = (client.call("frappe.client.get_doc_permissions", doctype="Sales Invoice", docname=sample[0]["name"]) or {}).get("permissions") or {}
		# delete: only unconfirmed POS drafts are ever deleted (ERPNext never deletes a submitted invoice).
		needed = [p for p in ("create", "submit", "delete") if not perms.get(p)]
		report.add("invoice_permissions", _("Invoice permissions"), not needed,
			_("Missing Sales Invoice permission: {0}").format(", ".join(needed)) if needed else _("Create, submit and delete drafts"))
		# A bill discount is set on the draft after it is priced (frappe.client.set_value). Sales without one do not need it.
		report.add("invoice_discount_permission", _("Bill discounts"), True,
			_("Can edit drafts") if perms.get("write") else _("No write permission on Sales Invoice: checkouts with a bill discount will be refused by this site."),
			warning=not perms.get("write"))
	else:
		report.add("invoice_permissions", _("Invoice permissions"), True,
			_("No Sales Invoice exists yet for this company, so create/submit rights could not be confirmed."), warning=True)

	# 6. Warehouse and price list
	wh = client.get_list("Warehouse", fields=["name", "company", "is_group", "disabled"], filters={"name": conn.default_warehouse}, limit=1)
	wh_ok = bool(wh) and wh[0].get("company") == conn.company and not wh[0].get("is_group") and not wh[0].get("disabled")
	report.add("warehouse", _("Warehouse"), wh_ok,
		_("Found") if wh_ok else _("Warehouse {0} must exist, belong to {1}, be enabled and not be a group.").format(conn.default_warehouse, conn.company))

	pl = client.get_list("Price List", fields=["name", "currency", "selling", "enabled"], filters={"name": conn.selling_price_list}, limit=1)
	pl_ok = bool(pl) and pl[0].get("selling") and pl[0].get("enabled")
	if pl_ok:
		details["currency"] = pl[0].get("currency")
	report.add("price_list", _("Selling price list"), pl_ok,
		_("Found ({0})").format(pl[0].get("currency")) if pl_ok else _("Price list {0} must exist, be enabled and be a selling price list.").format(conn.selling_price_list))

	# Optional references
	if conn.walk_in_customer:
		found = client.get_list("Customer", fields=["name"], filters={"name": conn.walk_in_customer, "disabled": 0}, limit=1)
		report.add("walk_in", _("Walk-in customer"), bool(found),
			_("Found") if found else _("Customer {0} does not exist or is disabled.").format(conn.walk_in_customer))
	if conn.taxes_and_charges:
		found = client.get_list("Sales Taxes and Charges Template", fields=["name", "company"],
			filters={"name": conn.taxes_and_charges}, limit=1)
		ok = bool(found) and found[0].get("company") == conn.company
		report.add("taxes", _("Tax template"), ok,
			_("Found") if ok else _("Template {0} must exist for {1}.").format(conn.taxes_and_charges, conn.company))

	_check_payment_accounts(conn, client, report)
	if conn.post_payments:
		_check_payment_rights(conn, client, report)


def _check_payment_rights(conn, client: SiteClient, report: _Report) -> None:
	label = _("Payment Entry permissions")
	try:
		sample = client.get_list("Payment Entry", fields=["name"], filters={"company": conn.company}, limit=1)
	except RemoteSiteError as e:
		report.add("payment_permissions", label, False, str(e))
		return
	if not sample:
		report.add("payment_permissions", label, True, _("No Payment Entry exists yet for this company, so create/submit rights could not be confirmed."), warning=True)
		return
	perms = (client.call("frappe.client.get_doc_permissions", doctype="Payment Entry", docname=sample[0]["name"]) or {}).get("permissions") or {}
	needed = [p for p in ("create", "submit") if not perms.get(p)]
	report.add("payment_permissions", label, not needed, _("Missing Payment Entry permission: {0}").format(", ".join(needed)) if needed else _("Create and submit"))


def _check_payment_accounts(conn, client: SiteClient, report: _Report) -> None:
	"""A problem is a warning and does not stop invoicing. With posting on, the method itself is refused at checkout."""
	rows = conn.get("payment_accounts") or []
	label = _("Payment accounts")
	if not rows:
		report.add("payment_accounts", label, True, _("None mapped yet. Needed only for posting payments."), warning=True)
		return
	try:
		problems = payment_accounts.check_rows(conn, rows, client)
	except RemoteSiteError as e:
		report.add("payment_accounts", label, True, _("Could not be checked: {0}").format(e), warning=True)
		return
	for r in rows:
		problem = problems[r.mode_of_payment]
		frappe.db.set_value(r.doctype, r.name, {"check_status": "Invalid" if problem else "Valid", "check_message": problem,
			"checked_on": now_datetime()}, update_modified=False)
	wrong = [f"{mode}: {problem}" for mode, problem in problems.items() if problem]
	report.add("payment_accounts", label, True, "; ".join(wrong) or ", ".join(r.mode_of_payment for r in rows), warning=bool(wrong))
