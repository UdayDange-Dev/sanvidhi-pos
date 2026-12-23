# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Unified customer master: customers exchanged between the POS and every business site that switched it on.

The POS site's own Customer is the one logical customer. Each business keeps its own Customer, linked through one
`Sanvidhi Customer Mapping` per business (unique customer + business, and unique business + business customer).

Which businesses take part
	A business takes part only when its connection has Customer Lookup and Automatic Customer Sync switched on.
	New and changed customers flow between the POS and those businesses. Customers from before a business switched
	it on (`auto_customer_sync_since`) are not pushed automatically: that is the manager's separate bulk sync.

Business -> POS (never writes to the business)
	A webhook from the business (signed, see utils/webhook.py) queues a `Sanvidhi Customer Sync Event`; a background
	job reads the customer from that business and processes it. Every 15 minutes the changes since the last check
	are read again (with an overlap), so a lost webhook is caught; once a day every customer is compared (full check).
	A manager's "Sync Customers" imports a business's customers into the POS without pushing them anywhere.

POS -> businesses
	A customer created or renamed in the POS is queued for each taking-part business. The job finds the customer
	there (marker, mobile, name) and links it, or creates it when nothing could be the same person and the business
	allows it (customer_service). A failure on one business never touches another; only that business is retried,
	with exponential back-off, and after the connection's maximum attempts a manager retries by hand.

What is shared, and what is not
	Shared: the customer's name, mobile number and email. Only the name is ever written to a business. Mobile and
	email live on ERPNext's Contact; a change of either, on either side, is shown to a manager and never written to
	a Contact. Everything else (customer group, territory, tax category, GSTIN, credit limit, accounts, price lists,
	addresses, contacts) belongs to each business and is never copied from one business to another.

Matching a customer new to the POS
	By normalised mobile number first; one POS customer with that number and a compatible name, no different email and
	no different GSTIN on its other businesses, is the same person. Several, another name, another email, another GSTIN,
	or a POS customer already linked to a different customer of that business: a manager decides. A name alone never
	matches. A customer without a mobile number is imported into the POS but not linked or pushed anywhere else.

Conflicts
	Each mapping keeps the values both sides last agreed on (`synced_values`). A side changed a field when its value
	differs from that; when both changed the same field to different values, nothing is overwritten and the manager
	sees the last agreed, POS and business values.
"""

import json

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now_datetime, validate_email_address

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.integrations.site_registry import get_connection, site_names_map
from sanvidhi_pos.services import customer_service as cs
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit, rollback
from sanvidhi_pos.utils.exceptions import (
	MappingExistsError,
	RemoteServerError,
	RemoteSiteError,
	RemoteValidationError,
	SanvidhiPOSError,
)
from sanvidhi_pos.utils.phone import mask, names_compatible, normalize_mobile

MAPPING = cs.MAPPING
RUN, EVENT, CONNECTION = "Sanvidhi Customer Sync Run", "Sanvidhi Customer Sync Event", "Sanvidhi Site Connection"
LINKED, CREATING, UNKNOWN, FAILED, VERIFY = cs.LINKED, cs.CREATING, cs.UNKNOWN, cs.FAILED, cs.VERIFY
PENDING, UNAVAILABLE, NO_PERMISSION, DISABLED = cs.PENDING, cs.UNAVAILABLE, cs.NO_PERMISSION, cs.DISABLED
RETRY_STATES = (PENDING, UNAVAILABLE, NO_PERMISSION, UNKNOWN, FAILED)
SHARED = ("customer_name", "mobile", "email")
CONTACT_FIELDS = ("mobile", "email")  # on ERPNext's Contact: shown to a manager, never written
BUSINESS_WRITABLE = frozenset({"customer_name"})  # the only field the POS ever changes on an existing business customer
BASE_FIELDS = ["name", "customer_name", "customer_type", "mobile_no", "email_id", "disabled", "modified", "customer_pos_id"]
OVERLAP_MINUTES = 10
DEFAULT_PAGE_SIZE = 200
BASE_BACKOFF_MINUTES = 5
MAX_BACKOFF_MINUTES = 360
DEFAULT_MAX_ATTEMPTS = 5
LOCK_WAIT_SECONDS = 5
NEW = "__new__"
IGNORE = "__ignore__"


# ------------------------------------------------------------------------------------------------ pure rules


def diff(a: dict, b: dict | None) -> list[str]:
	"""Shared fields whose values differ."""
	b = b or {}
	return [f for f in SHARED if (a or {}).get(f) != b.get(f)]


def backoff_minutes(attempts: int) -> int:
	"""5, 15, 45, 135, then at most 6 hours between attempts."""
	return min(BASE_BACKOFF_MINUTES * 3 ** max(cint(attempts) - 1, 0), MAX_BACKOFF_MINUTES)


def classify(remote: dict, by_mobile: list[dict], by_name: list[dict]) -> tuple[str, dict | None, str | None]:
	"""Decide what a business customer new to the POS is. remote: shared values plus `gstin`.
	by_mobile: POS customers with the same normalised mobile; by_name: POS customers with the same name. Each POS
	customer: name, customer_name, email (lower case), gstins (on its other businesses), linked_here (already linked to
	another customer of this business).

	('link', customer, None) | ('create', None, None) | ('verify', None, reason)"""
	if remote.get("mobile"):
		if not by_mobile:
			unnumbered = [c for c in by_name if not c.get("mobile")]
			if unnumbered:
				return "verify", None, _("A POS customer has the same name and no mobile number to confirm it.")
			return "create", None, None
		if len(by_mobile) > 1:
			return "verify", None, _("More than one POS customer has this mobile number.")
		local = by_mobile[0]
		if not names_compatible(local.get("customer_name"), remote.get("customer_name")):
			return "verify", None, _("A POS customer has this mobile number under another name.")
		if remote.get("gstin") and local.get("gstins") and remote["gstin"] not in local["gstins"]:
			return "verify", None, _("The GSTIN differs from the one this customer has on another business.")
		if remote.get("email") and local.get("email") and remote["email"] != local["email"]:
			return "verify", None, _("The email differs from the POS customer's.")
		if local.get("linked_here"):
			return "verify", None, _("This POS customer is already linked to another customer of this business (a possible duplicate there).")
		return "link", local, None
	if by_name:
		return "verify", None, _("A POS customer has the same name. Without a mobile number this cannot be confirmed.")
	return "create", None, None


def reconcile_fields(synced: dict, local: dict, remote: dict) -> tuple[dict, dict]:
	"""Per shared field, after the business's values were read: what to take into the POS, and what a manager must
	see. Only the name is ever taken; mobile and email changes are always shown, never applied."""
	take, conflicts = {}, {}
	for f in SHARED:
		if remote.get(f) == synced.get(f):
			continue  # the business did not change it
		entry = {"last": synced.get(f), "pos": local.get(f), "business": remote.get(f)}
		if f in CONTACT_FIELDS:
			if local.get(f) != remote.get(f):
				conflicts[f] = {**entry, "kind": "business_contact_change"}
			continue
		if local.get(f) != synced.get(f) and local.get(f) != remote.get(f):
			conflicts[f] = {**entry, "kind": "both_changed"}
			continue
		take[f] = remote.get(f)
	return take, conflicts


# ------------------------------------------------------------------------------------------------ helpers


def _settings_page_size() -> int:
	return max(20, min(cint(frappe.db.get_single_value("Sanvidhi POS Settings", "sync_page_size")) or DEFAULT_PAGE_SIZE, 500))


def taking_part(exclude: str | None = None) -> list[dict]:
	"""Businesses exchanging customers automatically."""
	rows = frappe.get_all(CONNECTION, filters={"enabled": 1, "customer_sync_enabled": 1, "auto_customer_sync": 1},
		fields=["name", "site_name", "auto_customer_sync_since", "allow_customer_creation", "max_retry_attempts"])
	return [r for r in rows if r.name != exclude]


def _enqueue(method: str, job_id: str, **kwargs) -> None:
	"""Background job, after the current transaction commits; one job per id at a time."""
	frappe.enqueue(f"sanvidhi_pos.services.customer_sync_service.{method}", queue="long", job_id=job_id, deduplicate=True,
		enqueue_after_commit=True, timeout=3600, **kwargs)


def _fmt(value) -> str | None:
	return get_datetime(value).strftime("%Y-%m-%d %H:%M:%S.%f") if value else None


def _loads(value) -> dict:
	if not value:
		return {}
	if isinstance(value, dict):
		return value
	try:
		data = json.loads(value)
	except ValueError:
		return {}
	return data if isinstance(data, dict) else {}


def _local_shared(customer: str) -> dict:
	row = frappe.db.get_value("Customer", customer, ["customer_name", "mobile_no", "email_id"], as_dict=True) or {}
	return cs.shared_values(row.get("customer_name"), row.get("mobile_no"), row.get("email_id"))


def _remote_shared(row: dict) -> dict:
	return cs.shared_values(row.get("customer_name"), row.get("mobile_no"), row.get("email_id"))


def _gstin(row: dict) -> str | None:
	return (str(row.get("gstin") or "").strip().upper() or None)


def _fields(conn, client) -> list[str]:
	"""The Customer fields to read from this business: GSTIN only where the business has it (India Compliance)."""
	key = f"sanvidhi_pos:customer_sync_fields:{conn.name}"
	cached = frappe.cache.get_value(key)
	if cached:
		return cached
	fields = BASE_FIELDS + ["gstin"]
	try:
		client.get_list("Customer", fields=fields, limit=1, operation="Customer Sync")
	except (RemoteValidationError, RemoteServerError) as e:
		# Only "no such field" means the business has no GSTIN field; any other failure is raised as it is.
		if isinstance(e, RemoteServerError) and "gstin" not in str(e).lower():
			raise
		fields = BASE_FIELDS
	frappe.cache.set_value(key, fields, expires_in_sec=3600)
	return fields


def _as_system() -> None:
	"""Background jobs queued by the webhook start as Guest (no login): they act as the system user, as every
	other scheduled job of this app does. Writes still go only through the rules in this module."""
	if frappe.session.user in (None, "", "Guest"):
		frappe.set_user("Administrator")


def _lock(key: str):
	from sanvidhi_pos.utils.locks import transaction_guard

	return transaction_guard(f"customer-sync:{key}", wait=LOCK_WAIT_SECONDS)


def _undo(savepoint: str) -> None:
	"""Undo one customer's partial work: back to its savepoint, or (after a commit released it) the open transaction."""
	try:
		frappe.db.rollback(save_point=savepoint)
	except Exception:
		rollback()


