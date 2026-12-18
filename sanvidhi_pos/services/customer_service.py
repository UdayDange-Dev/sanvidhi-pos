# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Customers across business sites.

The POS site's own ERPNext Customer is the customer the cashier selects (the logical customer). Its identity on
each business site is one `Sanvidhi Customer Mapping` (unique per customer and site). The cashier selects a
customer once; the POS finds or creates the customer on each business in the cart (`ensure_everywhere`).

Matching, per business, before anything is created:

1. an existing Linked mapping, after checking the business still has that customer;
2. the normalised mobile number (`utils.phone`): one customer with that number and a compatible name is reused;
   several, or one with a different name, need a person to choose (Needs Verification);
3. a customer there with the same name but no mobile number also needs a person to choose: a name alone never
   proves identity, and it is never used to create a second record next to a possible duplicate;
4. otherwise the customer is created there, with that business's configured customer group and territory.

Creating claims the mapping first (status Creating, committed; the unique index refuses a second claim), under
a Redis lock per customer. Each customer the POS creates carries a marker in ERPNext's own `customer_pos_id` field
(a dedicated field ERPNext does not use; nothing else on the customer is touched). A create whose answer was lost
(timeout, 5xx) becomes Outcome Unknown: the next attempt looks for that marker, then searches the business, before
it creates anything. Nothing is ever merged, overwritten or deleted on a business
site. Only a Linked mapping with a customer ID is used on an invoice (`resolve_remote_customer`). A sale without
a customer uses each business's configured walk-in customer.
"""

import hashlib
import json
import re
from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import now_datetime, time_diff_in_seconds

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.integrations.site_registry import get_connection, site_names_map
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import CustomerMappingRequired, MappingExistsError, RemotePermissionError, RemoteSiteError, SanvidhiPOSError
from sanvidhi_pos.utils.phone import digits_query, mask, names_compatible, normalize_mobile, require_mobile, search_pattern
from sanvidhi_pos.utils.validators import clean_text

MAPPING = "Sanvidhi Customer Mapping"
LINKED, CREATING, UNKNOWN, FAILED, VERIFY = "Linked", "Creating", "Outcome Unknown", "Failed", "Needs Verification"
PENDING, UNAVAILABLE, NO_PERMISSION, DISABLED = "Pending", "Unavailable", "No Permission", "Disabled"
REMOTE_FIELDS = ["name", "customer_name", "mobile_no", "email_id", "disabled"]
MARKER_PREFIX = "SPOS-"
MAPPING_FIELDS = ["name", "site_connection", "enabled", "status", "remote_customer", "remote_customer_name", "mapping_source",
	"verified_on", "attempts", "last_error", "mobile_normalized", "synced_values", "conflict", "sync_version", "next_retry_on",
	"remote_modified", "source_business", "last_synced_on"]
SEARCH_TIMEOUT = 6  # seconds per business while the cashier types; a slow business is shown as unavailable
SEARCH_LIMIT = 10
FRESH_SECONDS = 120  # the counter's retry does not read again a customer the business confirmed this recently
MAX_CREATE_ATTEMPTS = 5  # after this many creates without an answer, a manager looks first
NEW = "__new__"  # a person decided: none of the candidates is this customer


class CustomerBusyError(SanvidhiPOSError):
	"""Another counter is setting up the same customer right now."""


@contextmanager
def _customer_lock(customer: str, customer_name: str):
	"""One set-up of a customer at a time, across counters and workers (Redis lock per customer)."""
	from sanvidhi_pos.utils.locks import TransactionBusyError, transaction_guard

	entered = False
	try:
		with transaction_guard(f"customer:{customer}"):
			entered = True
			yield
	except TransactionBusyError:
		if entered:
			raise  # from inside the body, not this lock
		raise CustomerBusyError(_("{0} is being set up by another counter. Wait a moment and retry.").format(customer_name)) from None


# ------------------------------------------------------------------------------------------------ shared values


def shared_values(customer_name, mobile_no, email_id) -> dict:
	"""What one customer has in common across businesses: name, normalised mobile and email. Nothing else."""
	return {
		"customer_name": re.sub(r"\s+", " ", str(customer_name or "")).strip() or None,
		"mobile": normalize_mobile(mobile_no),
		"email": str(email_id or "").strip().lower() or None,
	}


def marker(customer: str, site: str) -> str:
	"""The idempotency marker of one POS customer on one business: the same on every retry, unique per POS site,
	customer and business. Written once, into `customer_pos_id`, when the POS creates the customer there."""
	digest = hashlib.sha256(f"{frappe.local.site}|{customer}|{site}".encode()).hexdigest()[:20].upper()
	return MARKER_PREFIX + digest


def _synced(values: dict) -> dict:
	"""Mapping fields recording what both sides agreed on just now."""
	return {"synced_values": json.dumps(values, sort_keys=True), "last_synced_on": now_datetime()}


# ------------------------------------------------------------------------------------------------ local customers


def _local(customer: str) -> dict:
	row = frappe.db.get_value("Customer", customer, ["name", "customer_name", "mobile_no", "email_id", "spos_address", "disabled"], as_dict=True)
	if not row:
		raise SanvidhiPOSError(_("Customer {0} does not exist.").format(customer))
	row["normalized"] = normalize_mobile(row.mobile_no)
	return row


def _local_by_mobile(normalized: str, limit: int = 20) -> list[dict]:
	"""This site's customers with this normalised mobile (indexed field, kept up to date on every save)."""
	rows = frappe.get_all("Customer", filters={"disabled": 0, "spos_mobile_normalized": normalized},
		fields=["name", "customer_name", "mobile_no", "email_id", "spos_address"], limit=limit)
	return [r for r in rows if normalize_mobile(r.mobile_no) == normalized]


