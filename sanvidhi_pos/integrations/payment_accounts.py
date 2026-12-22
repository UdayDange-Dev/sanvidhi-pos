# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Payment accounts of a business site: which account of its company each payment method goes to.

Accounts live on the business site, so they are checked there, read-only. A missing account is reported,
never replaced by another one; suggestions come only from the site's own Mode of Payment and are saved only
when an administrator accepts them.

The account must be the default account of the Mode of Payment for the connection's company, as configured on the
business site: the POS posts where ERPNext itself would. A different account is refused, not replaced.
"""

import frappe
from frappe import _

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.utils.exceptions import RemoteNotFoundError
from sanvidhi_pos.utils.payment_methods import MODE, active

ACCOUNT_FIELDS = ["name", "company", "is_group", "disabled", "account_type", "account_currency"]


def check_rows(conn, rows, client: SiteClient | None = None) -> dict[str, str | None]:
	"""{payment method: problem or None}. Raises RemoteSiteError if the site cannot be asked."""
	if not rows:
		return {}
	client = client or SiteClient(conn)
	cash = set(frappe.get_all(MODE, filters={"name": ["in", [r.mode_of_payment for r in rows]], "type": "Cash"}, pluck="name"))
	accounts = {a["name"]: a for a in client.get_list("Account", fields=ACCOUNT_FIELDS,
		filters={"name": ["in", sorted({r.remote_account for r in rows})]}, limit=len(rows))}
	modes = {name: _mode(client, name) for name in sorted({r.remote_mode_of_payment for r in rows if r.remote_mode_of_payment})}
	return {r.mode_of_payment: _problem(conn, r, accounts.get(r.remote_account), modes.get(r.remote_mode_of_payment),
		r.mode_of_payment in cash) for r in rows}


def _mode(client: SiteClient, name: str) -> dict | None:
	"""The Mode of Payment with its accounts per company (read-only), or None if the site has none of that name."""
	try:
		return client.get_doc(MODE, name, operation="Payment Accounts")
	except RemoteNotFoundError:
		return None


def _problem(conn, row, account, mode, is_cash: bool) -> str | None:
	wanted = "Cash" if is_cash else "Bank"
	if not mode:
		return _("Mode of Payment {0} does not exist on the business site.").format(row.remote_mode_of_payment)
	if not mode.get("enabled"):
		return _("Mode of Payment {0} is disabled on the business site.").format(row.remote_mode_of_payment)
	if (mode.get("type") == "Cash") != is_cash:
		return _("Mode of Payment {0} has type {1} on the business site, which does not fit {2}.").format(
			row.remote_mode_of_payment, mode.get("type"), row.mode_of_payment)
	if not account:
		return _("Account {0} does not exist on the business site.").format(row.remote_account)
	default = next((a.get("default_account") for a in mode.get("accounts") or [] if a.get("company") == conn.company), None)
	if not default:
		return _("Mode of Payment {0} has no default account for {1} on the business site. Set it there first.").format(
			row.remote_mode_of_payment, conn.company)
	if default != row.remote_account:
		return _("Account {0} is not the default account of Mode of Payment {1} for {2} on the business site (that is {3}). Choose {3}, or change the Mode of Payment there.").format(
			row.remote_account, row.remote_mode_of_payment, conn.company, default)
	if account.get("company") != conn.company:
		return _("Account {0} belongs to {1}, not to {2}.").format(row.remote_account, account.get("company"), conn.company)
	if account.get("is_group"):
		return _("Account {0} is a group account.").format(row.remote_account)
	if account.get("disabled"):
		return _("Account {0} is disabled.").format(row.remote_account)
	if account.get("account_type") != wanted:
		return _("Account {0} has type {1}; {2} needs an account of type {3}.").format(
			row.remote_account, account.get("account_type") or _("none"), row.mode_of_payment, wanted)
	if conn.currency and account.get("account_currency") and account["account_currency"] != conn.currency:
		return _("Account {0} is in {1}, but this connection sells in {2}.").format(
			row.remote_account, account["account_currency"], conn.currency)
	return None


def options(conn) -> dict:
	"""What an administrator can choose from, with the site's own configuration as suggestion. Read-only."""
	client = SiteClient(conn)
	modes = client.get_list(MODE, fields=["name", "type"], filters={"enabled": 1}, limit=200)
	accounts = client.get_list("Account", fields=["name", "account_type"],
		filters={"company": conn.company, "is_group": 0, "disabled": 0, "account_type": ["in", ["Cash", "Bank"]]}, limit=500)
	names = {a["name"] for a in accounts}
	by_name = {m["name"].lower(): m["name"] for m in modes}
	methods = []
	for method in active():
		mode = by_name.get(method["name"].lower())
		account = None
		if mode:
			doc = client.get_doc(MODE, mode)
			account = next((a.get("default_account") for a in doc.get("accounts") or [] if a.get("company") == conn.company), None)
		methods.append({"mode_of_payment": method["name"], "is_cash": method["is_cash"], "suggested_mode": mode,
			"suggested_account": account if account in names else None})
	return {"methods": methods, "modes": modes, "accounts": accounts}