def _set_mapping(name: str, values: dict) -> None:
	frappe.db.set_value(MAPPING, name, values, update_modified=True)


def _merge_conflict(mapping, conflicts: dict) -> str | None:
	"""The mapping's open conflicts after this check: new ones added, fields that agree again removed."""
	current = _loads(mapping.get("conflict")).get("fields", {})
	current.update(conflicts)
	if not current:
		return None
	return json.dumps({"fields": current, "detected_on": str(now_datetime())}, sort_keys=True, default=str)


def _may_push(remote_modified, source_site: str | None, target) -> bool:
	"""A change is pushed to a business only when it happened after that business (and its source business) switched
	automatic sync on. Older customers are moved only by the manager's bulk sync."""
	if not target.auto_customer_sync_since:
		return False
	when = get_datetime(remote_modified) if remote_modified else now_datetime()
	if when < get_datetime(target.auto_customer_sync_since):
		return False
	if source_site:
		since = frappe.db.get_value(CONNECTION, source_site, ["auto_customer_sync", "auto_customer_sync_since"], as_dict=True)
		if not since or not since.auto_customer_sync or not since.auto_customer_sync_since or when < get_datetime(since.auto_customer_sync_since):
			return False
	return True


def queue_push(customer: str, *, exclude: str | None = None, changed_at=None, source_site: str | None = None) -> list[str]:
	"""Queue the customer for every taking-part business (except the one the change came from). Customers without
	a mobile number are never pushed (no safe way to find them there)."""
	if not normalize_mobile(frappe.db.get_value("Customer", customer, "mobile_no")):
		return []
	queued = []
	for target in taking_part(exclude=exclude):
		if not _may_push(changed_at, source_site, target):
			continue
		mapping = cs._mapping(customer, target.name)
		if not mapping:
			cs._save_mapping(customer, target.name, status=PENDING, attempts=0, next_retry_on=now_datetime(),
				source_business=source_site or "POS", mobile_normalized=normalize_mobile(frappe.db.get_value("Customer", customer, "mobile_no")))
		elif mapping.status in (VERIFY, DISABLED):
			continue  # a person decides first
		_enqueue("push_customer", f"spos-cust-push::{customer}::{target.name}", customer=customer, site=target.name)
		queued.append(target.name)
	return queued


# ------------------------------------------------------------------------------------------------ POS -> businesses