def search_local_customers(query: str | None, limit: int = 20) -> list[dict]:
	"""This site's customers by name, ID, email or mobile number (however the number is formatted)."""
	q = clean_text(query, 100)
	or_filters = None
	if q:
		or_filters = [["name", "like", f"%{q}%"], ["customer_name", "like", f"%{q}%"],
			["mobile_no", "like", f"%{q}%"], ["email_id", "like", f"%{q}%"]]
		normalized = normalize_mobile(q)
		if normalized:
			or_filters.append(["mobile_no", "like", search_pattern(normalized)])
			or_filters.append(["spos_mobile_normalized", "=", normalized])
	rows = frappe.get_all("Customer", filters={"disabled": 0}, or_filters=or_filters,
		fields=["name", "customer_name", "mobile_no", "email_id", "spos_address"], order_by="customer_name asc", limit=min(int(limit or 20), 50))
	normalized = normalize_mobile(q) if q else None
	if normalized:  # the gap pattern finds too much: keep exact numbers and ordinary text matches
		rows = [r for r in rows if normalize_mobile(r.mobile_no) == normalized or q.casefold() in f"{r.name} {r.customer_name} {r.email_id or ''}".casefold()]
	return rows


def create_local_customer(customer_name: str, mobile_no: str | None = None, email_id: str | None = None, address: str | None = None,
		*, mobile_required: bool = True) -> dict:
	"""The POS site's own customer. A mobile number already used by a customer with a compatible name returns that
	customer instead of a duplicate; used by someone with another name, it is refused."""
	name = clean_text(customer_name, 140)
	if not name:
		raise SanvidhiPOSError(_("Customer name is required."))
	display, normalized = None, None
	if mobile_required or (mobile_no or "").strip():
		display, normalized = require_mobile(mobile_no)
	if normalized:
		same = _local_by_mobile(normalized)
		if same:
			match = [r for r in same if names_compatible(r.customer_name, name)]
			if len(same) == 1 and match:
				return {"name": match[0].name, "customer_name": match[0].customer_name, "existing": True,
					"message": _("{0} is already a customer with this mobile number. They are selected.").format(match[0].customer_name)}
			raise SanvidhiPOSError(_("This mobile number already belongs to {0}. Search for the number and choose the customer.").format(
				", ".join(r.customer_name for r in same[:3])))
	selling = frappe.get_cached_doc("Selling Settings")
	doc = frappe.get_doc({
		"doctype": "Customer",
		"customer_name": name,
		"customer_type": "Individual",
		"customer_group": selling.customer_group or frappe.db.get_value("Customer Group", {"is_group": 0}, "name"),
		"territory": selling.territory or frappe.db.get_value("Territory", {"is_group": 0}, "name"),
		"mobile_no": display,
		"email_id": clean_text(email_id, 140) or None,
		"spos_address": clean_text(address, 500) or None,
	}).insert(ignore_permissions=True)
	log_operation("Customer Create", "Success", message=f"local {doc.name} mobile {mask(normalized)}")
	return {"name": doc.name, "customer_name": doc.customer_name, "existing": False}


# ------------------------------------------------------------------------------------------------ mappings


def _mapping(customer: str, site: str) -> dict | None:
	return frappe.db.get_value(MAPPING, {"customer": customer, "site_connection": site}, MAPPING_FIELDS, as_dict=True)


def get_mappings(customer: str, sites: list[str]) -> list[dict]:
	"""Mapping state of one local customer on each of the given sites. `mapped` means usable on an invoice."""
	rows = {r.site_connection: r for r in frappe.get_all(MAPPING, filters={"customer": customer, "enabled": 1}, fields=MAPPING_FIELDS)}
	out = []
	for site in sites:
		row = rows.get(site)
		linked = bool(row and row.status == LINKED and row.remote_customer)
		out.append({
			"site_connection": site,
			"mapped": linked,
			"status": row.status if row else None,
			"remote_customer": row.remote_customer if linked else None,
			"remote_customer_name": row.remote_customer_name if linked else None,
			"mapping_source": row.mapping_source if row else None,
		})
	return out


def _save_mapping(customer: str, site: str, **values) -> str:
	"""Update the customer's mapping for the site, or create it. The unique index refuses a second one."""
	existing = frappe.db.get_value(MAPPING, {"customer": customer, "site_connection": site}, "name")
	if existing:
		doc = frappe.get_doc(MAPPING, existing)
		doc.update(values)
	else:
		doc = frappe.get_doc({"doctype": MAPPING, "customer": customer, "site_connection": site, "enabled": 1, **values})
	doc.flags.remote_verified = True  # every caller has just read the customer on the business
	doc.flags.ignore_permissions = True
	doc.save() if existing else doc.insert()
	return doc.name


