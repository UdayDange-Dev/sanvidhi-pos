# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Customers across business sites.

The POS works with a local ERPNext Customer. Its identity on each business site is a
`Sanvidhi Customer Mapping`, created only by an explicit action:

- link: the cashier picks an existing customer on the site; we verify it exists before saving;
- create: only when the site allows it, and only when no likely duplicate (same mobile, email or
  exact name) exists on that site; otherwise the candidates are returned for the cashier to link.

Nothing is ever merged or mapped automatically. A sale without a customer uses each site's
configured walk-in customer.
"""

import frappe
from frappe import _
from frappe.utils import now_datetime

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.integrations.site_registry import get_connection
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import CustomerMappingRequired, SanvidhiPOSError
from sanvidhi_pos.utils.validators import clean_text

MAPPING = "Sanvidhi Customer Mapping"
REMOTE_FIELDS = ["name", "customer_name", "mobile_no", "email_id", "customer_group", "territory", "disabled"]


def search_local_customers(query: str | None, limit: int = 20) -> list[dict]:
	q = clean_text(query, 100)
	or_filters = None
	if q:
		or_filters = [["name", "like", f"%{q}%"], ["customer_name", "like", f"%{q}%"],
			["mobile_no", "like", f"%{q}%"], ["email_id", "like", f"%{q}%"]]
	return frappe.get_all("Customer", filters={"disabled": 0}, or_filters=or_filters,
		fields=["name", "customer_name", "mobile_no", "email_id"], order_by="customer_name asc", limit=min(int(limit or 20), 50))


def create_local_customer(customer_name: str, mobile_no: str | None = None, email_id: str | None = None) -> dict:
	name = clean_text(customer_name, 140)
	if not name:
		raise SanvidhiPOSError(_("Customer name is required."))
	selling = frappe.get_cached_doc("Selling Settings")
	doc = frappe.get_doc({
		"doctype": "Customer",
		"customer_name": name,
		"customer_type": "Individual",
		"customer_group": selling.customer_group or frappe.db.get_value("Customer Group", {"is_group": 0}, "name"),
		"territory": selling.territory or frappe.db.get_value("Territory", {"is_group": 0}, "name"),
		"mobile_no": clean_text(mobile_no, 40) or None,
		"email_id": clean_text(email_id, 140) or None,
	}).insert(ignore_permissions=True)
	return {"name": doc.name, "customer_name": doc.customer_name}


def get_mappings(customer: str, sites: list[str]) -> list[dict]:
	"""Mapping status of one local customer on each of the given sites."""
	rows = {r.site_connection: r for r in frappe.get_all(MAPPING, filters={"customer": customer, "enabled": 1},
		fields=["name", "site_connection", "remote_customer", "remote_customer_name", "mapping_source", "verified_on"])}
	out = []
	for site in sites:
		row = rows.get(site)
		out.append({
			"site_connection": site,
			"mapped": bool(row),
			"remote_customer": row.remote_customer if row else None,
			"remote_customer_name": row.remote_customer_name if row else None,
			"mapping_source": row.mapping_source if row else None,
		})
	return out


def search_remote_customers(site: str, query: str | None, limit: int = 20) -> list[dict]:
	conn = get_connection(site, purpose="customers")
	q = clean_text(query, 100)
	or_filters = None
	if q:
		or_filters = [["name", "like", f"%{q}%"], ["customer_name", "like", f"%{q}%"],
			["mobile_no", "like", f"%{q}%"], ["email_id", "like", f"%{q}%"]]
	rows = SiteClient(conn).get_list("Customer", fields=REMOTE_FIELDS, filters={"disabled": 0}, or_filters=or_filters,
		order_by="customer_name asc", limit=min(int(limit or 20), 50), operation="Customer Lookup")
	return [{k: r.get(k) for k in ("name", "customer_name", "mobile_no", "email_id")} for r in rows]


def map_customer(customer: str, site: str, remote_customer: str, *, allow_replace: bool = False) -> dict:
	"""Link a local customer to an existing customer on a business site (verified remotely)."""
	if not frappe.db.exists("Customer", customer):
		raise SanvidhiPOSError(_("Customer {0} does not exist.").format(customer))
	conn = get_connection(site, purpose="customers")
	remote_customer = clean_text(remote_customer, 140)
	found = SiteClient(conn).get_list("Customer", fields=["name", "customer_name", "disabled"],
		filters={"name": remote_customer}, limit=1, operation="Customer Lookup")
	if not found or found[0].get("disabled"):
		raise SanvidhiPOSError(_("Customer {0} does not exist on {1} or is disabled.").format(remote_customer, conn.site_name))

	existing = frappe.db.get_value(MAPPING, {"customer": customer, "site_connection": conn.name}, ["name", "remote_customer"], as_dict=True)
	if existing and existing.remote_customer != remote_customer and not allow_replace:
		raise SanvidhiPOSError(_("{0} is already linked to {1} on {2}. A manager can change it.").format(customer, existing.remote_customer, conn.site_name))

	values = {"remote_customer": remote_customer, "remote_customer_name": found[0].get("customer_name"),
		"mapping_source": "Linked Existing", "verified_on": now_datetime(), "enabled": 1}
	if existing:
		doc = frappe.get_doc(MAPPING, existing.name)
		doc.update(values)
		doc.flags.remote_verified = True
		doc.save(ignore_permissions=True)
	else:
		doc = frappe.get_doc({"doctype": MAPPING, "customer": customer, "site_connection": conn.name, **values})
		doc.flags.remote_verified = True
		doc.insert(ignore_permissions=True)
	log_operation("Customer Mapping", "Success", site=conn.name, message=f"{customer} -> {remote_customer}")
	commit()
	return {"name": doc.name, "remote_customer": remote_customer, "remote_customer_name": doc.remote_customer_name}


def create_remote_customer(customer: str, site: str) -> dict:
	"""Create the customer on a business site, unless likely duplicates exist there."""
	local = frappe.get_doc("Customer", customer)
	conn = get_connection(site, purpose="create_customer")
	if frappe.db.exists(MAPPING, {"customer": customer, "site_connection": conn.name, "enabled": 1}):
		raise SanvidhiPOSError(_("{0} is already linked on {1}.").format(customer, conn.site_name))
	if not conn.customer_group or not conn.territory:
		raise SanvidhiPOSError(_("Set Customer Group and Territory on the {0} connection before creating customers there.").format(conn.site_name))

	client = SiteClient(conn)
	or_filters = [["customer_name", "=", local.customer_name]]
	if local.mobile_no:
		or_filters.append(["mobile_no", "=", local.mobile_no])
	if local.email_id:
		or_filters.append(["email_id", "=", local.email_id])
	candidates = client.get_list("Customer", fields=["name", "customer_name", "mobile_no", "email_id"],
		filters={"disabled": 0}, or_filters=or_filters, limit=10, operation="Customer Lookup")
	if candidates:
		return {"created": False, "candidates": candidates,
			"message": _("Possible existing customers found on {0}. Link one of them instead of creating a duplicate.").format(conn.site_name)}

	payload = {
		"doctype": "Customer",
		"customer_name": local.customer_name,
		"customer_type": local.customer_type or "Individual",
		"customer_group": conn.customer_group,
		"territory": conn.territory,
	}
	if local.mobile_no:
		payload["mobile_no"] = local.mobile_no
	if local.email_id:
		payload["email_id"] = local.email_id
	remote = client.insert(payload, operation="Customer Create")
	doc = frappe.get_doc({"doctype": MAPPING, "customer": customer, "site_connection": conn.name,
		"remote_customer": remote["name"], "remote_customer_name": remote.get("customer_name"),
		"mapping_source": "Created by POS", "verified_on": now_datetime(), "enabled": 1})
	doc.flags.remote_verified = True
	doc.insert(ignore_permissions=True)
	commit()
	return {"created": True, "remote_customer": remote["name"], "mapping": doc.name}


def ensure_everywhere(customer: str, sites: list[str]) -> list[dict]:
	"""Create or find the customer on every business. One result per business; a failure on one does not undo or
	stop the others, and running it again only does what is missing.

	state: linked (already known), created, choose (likely the same customer exists: the cashier links one; nothing
	is merged), off (the business does not allow it), failed."""
	from sanvidhi_pos.integrations.site_registry import site_names_map
	from sanvidhi_pos.utils.exceptions import RemoteSiteError
	from sanvidhi_pos.utils.locks import transaction_guard

	if not frappe.db.exists("Customer", customer):
		raise SanvidhiPOSError(_("Customer {0} does not exist.").format(customer))
	names, out = site_names_map(sites), []
	with transaction_guard(f"customer:{customer}"):
		commit()
		mapped = {m["site_connection"]: m for m in get_mappings(customer, sites) if m["mapped"]}
		for site in sites:
			row = {"site_connection": site, "site_name": names.get(site, site), "state": "linked", "message": None, "candidates": [],
				"remote_customer": mapped.get(site, {}).get("remote_customer")}
			if site not in mapped:
				try:
					get_connection(site, purpose="create_customer")
				except SanvidhiPOSError as e:
					row.update(state="off", message=str(e))
				else:
					try:
						result = create_remote_customer(customer, site)
						row.update(state="created" if result["created"] else "choose", remote_customer=result.get("remote_customer"),
							candidates=result.get("candidates") or [], message=result.get("message"))
					except (RemoteSiteError, SanvidhiPOSError) as e:
						row.update(state="failed", message=str(e))
						log_operation("Customer Create", "Failed", site=site, message=f"{customer}: {e}")
						commit()
			out.append(row)
	return out


def resolve_remote_customer(customer: str | None, conn) -> str:
	"""The customer to put on this site's invoice, or raise CustomerMappingRequired."""
	if not customer:
		if not conn.walk_in_customer:
			raise CustomerMappingRequired(_("No customer selected and {0} has no walk-in customer configured.").format(conn.site_name))
		return conn.walk_in_customer
	remote = frappe.db.get_value(MAPPING, {"customer": customer, "site_connection": conn.name, "enabled": 1}, "remote_customer")
	if not remote:
		raise CustomerMappingRequired(_("Customer {0} is not linked to a customer on {1}. Link or create it first.").format(customer, conn.site_name))
	return remote