def _after_push(customer: str, site: str, row: dict, max_attempts: int) -> str:
	"""Record a push result on the mapping: retry time for temporary failures, nothing for decided ones."""
	state = row["state"]
	mapping = cs._mapping(customer, site)
	if state in ("linked", "created"):
		return state
	if not mapping:
		if state not in ("unavailable", "denied", "off", "not_configured", "failed"):
			return state
		cs._save_mapping(customer, site, status=PENDING, attempts=0)
		mapping = cs._mapping(customer, site)
	if mapping.status == LINKED:
		return state  # a known link that could not be read now stays Linked (checkout reads it again anyway)
	attempts = cint(mapping.attempts) + (0 if state in ("unknown", "failed") else 1)  # _create counts its own tries
	values = {"last_error": cs._safe(row.get("detail") or row.get("message") or state), "last_attempt_on": now_datetime(), "attempts": attempts}
	if state == "unavailable":
		values["status"] = UNAVAILABLE
	elif state == "denied":
		values["status"] = NO_PERMISSION
	elif state in ("off", "not_configured"):
		values.update(status=FAILED, next_retry_on=None, last_error=_("Blocked: {0}").format(values["last_error"]))
		_set_mapping(mapping.name, values)
		return state
	elif state in ("choose", "disabled"):
		values["next_retry_on"] = None
		_set_mapping(mapping.name, values)
		return state
	if attempts >= max_attempts:
		values["next_retry_on"] = None  # exhausted: a manager retries (Retry Failed)
		values["status"] = values.get("status", mapping.status) if state != "unknown" else UNKNOWN
		if values["status"] in (PENDING, UNAVAILABLE, NO_PERMISSION):
			values["status"] = FAILED
	else:
		values["next_retry_on"] = add_to_date(now_datetime(), minutes=backoff_minutes(attempts))
	_set_mapping(mapping.name, values)
	return state


def push_customer(customer: str, site: str, manual: bool = False) -> str:
	"""Background job: bring one POS customer to one business. Linked: send a renamed name; not linked: find, link
	or create it there (customer_service). Never creates twice: the mapping claim, the lock and the marker."""
	_as_system()
	try:
		conn = get_connection(site, purpose="customers")
	except SanvidhiPOSError:
		return "off"
	if not conn.auto_customer_sync and not manual:
		return "off"
	if not frappe.db.exists("Customer", customer):
		return "missing"
	local = cs._local(customer)
	if not local.normalized:
		return "no_mobile"
	max_attempts = cint(conn.max_retry_attempts) or DEFAULT_MAX_ATTEMPTS
	site_name = conn.site_name
	try:
		with cs._customer_lock(customer, local.customer_name):
			commit()
			mapping = cs._mapping(customer, site)
			if mapping and mapping.status == LINKED and mapping.remote_customer:
				return _push_update(local, mapping, conn)
			if mapping and mapping.status in (VERIFY, DISABLED):
				return "choose" if mapping.status == VERIFY else "disabled"
			row = cs._resolve_site(local, site, site_name, create=bool(conn.allow_customer_creation))
			if row["state"] == "missing":
				row = {**row, "state": "off", "detail": _("{0} does not allow the POS to create customers.").format(site_name)}
			result = _after_push(customer, site, row, max_attempts)
			commit()
			return result
	except cs.CustomerBusyError:
		mapping = cs._mapping(customer, site)
		if mapping and mapping.status != LINKED:
			_set_mapping(mapping.name, {"next_retry_on": add_to_date(now_datetime(), minutes=1)})
			commit()
		return "busy"


def _push_update(local, mapping, conn) -> str:
	"""A linked customer changed in the POS: send its new name. Mobile and email are shown to a manager instead."""
	synced = _loads(mapping.synced_values)
	current = cs.shared_values(local.customer_name, local.mobile_no, local.email_id)
	if not synced:
		return "unchanged"  # no agreed values yet: the next check of that business records them
	changed = diff(current, synced)
	if not changed:
		return "unchanged"
	client = SiteClient(conn)
	try:
		found = client.get_list("Customer", fields=BASE_FIELDS, filters={"name": mapping.remote_customer}, limit=1, operation="Customer Sync")
	except RemoteSiteError as e:
		_set_mapping(mapping.name, {"last_error": cs._safe(e), "last_attempt_on": now_datetime()})
		commit()
		return "unavailable"
	if not found:
		_set_mapping(mapping.name, {"status": VERIFY, "last_error": _("The linked customer no longer exists on {0}.").format(conn.site_name)})
		commit()
		return "choose"
	remote = _remote_shared(found[0])
	conflicts = {}
	for f in changed:
		if f in CONTACT_FIELDS:
			if current.get(f) != remote.get(f):
				conflicts[f] = {"last": synced.get(f), "pos": current.get(f), "business": remote.get(f), "kind": "pos_contact_change"}
			continue
		if remote.get(f) != synced.get(f) and remote.get(f) != current.get(f):
			conflicts[f] = {"last": synced.get(f), "pos": current.get(f), "business": remote.get(f), "kind": "both_changed"}
	new_synced = dict(synced)
	values = {}
	if "customer_name" in changed and "customer_name" not in conflicts and remote.get("customer_name") != current.get("customer_name"):
		update = {"customer_name": local.customer_name}
		assert set(update) <= BUSINESS_WRITABLE
		try:
			client.set_value("Customer", mapping.remote_customer, update, operation="Customer Sync")
		except RemoteSiteError as e:
			attempts = cint(mapping.attempts) + 1
			_set_mapping(mapping.name, {"last_error": cs._safe(e), "last_attempt_on": now_datetime(), "attempts": attempts})
			commit()
			return "unavailable"
		new_synced["customer_name"] = current["customer_name"]
		values["remote_customer_name"] = local.customer_name
	elif "customer_name" in changed and remote.get("customer_name") == current.get("customer_name"):
		new_synced["customer_name"] = current["customer_name"]
	values.update(synced_values=json.dumps(new_synced, sort_keys=True), last_synced_on=now_datetime(), sync_version=cint(mapping.sync_version) + 1,
		conflict=_merge_conflict(mapping, conflicts), last_error=None)
	_set_mapping(mapping.name, values)
	log_operation("Customer Sync", "Success", site=conn.name, message=f"{local.name}: sent {', '.join(changed)} (conflicts: {', '.join(conflicts) or 'none'})")
	commit()
	return "conflict" if conflicts else "updated"


# ------------------------------------------------------------------------------------------------ businesses -> POS


def _candidates(customers: list[str]) -> list[dict]:
	"""POS customers a manager may pick, with masked mobiles."""
	if not customers:
		return []
	rows = frappe.get_all("Customer", filters={"name": ["in", customers[:10]]}, fields=["name", "customer_name", "mobile_no", "email_id"])
	return [{"customer": r.name, "customer_name": r.customer_name, "mobile": mask(normalize_mobile(r.mobile_no)), "email": r.email_id} for r in rows]