def _claim(customer: str, site: str, normalized: str | None) -> bool:
	"""Insert the Creating mapping and commit, so no other request can create this customer on this site.
	False when another request holds it already."""
	frappe.db.savepoint("spos_customer_claim")
	try:
		frappe.get_doc({"doctype": MAPPING, "customer": customer, "site_connection": site, "enabled": 1, "status": CREATING,
			"mobile_normalized": normalized, "attempts": 1, "last_attempt_on": now_datetime(), "mapping_source": "Created by POS"}).insert(
			ignore_permissions=True)
	except (MappingExistsError, frappe.DuplicateEntryError, frappe.UniqueValidationError):
		frappe.db.rollback(save_point="spos_customer_claim")
		return False
	commit()
	return True


def map_customer(customer: str, site: str, remote_customer: str, *, allow_replace: bool = False, source: str = "Linked Existing") -> dict:
	"""Link a local customer to an existing customer on a business site (verified remotely). A Linked mapping to
	another customer is replaced only with allow_replace (managers); a mapping still being resolved is not a link."""
	local = _local(customer)
	conn = get_connection(site, purpose="customers")
	remote_customer = clean_text(remote_customer, 140)
	found = SiteClient(conn).get_list("Customer", fields=REMOTE_FIELDS,
		filters={"name": remote_customer}, limit=1, operation="Customer Lookup")
	if not found or found[0].get("disabled"):
		raise SanvidhiPOSError(_("The chosen customer no longer exists on {0} or is disabled. Search again.").format(conn.site_name))

	existing = _mapping(customer, conn.name)
	if existing and existing.status == LINKED and existing.remote_customer and existing.remote_customer != remote_customer and not allow_replace:
		raise SanvidhiPOSError(_("{0} is already linked to another customer on {1}. A manager can change it.").format(local.customer_name, conn.site_name))
	name = _save_mapping(customer, conn.name, status=LINKED, remote_customer=remote_customer, remote_customer_name=found[0].get("customer_name"),
		mapping_source=source, verified_on=now_datetime(), enabled=1, last_error=None, mobile_normalized=local.normalized, next_retry_on=None,
		conflict=None, **_synced(shared_values(found[0].get("customer_name"), found[0].get("mobile_no"), found[0].get("email_id"))))
	log_operation("Customer Mapping", "Success", site=conn.name, message=f"{customer} -> {remote_customer}")
	commit()
	return {"name": name, "remote_customer": remote_customer, "remote_customer_name": found[0].get("customer_name")}


# ------------------------------------------------------------------------------------------------ remote search


def _client(conn, timeout: int | None = None) -> SiteClient:
	client = SiteClient(conn)
	if timeout:
		client.timeout = min(client.timeout, timeout)
	return client


def _remote_rows(client, *, normalized: str | None = None, name: str | None = None, like: str | None = None,
		digits: str | None = None, limit: int = 50) -> list[dict]:
	"""Customers on one business by normalised mobile (exact after normalising), exact name, or a typed text."""
	if normalized:
		or_filters = [["mobile_no", "like", search_pattern(normalized)]]
	elif digits:
		or_filters = [["mobile_no", "like", f"%{digits}%"]]
	elif like:
		or_filters = [["customer_name", "like", f"%{like}%"]]
	else:
		or_filters = None
	filters = {"disabled": 0}
	if name:
		filters["customer_name"] = name
	rows = client.get_list("Customer", fields=REMOTE_FIELDS, filters=filters, or_filters=or_filters, order_by="customer_name asc",
		limit=limit, operation="Customer Lookup")
	if normalized:
		rows = [r for r in rows if normalize_mobile(r.get("mobile_no")) == normalized]
	return rows


def search_remote_customers(site: str, query: str | None, limit: int = 20) -> list[dict]:
	conn = get_connection(site, purpose="customers")
	q = clean_text(query, 100)
	normalized = normalize_mobile(q) if q else None
	or_filters = None
	if q:
		or_filters = [["name", "like", f"%{q}%"], ["customer_name", "like", f"%{q}%"],
			["mobile_no", "like", f"%{q}%"], ["email_id", "like", f"%{q}%"]]
		if normalized:
			or_filters.append(["mobile_no", "like", search_pattern(normalized)])
	rows = SiteClient(conn).get_list("Customer", fields=REMOTE_FIELDS, filters={"disabled": 0}, or_filters=or_filters,
		order_by="customer_name asc", limit=min(int(limit or 20), 50), operation="Customer Lookup")
	return [{k: r.get(k) for k in ("name", "customer_name", "mobile_no", "email_id")} for r in rows]


def _decide(local_name: str, normalized: str | None, by_mobile: list[dict], by_name: list[dict]) -> tuple[str, list[dict], str | None]:
	"""('link', [row], None) | ('verify', candidates, reason) | ('create', [], None)."""
	if normalized:
		if len(by_mobile) == 1 and names_compatible(by_mobile[0].get("customer_name"), local_name):
			return "link", by_mobile, None
		if len(by_mobile) > 1:
			return "verify", by_mobile, _("More than one customer there has this mobile number.")
		if by_mobile:
			return "verify", by_mobile, _("A customer there has this mobile number under another name.")
		unnumbered = [r for r in by_name if not normalize_mobile(r.get("mobile_no"))]
		if unnumbered:
			return "verify", unnumbered, _("A customer there has the same name and no mobile number to confirm it.")
		return "create", [], None
	if by_name:
		return "verify", by_name, _("A customer there has the same name. Without a mobile number this cannot be confirmed.")
	return "create", [], None