def _pos_side(site: str, remote: dict) -> tuple[list[dict], list[dict]]:
	"""POS customers that could be this business customer: same mobile, and same name."""

	def describe(rows):
		out = []
		for r in rows:
			maps = frappe.get_all(MAPPING, filters={"customer": r.name}, fields=["site_connection", "status", "remote_customer", "remote_gstin"])
			out.append({"name": r.name, "customer_name": r.customer_name, "email": (r.email_id or "").strip().lower() or None,
				"mobile": normalize_mobile(r.mobile_no), "gstins": {m.remote_gstin for m in maps if m.remote_gstin},
				"linked_here": any(m.site_connection == site and m.status == LINKED and m.remote_customer for m in maps)})
		return out

	by_mobile = cs._local_by_mobile(remote["mobile"]) if remote.get("mobile") else []
	by_name = frappe.get_all("Customer", filters={"disabled": 0, "customer_name": remote.get("customer_name") or ""},
		fields=["name", "customer_name", "mobile_no", "email_id"], limit=10) if remote.get("customer_name") else []
	return describe(by_mobile), describe(by_name)


def _create_local(conn, row: dict) -> str:
	"""A business customer new to the POS becomes a POS customer: shared values only, this site's own group and
	territory. The business's group, territory, tax data and addresses stay on the business."""
	selling = frappe.get_cached_doc("Selling Settings")
	email = (row.get("email_id") or "").strip() or None
	if email and not validate_email_address(email):
		email = None
	normalized = normalize_mobile(row.get("mobile_no"))
	doc = frappe.get_doc({
		"doctype": "Customer",
		"customer_name": cs.shared_values(row.get("customer_name"), None, None)["customer_name"] or row["name"],
		"customer_type": row.get("customer_type") if row.get("customer_type") in ("Individual", "Company", "Partnership") else "Individual",
		"customer_group": selling.customer_group or frappe.db.get_value("Customer Group", {"is_group": 0}, "name"),
		"territory": selling.territory or frappe.db.get_value("Territory", {"is_group": 0}, "name"),
		"mobile_no": row.get("mobile_no") if normalized else None,
		"email_id": email,
		"spos_source": conn.name,
	})
	doc.flags.spos_sync_internal = True
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name


def _link_remote(local_customer: str, conn, row: dict, *, source: str, imported: bool) -> None:
	remote = _remote_shared(row)
	cs._save_mapping(local_customer, conn.name, status=LINKED, remote_customer=row["name"], remote_customer_name=row.get("customer_name"),
		mapping_source="Imported from Business" if imported else "Linked Existing", verified_on=now_datetime(), last_error=None,
		mobile_normalized=remote.get("mobile"), source_business=conn.name, remote_modified=row.get("modified"), remote_gstin=_gstin(row),
		sync_version=1, next_retry_on=None, attempts=0, conflict=None, **cs._synced(remote))
	log_operation("Customer Sync", "Success", site=conn.name,
		message=f"{local_customer} <- {row['name']} ({'imported' if imported else 'linked'} via {source}, mobile {mask(remote.get('mobile'))})")


def process_remote(conn, row: dict, *, source: str, fan_out: bool) -> tuple[str, dict]:
	"""One business customer, as just read from that business. Returns (outcome, info):
	imported, mapped, updated, unchanged, conflict, verify (info: reason, candidates), skipped."""
	site = conn.name
	if conn.walk_in_customer and row["name"] == conn.walk_in_customer:
		return "skipped", {"reason": _("The business's walk-in customer is never imported or linked.")}
	mapping = frappe.db.get_value(MAPPING, {"site_connection": site, "remote_customer": row["name"]}, cs.MAPPING_FIELDS + ["customer"], as_dict=True)
	if mapping:
		return _update_existing(conn, mapping, row, fan_out=fan_out)

	# A customer the POS created there whose answer was lost: its marker says which POS customer it is.
	pos_id = row.get("customer_pos_id") or ""
	if pos_id.startswith(cs.MARKER_PREFIX):
		for m in frappe.get_all(MAPPING, filters={"site_connection": site, "status": ["in", [CREATING, UNKNOWN, PENDING, FAILED]]},
				fields=["name", "customer"]):
			if cs.marker(m.customer, site) == pos_id:
				_link_remote(m.customer, conn, row, source=source, imported=False)
				frappe.db.set_value(MAPPING, m.name, "mapping_source", "Created by POS", update_modified=False)
				return "mapped", {"customer": m.customer}

	remote = {**_remote_shared(row), "gstin": _gstin(row)}
	if row.get("disabled"):
		return "skipped", {"reason": _("Disabled on the business.")}
	with _lock(f"mobile:{remote['mobile']}" if remote.get("mobile") else f"remote:{site}:{row['name']}"):
		if frappe.db.exists(MAPPING, {"site_connection": site, "remote_customer": row["name"]}):
			return "unchanged", {}  # another worker took it meanwhile
		by_mobile, by_name = _pos_side(site, remote)
		decision, local, reason = classify(remote, by_mobile, by_name)
		if decision == "verify":
			return "verify", {"reason": reason, "candidates": _candidates([c["name"] for c in (by_mobile or by_name)])}
		savepoint = "spos_customer_import"
		frappe.db.savepoint(savepoint)
		try:
			if decision == "link":
				_link_remote(local["name"], conn, row, source=source, imported=False)
				customer, outcome = local["name"], "mapped"
			else:
				customer = _create_local(conn, row)
				_link_remote(customer, conn, row, source=source, imported=True)
				outcome = "imported"
		except (MappingExistsError, frappe.DuplicateEntryError, frappe.UniqueValidationError):
			frappe.db.rollback(save_point=savepoint)
			return "unchanged", {}
		commit()
	if fan_out and remote.get("mobile"):
		queue_push(customer, exclude=site, changed_at=row.get("modified"), source_site=site)
	return outcome, {"customer": customer}