def _find(client, local) -> tuple[str, list[dict], str | None, list[dict]]:
	by_mobile = _remote_rows(client, normalized=local.normalized) if local.normalized else []
	by_name = _remote_rows(client, name=local.customer_name, limit=20)
	seen = {r["name"] for r in by_mobile}
	return (*_decide(local.customer_name, local.normalized, by_mobile, by_name), by_mobile + [r for r in by_name if r["name"] not in seen])


def _candidates(rows: list[dict]) -> list[dict]:
	return [{k: r.get(k) for k in ("name", "customer_name", "mobile_no", "email_id")} for r in rows[:10]]


# ------------------------------------------------------------------------------------------------ resolution


def _message(state: str, site_name: str) -> str | None:
	return {
		"linked": None,
		"created": None,
		"choose": _("{0} has a customer who may be the same person. Please confirm who it is.").format(site_name),
		"unknown": _("Customer setup for {0} is pending. Please retry before checkout.").format(site_name),
		"creating": _("Customer setup for {0} is already in progress. Wait a moment and retry.").format(site_name),
		"failed": _("Customer setup for {0} did not finish. Please retry before checkout.").format(site_name),
		"unavailable": _("{0} could not be reached. Please retry before checkout.").format(site_name),
		"denied": _("The POS is not allowed to read customers on {0}. A manager must give its integration user read access to Customer.").format(site_name),
		"off": _("{0} does not allow the POS to look up or create customers. Ask a manager.").format(site_name),
		"not_configured": _("{0} is not set up for new customers (customer group and territory are missing). Ask a manager.").format(site_name),
		"missing": _("The customer is not set up on {0} yet.").format(site_name),
		"pending": _("The customer is being set up on {0}. Please retry before checkout.").format(site_name),
		"disabled": _("This customer is disabled on {0}. Ask a manager.").format(site_name),
	}.get(state)


def _row(site: str, site_name: str, state: str, *, remote_customer=None, candidates=None, detail: str | None = None,
		message: str | None = None) -> dict:
	return {"site_connection": site, "site_name": site_name, "state": state, "message": message or _message(state, site_name),
		"remote_customer": remote_customer, "candidates": candidates or [], "detail": detail}


def _safe(error) -> str:
	return str(error)[:500]


def _verify_linked(local, mapping, site: str, site_name: str, client, *, fresh_seconds: int = 0) -> dict | None:
	"""Is the business's customer of a Linked mapping still there and enabled? A row when that settles it (linked,
	unavailable, denied); None when the customer is gone (the mapping is then Needs Verification and the caller
	searches). A failed read never counts as proof: the mapping stays Linked for history, but the business is not
	ready until a read succeeds."""
	if fresh_seconds and mapping.verified_on and time_diff_in_seconds(now_datetime(), mapping.verified_on) < fresh_seconds:
		return _row(site, site_name, "linked", remote_customer=mapping.remote_customer)  # read moments ago
	try:
		found = client.get_list("Customer", fields=["name", "customer_name", "disabled"], filters={"name": mapping.remote_customer},
			limit=1, operation="Customer Lookup")
	except RemoteSiteError as e:
		state = "denied" if isinstance(e, RemotePermissionError) else "unavailable"
		log_operation("Customer Mapping", "Failed", site=site, message=f"{local.name}: verification {state}: {_safe(e)}")
		commit()
		return _row(site, site_name, state, detail=_safe(e))
	if found and not found[0].get("disabled"):
		frappe.db.set_value(MAPPING, mapping.name, {"verified_on": now_datetime()}, update_modified=False)
		return _row(site, site_name, "linked", remote_customer=mapping.remote_customer)
	reason = _("The linked customer {0} no longer exists on {1} or is disabled.").format(mapping.remote_customer, site_name)
	_save_mapping(local.name, site, status=VERIFY, last_error=reason, last_attempt_on=now_datetime())
	log_operation("Customer Mapping", "Failed", site=site, message=f"{local.name}: linked customer missing")
	commit()
	return None


def _resolve_site(local, site: str, site_name: str, *, create: bool, fresh_seconds: int = 0) -> dict:
	"""Find or create one customer on one business. Called under the customer's lock.

	A Linked mapping counts only after the business confirmed, in this call (or within `fresh_seconds`), that the
	customer exists and is enabled."""
	customer = local.name
	mapping = _mapping(customer, site)
	if mapping and not mapping.enabled:
		return _row(site, site_name, "off", detail=_("The link for this business is switched off."))
	if mapping and mapping.status == DISABLED:
		# The business disabled this customer: never replaced by a new one. A manager decides.
		return _row(site, site_name, "disabled", detail=mapping.last_error)
	linked = bool(mapping and mapping.status == LINKED and mapping.remote_customer)
	try:
		conn = get_connection(site, purpose="customers")
	except SanvidhiPOSError as e:
		if not linked:
			return _row(site, site_name, "off", detail=str(e))
		# Customer lookup is switched off: a known link is still checked before an invoice uses it.
		try:
			conn = get_connection(site, purpose="invoice")
		except SanvidhiPOSError:
			return _row(site, site_name, "off", detail=str(e))
		row = _verify_linked(local, mapping, site, site_name, _client(conn), fresh_seconds=fresh_seconds)
		return row or _row(site, site_name, "choose", detail=_message("choose", site_name))
	client = _client(conn)

	# 1. A Linked mapping: still there?
	if linked:
		row = _verify_linked(local, mapping, site, site_name, client, fresh_seconds=fresh_seconds)
		if row:
			return row
		mapping = _mapping(customer, site)

	# 2. A create without an answer: the customer carrying this customer's marker is the one created then.
	if mapping and mapping.status in (CREATING, UNKNOWN):
		try:
			marked = client.get_list("Customer", fields=REMOTE_FIELDS, filters={"customer_pos_id": marker(customer, site)}, limit=2,
				operation="Customer Lookup")
		except RemoteSiteError as e:
			frappe.db.set_value(MAPPING, mapping.name, {"last_error": _safe(e), "last_attempt_on": now_datetime()}, update_modified=False)
			commit()
			return _row(site, site_name, "unknown", detail=_safe(e))
		if len(marked) == 1 and not marked[0].get("disabled"):
			_save_mapping(customer, site, status=LINKED, remote_customer=marked[0]["name"], remote_customer_name=marked[0].get("customer_name"),
				mapping_source="Created by POS", verified_on=now_datetime(), last_error=None, mobile_normalized=local.normalized,
				last_attempt_on=now_datetime(), next_retry_on=None, **_synced(shared_values(marked[0].get("customer_name"),
					marked[0].get("mobile_no"), marked[0].get("email_id"))))
			log_operation("Customer Create", "Success", site=site, message=f"{customer} -> {marked[0]['name']} (found by its marker after a lost answer)")
			commit()
			return _row(site, site_name, "created", remote_customer=marked[0]["name"])

	# 3. Search: the same answer decides for a new customer, a retry and an earlier answer that was lost.
	try:
		decision, rows, reason, every = _find(client, local)
	except RemoteSiteError as e:
		if mapping:
			frappe.db.set_value(MAPPING, mapping.name, {"last_error": _safe(e), "last_attempt_on": now_datetime()}, update_modified=False)
			commit()
		if mapping and mapping.status in (CREATING, UNKNOWN):
			state = "unknown"
		else:
			state = "denied" if isinstance(e, RemotePermissionError) else "unavailable"
		return _row(site, site_name, state, detail=_safe(e))

	if mapping and mapping.status == VERIFY:
		# A person has to decide, even when the business now shows one likely match.
		frappe.db.set_value(MAPPING, mapping.name, {"last_attempt_on": now_datetime()}, update_modified=False)
		commit()
		return _row(site, site_name, "choose", candidates=_candidates(rows or every), detail=mapping.last_error or reason)

	if decision == "link":
		source = "Created by POS" if mapping and mapping.status in (CREATING, UNKNOWN) else "Linked Existing"
		_save_mapping(customer, site, status=LINKED, remote_customer=rows[0]["name"], remote_customer_name=rows[0].get("customer_name"),
			mapping_source=source, verified_on=now_datetime(), last_error=None, mobile_normalized=local.normalized, last_attempt_on=now_datetime(),
			next_retry_on=None, **_synced(shared_values(rows[0].get("customer_name"), rows[0].get("mobile_no"), rows[0].get("email_id"))))
		log_operation("Customer Mapping", "Success", site=site, message=f"{customer} -> {rows[0]['name']} ({source}, mobile {mask(local.normalized)})")
		commit()
		return _row(site, site_name, "linked", remote_customer=rows[0]["name"])

	if decision == "verify":
		_save_mapping(customer, site, status=VERIFY, last_error=reason, mobile_normalized=local.normalized, last_attempt_on=now_datetime())
		log_operation("Customer Mapping", "Failed", site=site, message=f"{customer}: needs verification")
		commit()
		return _row(site, site_name, "choose", candidates=_candidates(rows), detail=reason)

	# 4. Nobody there: create, if this business allows it and is configured for it.
	if not create:
		return _row(site, site_name, "missing")
	return _create(local, conn, client, site_name, mapping)