def _update_existing(conn, mapping, row: dict, *, fan_out: bool) -> tuple[str, dict]:
	site = conn.name
	base = {"remote_modified": row.get("modified"), "remote_customer_name": row.get("customer_name"), "remote_gstin": _gstin(row),
		"last_synced_on": now_datetime()}
	if row.get("disabled"):
		if mapping.status == LINKED:
			_set_mapping(mapping.name, {**base, "status": DISABLED, "last_error": _("Disabled on {0}.").format(conn.site_name)})
			log_operation("Customer Sync", "Info", site=site, message=f"{mapping.customer}: disabled on the business")
			commit()
			return "updated", {"customer": mapping.customer}
		return "unchanged", {"customer": mapping.customer}
	if mapping.status == DISABLED:
		base.update(status=LINKED, last_error=None, verified_on=now_datetime())
	elif mapping.status != LINKED:
		return "skipped", {"customer": mapping.customer, "reason": _("The mapping is {0}.").format(mapping.status)}

	synced = _loads(mapping.synced_values)
	remote = _remote_shared(row)
	if not synced:
		_set_mapping(mapping.name, {**base, **cs._synced(remote)})  # first check after linking: record the agreed values
		commit()
		return "unchanged", {"customer": mapping.customer}
	local = _local_shared(mapping.customer)
	take, conflicts = reconcile_fields(synced, local, remote)
	new_synced = dict(synced)
	if "customer_name" in take and take["customer_name"]:
		doc = frappe.get_doc("Customer", mapping.customer)
		if doc.customer_name != take["customer_name"]:
			doc.customer_name = take["customer_name"]
			doc.flags.spos_sync_internal = True
			doc.flags.ignore_permissions = True
			doc.save()
		new_synced["customer_name"] = take["customer_name"]
	for f in SHARED:  # fields that agree again need no review
		if local.get(f) == remote.get(f):
			new_synced[f] = remote.get(f)
	open_conflicts = {k: v for k, v in _loads(mapping.conflict).get("fields", {}).items() if local.get(k) != remote.get(k)}
	open_conflicts.update(conflicts)
	values = {**base, "synced_values": json.dumps(new_synced, sort_keys=True),
		"conflict": json.dumps({"fields": open_conflicts, "detected_on": str(now_datetime())}, sort_keys=True, default=str) if open_conflicts else None}
	if take or new_synced != synced:
		values["sync_version"] = cint(mapping.sync_version) + 1
	_set_mapping(mapping.name, values)
	if take:
		log_operation("Customer Sync", "Success", site=site, message=f"{mapping.customer}: took {', '.join(take)} from the business")
	if conflicts:
		log_operation("Customer Sync", "Info", site=site, message=f"{mapping.customer}: for review: {', '.join(conflicts)}")
	commit()
	if take and fan_out:
		queue_push(mapping.customer, exclude=site, changed_at=row.get("modified"), source_site=site)
	if conflicts:
		return "conflict", {"customer": mapping.customer}
	return ("updated" if take else "unchanged"), {"customer": mapping.customer}


def _record_review(conn, row: dict, source: str, info: dict) -> None:
	"""A business customer a manager has to decide about, once per business customer and change."""
	key = f"{conn.name}|{row['name']}|{_fmt(row.get('modified')) or ''}"
	if frappe.db.exists(EVENT, {"event_key": key}):
		frappe.db.set_value(EVENT, {"event_key": key}, {"status": "Needs Verification", "last_error": info.get("reason"),
			"candidates": json.dumps(info.get("candidates") or [])}, update_modified=False)
		return
	frappe.get_doc({"doctype": EVENT, "event_key": key, "site_connection": conn.name, "remote_customer": row["name"],
		"remote_modified": row.get("modified"), "source": source, "status": "Needs Verification", "received_on": now_datetime(),
		"processed_on": now_datetime(), "outcome": "verify", "last_error": info.get("reason"),
		"candidates": json.dumps(info.get("candidates") or [])}).insert(ignore_permissions=True)


# ------------------------------------------------------------------------------------------------ webhook events


def queue_event(conn, remote_customer: str, remote_modified: str | None, source: str = "Webhook", sent_at: str | None = None) -> str | None:
	"""One change on a business, processed once (unique event key). None when it was already queued."""
	key = f"{conn.name}|{remote_customer}|{remote_modified or sent_at or ''}"
	if frappe.db.exists(EVENT, {"event_key": key}):
		return None
	frappe.db.savepoint("spos_customer_event")
	try:
		doc = frappe.get_doc({"doctype": EVENT, "event_key": key, "site_connection": conn.name, "remote_customer": remote_customer[:140],
			"remote_modified": get_datetime(remote_modified) if remote_modified else None, "source": source, "status": "Queued",
			"received_on": now_datetime(), "next_retry_on": now_datetime()}).insert(ignore_permissions=True)
	except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
		frappe.db.rollback(save_point="spos_customer_event")
		return None
	_enqueue("process_event", f"spos-cust-event::{doc.name}", event=doc.name)
	return doc.name


def process_event(event: str) -> str:
	"""Background job: read the customer the event names from its business (the event itself is not trusted for
	data) and process it."""
	_as_system()
	ev = frappe.db.get_value(EVENT, event, ["name", "site_connection", "remote_customer", "status", "attempts", "source"], as_dict=True)
	if not ev or ev.status not in ("Queued", "Failed"):
		return ev.status if ev else "missing"
	attempts = cint(ev.attempts) + 1
	frappe.db.set_value(EVENT, event, {"status": "Processing", "attempts": attempts}, update_modified=False)
	commit()
	try:
		conn = get_connection(ev.site_connection, purpose="customers")
		client = SiteClient(conn)
		rows = client.get_list("Customer", fields=_fields(conn, client), filters={"name": ev.remote_customer}, limit=1, operation="Customer Sync")
		if not rows:
			_missing_on_business(conn, ev.remote_customer)
			frappe.db.set_value(EVENT, event, {"status": "Skipped", "outcome": "missing", "processed_on": now_datetime(),
				"last_error": _("The customer no longer exists on the business.")}, update_modified=False)
			commit()
			return "Skipped"
		outcome, info = process_remote(conn, rows[0], source=ev.source or "Webhook", fan_out=True)
	except (RemoteSiteError, SanvidhiPOSError, frappe.ValidationError) as e:
		max_attempts = cint(frappe.db.get_value(CONNECTION, ev.site_connection, "max_retry_attempts")) or DEFAULT_MAX_ATTEMPTS
		dead = attempts >= max_attempts
		rollback()
		frappe.db.set_value(EVENT, event, {"status": "Dead" if dead else "Failed", "last_error": cs._safe(e),
			"next_retry_on": None if dead else add_to_date(now_datetime(), minutes=backoff_minutes(attempts))}, update_modified=False)
		log_operation("Customer Sync", "Failed", site=ev.site_connection, message=f"event {event}: {cs._safe(e)}")
		commit()
		return "Dead" if dead else "Failed"
	values = {"processed_on": now_datetime(), "outcome": outcome, "customer": info.get("customer"), "next_retry_on": None}
	if outcome == "verify":
		values.update(status="Needs Verification", last_error=info.get("reason"), candidates=json.dumps(info.get("candidates") or []))
	else:
		values.update(status="Done", last_error=info.get("reason"))
	frappe.db.set_value(EVENT, event, values, update_modified=False)
	commit()
	return values["status"]


def _missing_on_business(conn, remote_customer: str) -> None:
	mapping = frappe.db.get_value(MAPPING, {"site_connection": conn.name, "remote_customer": remote_customer, "status": LINKED}, ["name", "customer"],
		as_dict=True)
	if mapping:
		_set_mapping(mapping.name, {"status": VERIFY, "last_error": _("The linked customer no longer exists on {0}.").format(conn.site_name)})
		log_operation("Customer Sync", "Failed", site=conn.name, message=f"{mapping.customer}: linked customer missing on the business")


# ------------------------------------------------------------------------------------------------ runs


def _start_run(site: str, run_type: str, user: str | None = None) -> str:
	doc = frappe.get_doc({"doctype": RUN, "run_type": run_type, "site_connection": site, "status": "Running", "started_on": now_datetime(),
		"started_by": user or frappe.session.user}).insert(ignore_permissions=True)
	commit()
	return doc.name


# A run is "Running" until its job finishes it. A run whose job never started (dropped as a duplicate) or died (worker
# killed, timeout) would stay "Running" for ever; such runs are closed once no reconcile job exists for their business.
STALE_RUN_GRACE_MINUTES = 2


def _reconcile_job_id(site: str) -> str:
	return f"spos-cust-reconcile::{site}"


def _job_active(job_id: str) -> bool:
	"""Whether a background job with this id is queued or running. Unknown (queue unreachable) counts as active, so a
	second import is never started blindly."""
	from frappe.utils.background_jobs import is_job_enqueued

	try:
		return bool(is_job_enqueued(job_id))
	except Exception:
		return True


def close_stale_runs(site: str | None = None) -> int:
	"""Mark Failed every run still "Running" after the grace period while no reconcile job is queued or running for its
	business. Its counts so far are kept. Returns how many were closed."""
	filters = {"status": "Running", "started_on": ["<", add_to_date(now_datetime(), minutes=-STALE_RUN_GRACE_MINUTES)]}
	if site:
		filters["site_connection"] = site
	closed = 0
	for r in frappe.get_all(RUN, filters=filters, fields=["name", "site_connection"], order_by="creation asc"):
		if _job_active(_reconcile_job_id(r.site_connection)):
			continue
		frappe.db.set_value(RUN, r.name, {"status": "Failed", "finished_on": now_datetime(),
			"message": _("Interrupted: no sync job was running for this run. Start Sync Customers again if needed.")}, update_modified=False)
		log_operation("Customer Sync", "Failed", site=r.site_connection, message=f"{r.name}: closed, no sync job was running for it")
		closed += 1
	if closed:
		commit()
	return closed


def start_import(site: str, user: str | None = None) -> dict:
	"""Start the manager's Sync Customers for one business, unless one is already running there.

	One start at a time per business (row lock on the connection): a second click, or a click while a scheduled
	reconcile runs, returns the run in progress instead of leaving a run that no job will ever finish."""
	close_stale_runs(site)  # first: it commits, which would release the lock below
	frappe.db.get_value(CONNECTION, site, "name", for_update=True)
	running = frappe.db.get_value(RUN, {"site_connection": site, "status": "Running"}, "name", order_by="creation desc")
	if running or _job_active(_reconcile_job_id(site)):
		return {"site": site, "run": running, "started": False}
	run = _start_run(site, "Import", user)
	_enqueue("reconcile_site", _reconcile_job_id(site), site=site, mode="import", run=run, user=user or frappe.session.user)
	return {"site": site, "run": run, "started": True}


def reconcile_site(site: str, mode: str = "incremental", run: str | None = None, user: str | None = None) -> dict:
	"""Read a business's customers page by page and process each one.

	import: every customer, no pushing (the manager's Sync Customers). incremental: those changed since the last
	check, with an overlap (scheduled every 15 minutes; catches lost webhooks). full: every customer, and linked
	customers the business no longer has are flagged (scheduled daily)."""
	_as_system()
	run_type = {"import": "Import", "incremental": "Incremental", "full": "Full"}[mode]
	run = run or _start_run(site, run_type, user)
	counts = dict.fromkeys(("scanned", "imported", "mapped", "updated", "skipped", "duplicate", "conflicts", "failed"), 0)
	outcome_field = {"imported": "imported", "mapped": "mapped", "updated": "updated", "unchanged": "skipped", "skipped": "skipped",
		"verify": "duplicate", "conflict": "conflicts"}
	status, message, unexpected = "Completed", None, None
	try:
		conn = get_connection(site, purpose="customers")
		if mode == "incremental" and not conn.auto_customer_sync:
			raise SanvidhiPOSError(_("Automatic customer sync is off for {0}.").format(conn.site_name))
		client = SiteClient(conn)
		fields = _fields(conn, client)
		filters, order_by = [], "name asc"
		if mode == "incremental":
			since = conn.customer_sync_watermark or conn.auto_customer_sync_since
			if not since:
				raise SanvidhiPOSError(_("Automatic customer sync has no start time on {0}.").format(conn.site_name))
			filters = [["modified", ">=", _fmt(add_to_date(get_datetime(since), minutes=-OVERLAP_MINUTES))]]
			order_by = "modified asc, name asc"
		page_size, start, newest, seen = _settings_page_size(), 0, None, set()
		while True:
			page = client.get_list("Customer", fields=fields, filters=filters or None, order_by=order_by, limit_start=start, limit=page_size,
				operation="Customer Sync")
			for row in page:
				counts["scanned"] += 1
				seen.add(row["name"])
				if row.get("modified") and (newest is None or get_datetime(row["modified"]) > newest):
					newest = get_datetime(row["modified"])
				frappe.db.savepoint("spos_customer_sync_row")
				try:
					outcome, info = process_remote(conn, row, source="Import" if mode == "import" else "Reconcile", fan_out=mode != "import")
					if outcome == "verify":
						_record_review(conn, row, "Import" if mode == "import" else "Reconcile", info)
				except Exception as e:  # one bad customer never stops the run
					_undo("spos_customer_sync_row")
					outcome = "failed"
					log_operation("Customer Sync", "Failed", site=site, message=f"{row.get('name')}: {cs._safe(e)}")
				counts[outcome_field.get(outcome, "failed")] += 1
				commit()
			if len(page) < page_size:
				break
			start += page_size
		if mode in ("import", "full"):
			counts["updated"] += _flag_missing(conn, client, seen)
		values = {"last_customer_reconcile": now_datetime()}
		if mode == "full":
			values["last_full_customer_reconcile"] = now_datetime()
		if newest and mode != "import" and (not conn.customer_sync_watermark or newest > get_datetime(conn.customer_sync_watermark)):
			values["customer_sync_watermark"] = newest
		frappe.db.set_value(CONNECTION, site, values, update_modified=False)
		if counts["failed"]:
			status = "Partial"
	except (RemoteSiteError, SanvidhiPOSError) as e:
		rollback()
		status, message = "Failed", cs._safe(e)
		log_operation("Customer Sync", "Failed", site=site, message=f"{run_type}: {message}")
	except Exception as e:  # an unexpected error still finishes the run, then surfaces in the job log
		rollback()
		status, message, unexpected = "Failed", _("Stopped by an unexpected error: {0}").format(cs._safe(e)), e
		log_operation("Customer Sync", "Failed", site=site, message=f"{run_type}: {message}")
	frappe.db.set_value(RUN, run, {**counts, "status": status, "message": message, "finished_on": now_datetime()}, update_modified=False)
	commit()
	if unexpected:
		raise unexpected
	return {"run": run, "status": status, "message": message, **counts}