def _create(local, conn, client, site_name: str, mapping) -> dict:
	customer, site = local.name, conn.name
	try:
		get_connection(site, purpose="create_customer")
	except SanvidhiPOSError as e:
		return _row(site, site_name, "off", detail=str(e))
	if not conn.customer_group or not conn.territory:
		return _row(site, site_name, "not_configured",
			detail=_("Set Customer Group and Territory on the {0} connection before creating customers there.").format(conn.site_name))
	if mapping and (mapping.attempts or 0) >= MAX_CREATE_ATTEMPTS:
		reason = _("{0} attempts to create this customer got no clear answer. A manager should check {1} before trying again.").format(
			mapping.attempts, site_name)
		_save_mapping(customer, site, status=FAILED, last_error=reason, last_attempt_on=now_datetime())
		commit()
		return _row(site, site_name, "failed", detail=reason)

	if mapping:
		_save_mapping(customer, site, status=CREATING, attempts=(mapping.attempts or 0) + 1, last_attempt_on=now_datetime(),
			mobile_normalized=local.normalized, mapping_source="Created by POS")
		commit()
	elif not _claim(customer, site, local.normalized):
		return _row(site, site_name, "creating")

	# Only the shared values, that business's own configured group and territory, and the POS marker in ERPNext's
	# dedicated customer_pos_id field. Nothing business-specific of another business is ever sent.
	payload = {"doctype": "Customer", "customer_name": local.customer_name, "customer_type": "Individual",
		"customer_group": conn.customer_group, "territory": conn.territory, "customer_pos_id": marker(customer, site)}
	if local.mobile_no:
		payload["mobile_no"] = local.mobile_no
	if local.email_id:
		payload["email_id"] = local.email_id
	try:
		remote = client.insert(payload, operation="Customer Create")
	except RemoteSiteError as e:
		status = UNKNOWN if e.outcome_unknown else FAILED
		_save_mapping(customer, site, status=status, last_error=_safe(e), last_attempt_on=now_datetime())
		log_operation("Customer Create", "Failed", site=site, message=f"{customer}: {status}: {e}")
		commit()
		state = "unknown" if status == UNKNOWN else "off" if isinstance(e, RemotePermissionError) else "failed"
		return _row(site, site_name, state, detail=_safe(e))

	created = (remote or {}).get("name")
	try:
		found = client.get_list("Customer", fields=["name", "customer_name", "disabled"], filters={"name": created}, limit=1,
			operation="Customer Lookup") if created else []
	except RemoteSiteError as e:
		_save_mapping(customer, site, status=UNKNOWN, last_error=_safe(e), last_attempt_on=now_datetime())
		commit()
		return _row(site, site_name, "unknown", detail=_safe(e))
	if not found:
		_save_mapping(customer, site, status=UNKNOWN, last_error=_("The business answered, but the new customer could not be read back."),
			last_attempt_on=now_datetime())
		commit()
		return _row(site, site_name, "unknown")
	_save_mapping(customer, site, status=LINKED, remote_customer=created, remote_customer_name=found[0].get("customer_name"),
		mapping_source="Created by POS", verified_on=now_datetime(), last_error=None, next_retry_on=None, source_business="POS",
		**_synced(shared_values(local.customer_name, local.mobile_no, local.email_id)))
	log_operation("Customer Create", "Success", site=site, message=f"{customer} -> {created} (mobile {mask(local.normalized)})")
	commit()
	return _row(site, site_name, "created", remote_customer=created)


def ensure_everywhere(customer: str, sites: list[str], *, create: bool = True, fresh_seconds: int = 0) -> list[dict]:
	"""Find or create the customer on each of the given businesses (callers pass the businesses in the cart).
	One result per business; a failure on one does not undo or stop the others, and running it again only does
	what is missing.

	state: linked, created, choose (a person must confirm who it is), unknown (an earlier create got no answer:
	retry searches first), creating, failed, unavailable, denied, off, not_configured, missing (create=False).

	fresh_seconds: a Linked customer the business confirmed this recently is not read again (the counter's
	retry); checkout passes 0, so every invoice is prepared against a customer read in that same checkout."""
	local = _local(customer)
	names, out = site_names_map(sites), []
	with _customer_lock(customer, local.customer_name):
		commit()
		for site in sites:
			try:
				out.append(_resolve_site(local, site, names.get(site, site), create=create, fresh_seconds=fresh_seconds))
			except (RemoteSiteError, SanvidhiPOSError) as e:
				log_operation("Customer Mapping", "Failed", site=site, message=f"{customer}: {e}")
				commit()
				out.append(_row(site, names.get(site, site), "failed", detail=_safe(e)))
	return out


def create_remote_customer(customer: str, site: str) -> dict:
	"""Create the customer on one business unless it may exist there already (then: the candidates)."""
	mapping = _mapping(customer, site)
	if mapping and mapping.status == LINKED and mapping.remote_customer and mapping.enabled:
		raise SanvidhiPOSError(_("{0} is already linked on {1}.").format(customer, site_names_map([site]).get(site, site)))
	get_connection(site, purpose="create_customer")
	row = ensure_everywhere(customer, [site])[0]
	if row["state"] in ("off", "not_configured") and row["detail"]:
		raise SanvidhiPOSError(row["detail"])
	return {"created": row["state"] == "created", "remote_customer": row["remote_customer"], "candidates": row["candidates"],
		"state": row["state"], "message": row["detail"] if row["state"] == "choose" else row["message"]}


def decide(customer: str, site: str, choice: str) -> dict:
	"""A person resolves Needs Verification on one business: link the chosen customer, or create a new one (NEW)
	because none of the candidates is this person."""
	local = _local(customer)
	site_name = site_names_map([site]).get(site, site)
	with _customer_lock(customer, local.customer_name):
		mapping = _mapping(customer, site)
		if mapping and mapping.status == LINKED and mapping.remote_customer and choice != mapping.remote_customer:
			from sanvidhi_pos.utils.permissions import is_manager

			if not is_manager():
				raise SanvidhiPOSError(_("{0} is already linked on {1}. A manager can change it.").format(local.customer_name, site_name))
		if choice == NEW:
			conn = get_connection(site, purpose="customers")
			log_operation("Customer Verification", "Success", site=site, message=f"{customer}: none of the candidates; create new ({frappe.session.user})")
			return _create(local, conn, _client(conn), site_name, mapping)
		result = map_customer(customer, site, choice, allow_replace=True)
		log_operation("Customer Verification", "Success", site=site, message=f"{customer} -> {choice} chosen by {frappe.session.user}")
		commit()
		return _row(site, site_name, "linked", remote_customer=result["remote_customer"])