def _flag_missing(conn, client, seen: set[str]) -> int:
	"""After a complete pass: linked customers this business did not list are read once more, one chunk at a time;
	those really gone need a person. Nothing is deleted."""
	linked = frappe.get_all(MAPPING, filters={"site_connection": conn.name, "status": LINKED, "remote_customer": ["is", "set"]},
		pluck="remote_customer")
	unseen = [r for r in linked if r not in seen]
	flagged = 0
	for i in range(0, len(unseen), 100):
		chunk = unseen[i:i + 100]
		present = {r["name"] for r in client.get_list("Customer", fields=["name"], filters={"name": ["in", chunk]}, limit=len(chunk),
			operation="Customer Sync")}
		for remote in chunk:
			if remote not in present:
				_missing_on_business(conn, remote)
				flagged += 1
	commit()
	return flagged


def bulk_push(site: str, user: str | None = None) -> dict:
	"""The manager's historical sync: every POS customer with a mobile number and no link on this business is
	queued for it. Separate from automatic sync, and only by explicit choice."""
	run = _start_run(site, "Bulk Push", user)
	conn = get_connection(site, purpose="customers")
	mapped = set(frappe.get_all(MAPPING, filters={"site_connection": site}, pluck="customer"))
	counts = dict.fromkeys(("scanned", "imported", "skipped"), 0)
	start, page = 0, 500
	while True:
		rows = frappe.get_all("Customer", filters={"disabled": 0}, fields=["name", "spos_mobile_normalized"], order_by="name asc",
			limit_start=start, limit_page_length=page)
		for r in rows:
			counts["scanned"] += 1
			if r.name in mapped or not r.spos_mobile_normalized:
				counts["skipped"] += 1
				continue
			cs._save_mapping(r.name, site, status=PENDING, attempts=0, next_retry_on=now_datetime(), source_business="POS",
				mobile_normalized=r.spos_mobile_normalized)
			_enqueue("push_customer", f"spos-cust-push::{r.name}::{site}", customer=r.name, site=site, manual=True)
			counts["imported"] += 1  # queued
		commit()
		if len(rows) < page:
			break
		start += page
	frappe.db.set_value(RUN, run, {"scanned": counts["scanned"], "skipped": counts["skipped"], "mapped": counts["imported"], "status": "Completed",
		"finished_on": now_datetime(), "message": _("{0} customers queued for {1}.").format(counts["imported"], conn.site_name)}, update_modified=False)
	log_operation("Customer Sync", "Success", site=site, message=f"bulk push queued {counts['imported']} by {user or frappe.session.user}")
	commit()
	return {"run": run, "queued": counts["imported"], "skipped": counts["skipped"]}


# ------------------------------------------------------------------------------------------------ scheduler


def process_due() -> None:
	"""Every 5 minutes: events and pushes whose retry time has come, and runs left "Running" without a job."""
	close_stale_runs()
	now = now_datetime()
	# "is set" first: Frappe compares an empty datetime as the earliest date, which would retry exhausted items forever.
	for ev in frappe.get_all(EVENT, filters=[["status", "in", ["Queued", "Failed"]], ["next_retry_on", "is", "set"], ["next_retry_on", "<=", now]],
			pluck="name", limit=500):
		_enqueue("process_event", f"spos-cust-event::{ev}", event=ev)
	sites = {s.name: s for s in taking_part()}
	if not sites:
		return
	for m in frappe.get_all(MAPPING, filters=[["status", "in", list(RETRY_STATES)], ["next_retry_on", "is", "set"], ["next_retry_on", "<=", now],
			["site_connection", "in", list(sites)], ["enabled", "=", 1]], fields=["customer", "site_connection"], limit=500):
		_enqueue("push_customer", f"spos-cust-push::{m.customer}::{m.site_connection}", customer=m.customer, site=m.site_connection)


def scheduled_incremental() -> None:
	"""Every 15 minutes: changes since the last check on each taking-part business."""
	for site in taking_part():
		_enqueue("reconcile_site", f"spos-cust-reconcile::{site.name}", site=site.name, mode="incremental", user="Administrator")


def scheduled_full() -> None:
	"""Daily: every customer of each taking-part business."""
	for site in taking_part():
		_enqueue("reconcile_site", f"spos-cust-reconcile::{site.name}", site=site.name, mode="full", user="Administrator")


# ------------------------------------------------------------------------------------------------ hooks on this site's Customer


def customer_validate(doc, method=None) -> None:
	doc.spos_mobile_normalized = normalize_mobile(doc.get("mobile_no"))


def customer_after_insert(doc, method=None) -> None:
	doc.flags.spos_insert_seen = True
	if doc.flags.spos_sync_internal or frappe.flags.in_import or frappe.flags.in_migrate:
		return
	if taking_part():
		queue_push(doc.name, changed_at=now_datetime())


def customer_on_update(doc, method=None) -> None:
	"""A customer changed in the POS: its new name goes to the businesses it is linked on; a mobile or email change
	is shown to a manager there (never written to a Contact)."""
	if doc.flags.spos_insert_seen or doc.flags.spos_sync_internal or frappe.flags.in_import or frappe.flags.in_migrate:
		return
	if not any(doc.has_value_changed(f) for f in ("customer_name", "mobile_no", "email_id")):
		return
	sites = taking_part()
	if not sites:
		return
	mappings = {s.name: cs._mapping(doc.name, s.name) for s in sites}
	if any(m is None for m in mappings.values()):
		queue_push(doc.name, changed_at=now_datetime())  # queues every business, linked or not
		return
	for site, mapping in mappings.items():
		if mapping.status == LINKED and mapping.remote_customer:
			_enqueue("push_customer", f"spos-cust-push::{doc.name}::{site}", customer=doc.name, site=site)