def select_remote(sources: list[dict], allowed_sites: set[str]) -> dict:
	"""The cashier chose a customer found only on business sites: the POS site's customer is found by its mobile
	number or created from what the business has, and each business that had exactly one such customer is linked."""
	if not sources:
		raise SanvidhiPOSError(_("Choose a customer."))
	by_site: dict[str, list[str]] = {}
	for s in sources[:10]:
		site = s.get("site_connection")
		if site not in allowed_sites:
			raise frappe.PermissionError(_("Site {0} is not part of your POS profile.").format(site))
		by_site.setdefault(site, []).append(clean_text(s.get("remote_customer"), 140))
	first_site = next(iter(by_site))
	conn = get_connection(first_site, purpose="customers")
	found = SiteClient(conn).get_list("Customer", fields=REMOTE_FIELDS, filters={"name": by_site[first_site][0], "disabled": 0}, limit=1,
		operation="Customer Lookup")
	if not found:
		raise SanvidhiPOSError(_("This customer is no longer available on {0}. Search again.").format(conn.site_name))
	remote = found[0]
	normalized = normalize_mobile(remote.get("mobile_no"))
	local = None
	if normalized:
		same = [r for r in _local_by_mobile(normalized) if names_compatible(r.customer_name, remote.get("customer_name"))]
		local = same[0] if len(same) == 1 else None
	if not local:
		local = create_local_customer(remote.get("customer_name"), remote.get("mobile_no") if normalized else None,
			remote.get("email_id"), mobile_required=False)
	for site, names in by_site.items():
		if len(names) != 1:
			continue  # two customers on one business: resolved later, by a person
		mapping = _mapping(local["name"], site)
		if mapping and mapping.status == LINKED and mapping.remote_customer:
			continue
		try:
			map_customer(local["name"], site, names[0])
		except (RemoteSiteError, SanvidhiPOSError) as e:
			log_operation("Customer Mapping", "Failed", site=site, message=f"{local['name']}: {e}")
	commit()
	return {"name": local["name"], "customer_name": local["customer_name"]}


# ------------------------------------------------------------------------------------------------ search for the cashier


def find_customers(query: str | None, sites: list[str]) -> dict:
	"""One result per customer, from this site's customers and the businesses' (by name or mobile number).

	A business's customer belongs to a local customer when their mapping says so, or when both have the same
	normalised mobile number and compatible names. Customers found only on businesses are grouped by mobile number
	and name. Same name without a mobile number is never grouped. Each business is asked with a short timeout; one
	that does not answer is reported, and the others still show."""
	q = clean_text(query, 100)
	names = site_names_map(sites)
	site_status = {s: {"site_connection": s, "site_name": names.get(s, s), "status": "ok", "message": None} for s in sites}
	if len(q) < 2 and not digits_query(q):
		return {"query": q, "results": [], "sites": list(site_status.values())}
	normalized = normalize_mobile(q)
	digits = digits_query(q)

	results: dict[str, dict] = {}

	def local_result(row) -> dict:
		key = f"L:{row.name}"
		if key not in results:
			results[key] = {"key": key, "customer": row.name, "customer_name": row.customer_name, "mobile_no": row.mobile_no,
				"address": row.get("spos_address"), "normalized": normalize_mobile(row.mobile_no), "found": {}, "sources": []}
		return results[key]

	for row in search_local_customers(q, SEARCH_LIMIT):
		local_result(row)
	mapped = {}
	if results:
		for m in frappe.get_all(MAPPING, filters={"customer": ["in", [r["customer"] for r in results.values()]], "site_connection": ["in", sites],
				"enabled": 1}, fields=["customer", "site_connection", "status", "remote_customer"]):
			if m.status == LINKED and m.remote_customer:
				results[f"L:{m.customer}"]["found"][m.site_connection] = "linked"
				mapped[(m.site_connection, m.remote_customer)] = m.customer

	remote_only: list[dict] = []
	for site in sites:
		try:
			conn = get_connection(site, purpose="customers")
			client = _client(conn, SEARCH_TIMEOUT)
			if normalized:
				rows = _remote_rows(client, normalized=normalized, limit=SEARCH_LIMIT * 2)
			elif digits:
				rows = _remote_rows(client, digits=digits, limit=SEARCH_LIMIT)
			else:
				rows = _remote_rows(client, like=q, limit=SEARCH_LIMIT)
		except SanvidhiPOSError:
			site_status[site].update(status="off", message=_("Customer lookup is off for {0}.").format(names.get(site, site)))
			continue
		except RemoteSiteError as e:
			site_status[site].update(status="unavailable", message=_("{0} did not answer. Results from it are missing.").format(names.get(site, site)))
			log_operation("Customer Lookup", "Failed", site=site, message=_safe(e))
			continue
		owners = dict(frappe.get_all(MAPPING, filters={"site_connection": site, "remote_customer": ["in", [r["name"] for r in rows] or [""]],
			"status": LINKED, "enabled": 1}, fields=["remote_customer", "customer"], as_list=True))
		for r in rows:
			owner = mapped.get((site, r["name"])) or owners.get(r["name"])
			if owner:
				if f"L:{owner}" not in results:
					row = frappe.db.get_value("Customer", {"name": owner, "disabled": 0}, ["name", "customer_name", "mobile_no", "spos_address"], as_dict=True)
					if not row:
						continue  # mapped to a customer this site no longer uses
					local_result(row)
				results[f"L:{owner}"]["found"][site] = "linked"
			else:
				# by number: a local customer with the same normalised mobile and a compatible name
				r_norm = normalize_mobile(r.get("mobile_no"))
				if r_norm:
					same = [x for x in results.values() if x["customer"] and x["normalized"] == r_norm and names_compatible(x["customer_name"], r.get("customer_name"))]
					if not same:
						same_local = [x for x in _local_by_mobile(r_norm, 5) if names_compatible(x.customer_name, r.get("customer_name"))]
						if len(same_local) == 1:
							same = [local_result(same_local[0])]
					if len(same) == 1:
						owner = same[0]["customer"]
				if owner:
					results[f"L:{owner}"]["found"].setdefault(site, "found")
				else:
					remote_only.append({**r, "site_connection": site})

	# Customers only on businesses: one result per person (same normalised number and compatible names).
	for r in remote_only:
		r_norm = normalize_mobile(r.get("mobile_no"))
		group = None
		if r_norm:
			group = next((x for x in results.values() if not x["customer"] and x["normalized"] == r_norm
				and names_compatible(x["customer_name"], r.get("customer_name"))), None)
		if not group:
			key = f"R:{r['site_connection']}:{r['name']}"
			group = results[key] = {"key": key, "customer": None, "customer_name": r.get("customer_name"), "mobile_no": r.get("mobile_no"),
				"address": None, "normalized": r_norm, "found": {}, "sources": []}
		group["sources"].append({"site_connection": r["site_connection"], "remote_customer": r["name"]})
		group["found"][r["site_connection"]] = "verify" if r["site_connection"] in group["found"] else "found"

	out = []
	for entry in list(results.values())[: SEARCH_LIMIT * 2]:
		entry["sites"] = [{"site_connection": s, "site_name": names.get(s, s),
			"state": entry["found"].get(s) or ("unknown" if site_status[s]["status"] != "ok" else "missing")} for s in sites]
		entry.pop("found")
		entry.pop("normalized")
		out.append(entry)
	return {"query": q, "results": out, "sites": list(site_status.values())}


# ------------------------------------------------------------------------------------------------ checkout


def resolve_remote_customer(customer: str | None, conn) -> str:
	"""The customer to put on this site's invoice, or raise CustomerMappingRequired. Only a Linked mapping with a
	customer ID is used; without a customer, the business's configured walk-in customer."""
	if not customer:
		if not conn.walk_in_customer:
			raise CustomerMappingRequired(_("No customer selected and {0} has no walk-in customer configured. Ask a manager to set one on the connection.").format(conn.site_name))
		return conn.walk_in_customer
	row = frappe.db.get_value(MAPPING, {"customer": customer, "site_connection": conn.name}, ["status", "remote_customer", "enabled"], as_dict=True)
	if row and row.enabled and row.status == LINKED and row.remote_customer:
		return row.remote_customer
	state = {CREATING: "unknown", UNKNOWN: "unknown", FAILED: "failed", VERIFY: "choose", PENDING: "pending", UNAVAILABLE: "unavailable",
		NO_PERMISSION: "denied", DISABLED: "disabled"}.get(row.status if row and row.enabled else None)
	if state:
		raise CustomerMappingRequired(_message(state, conn.site_name))
	raise CustomerMappingRequired(_("Customer {0} is not linked to a customer on {1}. Link or create it first.").format(customer, conn.site_name))


def verify_walk_in(client, conn) -> None:
	"""The walk-in customer configured for this business exists there and is enabled."""
	name = resolve_remote_customer(None, conn)
	found = client.get_list("Customer", fields=["name", "disabled"], filters={"name": name}, limit=1, operation="Customer Lookup")
	if not found or found[0].get("disabled"):
		raise CustomerMappingRequired(_("The walk-in customer set for {0} does not exist there or is disabled. Ask a manager to fix the connection.").format(
			conn.site_name))


def check_walk_in(site: str) -> dict:
	"""A sale without a customer on this business: its configured walk-in customer, read on the business. Ready
	(walk_in) only when it exists there and is enabled; nothing is ever created for a walk-in sale."""
	site_name = site_names_map([site]).get(site, site)
	try:
		conn = get_connection(site, purpose="invoice")
	except SanvidhiPOSError as e:
		return _row(site, site_name, "off", detail=str(e), message=_("{0} cannot take invoices from the POS right now. Ask a manager.").format(site_name))
	if not conn.walk_in_customer:
		return _row(site, site_name, "not_configured",
			message=_("{0} has no walk-in customer configured. Ask a manager, or choose a customer.").format(site_name))
	try:
		found = _client(conn, SEARCH_TIMEOUT).get_list("Customer", fields=["name", "disabled"], filters={"name": conn.walk_in_customer}, limit=1,
			operation="Customer Lookup")
	except RemoteSiteError as e:
		state = "denied" if isinstance(e, RemotePermissionError) else "unavailable"
		return _row(site, site_name, state, detail=_safe(e))
	if not found or found[0].get("disabled"):
		return _row(site, site_name, "not_configured",
			message=_("The walk-in customer set for {0} does not exist there or is disabled. Ask a manager, or choose a customer.").format(site_name))
	return _row(site, site_name, "walk_in")


def parse_sources(value) -> list[dict]:
	if isinstance(value, str):
		value = json.loads(value or "[]")
	return [s for s in (value or []) if isinstance(s, dict)]