def connection_validate(doc, method=None) -> None:
	"""Automatic sync switched on: remember when, so only later changes are pushed automatically."""
	if doc.auto_customer_sync and not doc.auto_customer_sync_since:
		doc.auto_customer_sync_since = now_datetime()
	elif not doc.auto_customer_sync:
		doc.auto_customer_sync_since = None


# ------------------------------------------------------------------------------------------------ manager decisions


def resolve_review(event: str, choice: str, user: str) -> dict:
	"""A manager decides about a business customer that could not be matched safely: link it to one of the
	candidates, import it as a new POS customer, or leave it."""
	ev = frappe.get_doc(EVENT, event)
	if ev.status not in ("Needs Verification", "Dead", "Failed"):
		raise SanvidhiPOSError(_("This item was already handled."))
	conn = get_connection(ev.site_connection, purpose="customers")
	if choice == IGNORE:
		ev.db_set({"status": "Resolved", "decided_by": user, "decision": "left unlinked"}, update_modified=False)
		log_operation("Customer Sync", "Info", site=conn.name, message=f"{ev.remote_customer}: left unlinked by {user}")
		commit()
		return {"status": "Resolved"}
	client = SiteClient(conn)
	rows = client.get_list("Customer", fields=_fields(conn, client), filters={"name": ev.remote_customer}, limit=1, operation="Customer Sync")
	if not rows or rows[0].get("disabled"):
		raise SanvidhiPOSError(_("This customer no longer exists on {0} or is disabled.").format(conn.site_name))
	if frappe.db.exists(MAPPING, {"site_connection": conn.name, "remote_customer": ev.remote_customer}):
		raise SanvidhiPOSError(_("This customer is already linked."))
	if choice == NEW:
		customer = _create_local(conn, rows[0])
		decision = "imported as a new POS customer"
	else:
		allowed = {c.get("customer") for c in json.loads(ev.candidates or "[]")}
		if choice not in allowed:
			raise frappe.PermissionError(_("Choose one of the listed customers."))
		existing = cs._mapping(choice, conn.name)
		if existing and existing.status == LINKED and existing.remote_customer:
			raise SanvidhiPOSError(_("That POS customer is already linked to another customer on {0}.").format(conn.site_name))
		customer = choice
		decision = f"linked to {choice}"
	_link_remote(customer, conn, rows[0], source="Manager", imported=choice == NEW)
	ev.db_set({"status": "Resolved", "decided_by": user, "decision": decision, "customer": customer}, update_modified=False)
	log_operation("Customer Sync", "Success", site=conn.name, message=f"{ev.remote_customer}: {decision} by {user}")
	commit()
	return {"status": "Resolved", "customer": customer}


def resolve_conflict(mapping: str, field: str, choice: str, user: str) -> dict:
	"""A manager settles one conflicting shared field. Name: keep the POS value (sent to the business) or take the
	business value (into the POS, and from there to the other businesses). Mobile or email: acknowledged only; the
	Contact is changed by people, in ERPNext."""
	m = frappe.db.get_value(MAPPING, mapping, cs.MAPPING_FIELDS + ["customer"], as_dict=True)
	if not m:
		raise SanvidhiPOSError(_("Mapping {0} does not exist.").format(mapping))
	conflict = _loads(m.conflict).get("fields", {})
	if field not in conflict:
		raise SanvidhiPOSError(_("There is nothing to review for {0}.").format(field))
	entry = conflict.pop(field)
	synced = _loads(m.synced_values)
	conn = get_connection(m.site_connection, purpose="customers")
	if field == "customer_name" and choice == "business":
		doc = frappe.get_doc("Customer", m.customer)
		doc.customer_name = entry["business"]
		doc.flags.ignore_permissions = True
		doc.flags.spos_sync_internal = True
		doc.save()
		synced["customer_name"] = entry["business"]
		queue_push(m.customer, exclude=m.site_connection)
	elif field == "customer_name" and choice == "pos":
		update = {"customer_name": entry["pos"]}
		assert set(update) <= BUSINESS_WRITABLE
		SiteClient(conn).set_value("Customer", m.remote_customer, update, operation="Customer Sync")
		synced["customer_name"] = entry["pos"]
	elif field in CONTACT_FIELDS and choice == "acknowledge":
		synced[field] = entry.get("business")
	else:
		raise SanvidhiPOSError(_("This choice is not available for {0}.").format(field))
	_set_mapping(mapping, {"synced_values": json.dumps(synced, sort_keys=True), "sync_version": cint(m.sync_version) + 1,
		"conflict": json.dumps({"fields": conflict, "detected_on": str(now_datetime())}, sort_keys=True) if conflict else None,
		"last_synced_on": now_datetime()})
	log_operation("Customer Sync", "Success", site=m.site_connection,
		message=f"{m.customer}: {field} conflict settled ({choice}) by {user}; before {entry.get('last')!r}, POS {entry.get('pos')!r}, business {entry.get('business')!r}")
	commit()
	return {"mapping": mapping, "field": field, "choice": choice}


def retry_failed(site: str | None = None) -> int:
	"""A manager's Retry Failed: exhausted pushes and dead events start again."""
	filters = {"status": ["in", list(RETRY_STATES)], "enabled": 1}
	if site:
		filters["site_connection"] = site
	count = 0
	for m in frappe.get_all(MAPPING, filters=filters, fields=["name", "customer", "site_connection"], limit=1000):
		_set_mapping(m.name, {"attempts": 0, "next_retry_on": now_datetime()})
		_enqueue("push_customer", f"spos-cust-push::{m.customer}::{m.site_connection}", customer=m.customer, site=m.site_connection, manual=True)
		count += 1
	ev_filters = {"status": ["in", ["Failed", "Dead"]]}
	if site:
		ev_filters["site_connection"] = site
	for ev in frappe.get_all(EVENT, filters=ev_filters, pluck="name", limit=1000):
		frappe.db.set_value(EVENT, ev, {"status": "Queued", "attempts": 0, "next_retry_on": now_datetime()}, update_modified=False)
		_enqueue("process_event", f"spos-cust-event::{ev}", event=ev)
		count += 1
	commit()
	return count


def site_label(site: str) -> str:
	return site_names_map([site]).get(site, site)
