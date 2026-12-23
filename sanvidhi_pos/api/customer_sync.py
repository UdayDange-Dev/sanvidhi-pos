# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Customer synchronisation: the manager's dashboard and actions, and the webhook business sites call.

Every endpoint except the webhook is for managers (checked here, on the server). Mobile numbers in lists are masked.
The webhook is open to callers without a login, but only a call signed with that business's secret, sent within the
time window and never seen before is accepted (utils/webhook.py); every refusal gets the same answer."""

import json

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from sanvidhi_pos.api import as_int, parse_list, remote_errors
from sanvidhi_pos.integrations.site_registry import get_enabled_sites
from sanvidhi_pos.services import customer_sync_service as sync
from sanvidhi_pos.utils import webhook
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.permissions import is_manager
from sanvidhi_pos.utils.phone import mask, normalize_mobile
from sanvidhi_pos.utils.validators import clean_text

MAPPING, RUN, EVENT, CONNECTION = sync.MAPPING, sync.RUN, sync.EVENT, sync.CONNECTION
ATTENTION = ("Pending", "Creating", "Outcome Unknown", "Failed", "Needs Verification", "Unavailable", "No Permission", "Disabled")


def _require_manager() -> None:
	if not is_manager():
		frappe.throw(_("Only a manager can manage customer synchronisation."), frappe.PermissionError)


def _sites() -> list:
	return [s for s in get_enabled_sites() if frappe.db.get_value(CONNECTION, s.name, "customer_sync_enabled")]


def _require_site(site_connection: str) -> str:
	if site_connection not in {s.name for s in _sites()}:
		frappe.throw(_("{0} is not an enabled business with customer lookup.").format(site_connection))
	return site_connection


# ------------------------------------------------------------------ dashboard


@frappe.whitelist(methods=["GET"])
def get_overview() -> dict:
	_require_manager()
	count = lambda status: frappe.db.count(MAPPING, {"status": ["in", status], "enabled": 1})  # noqa: E731
	sites = []
	for s in _sites():
		conn = frappe.db.get_value(CONNECTION, s.name, ["auto_customer_sync", "auto_customer_sync_since", "customer_sync_watermark",
			"last_customer_reconcile", "last_full_customer_reconcile", "allow_customer_creation"], as_dict=True)
		last = frappe.get_all(RUN, filters={"site_connection": s.name}, fields=["name", "run_type", "status", "finished_on", "scanned", "failed"],
			order_by="creation desc", limit=1)
		sites.append({"site_connection": s.name, "site_name": s.site_name, "auto": bool(conn.auto_customer_sync), "since": conn.auto_customer_sync_since,
			"last_check": conn.last_customer_reconcile, "last_full_check": conn.last_full_customer_reconcile,
			"allow_create": bool(conn.allow_customer_creation), "last_run": last[0] if last else None,
			"linked": frappe.db.count(MAPPING, {"site_connection": s.name, "status": "Linked", "enabled": 1}),
			"unavailable": frappe.db.count(MAPPING, {"site_connection": s.name, "status": ["in", ["Unavailable", "No Permission"]]})})
	last_sync = max((s["last_check"] for s in sites if s["last_check"]), default=None)
	return {
		"customers": frappe.db.count("Customer", {"disabled": 0}),
		"mapped": len(frappe.get_all(MAPPING, filters={"status": "Linked", "enabled": 1}, distinct=True, pluck="customer")),
		"pending": count(["Pending", "Creating", "Outcome Unknown"]),
		"failed": count(["Failed"]) + frappe.db.count(EVENT, {"status": ["in", ["Failed", "Dead"]]}),
		"verify": count(["Needs Verification"]) + frappe.db.count(EVENT, {"status": "Needs Verification"}),
		"conflicts": frappe.db.count(MAPPING, {"conflict": ["is", "set"]}),
		"unavailable": count(["Unavailable", "No Permission"]),
		"last_sync": last_sync,
		"sites": sites,
	}


@frappe.whitelist(methods=["GET"])
def get_customers(query: str | None = None, status: str | None = None, start: int | str = 0, page_length: int | str = 20) -> dict:
	"""Unified customers with their state on each business. status: all, attention, conflict."""
	_require_manager()
	start, page_length = max(as_int(start), 0), min(max(as_int(page_length, 20), 1), 100)
	sites = _sites()
	filters, or_filters = {"disabled": 0}, None
	q = clean_text(query, 100)
	if q:
		or_filters = [["customer_name", "like", f"%{q}%"], ["name", "like", f"%{q}%"]]
		normalized = normalize_mobile(q)
		if normalized:
			or_filters.append(["spos_mobile_normalized", "=", normalized])
	if status in ("attention", "conflict"):
		mfilters = {"conflict": ["is", "set"]} if status == "conflict" else {"status": ["in", list(ATTENTION)]}
		filters["name"] = ["in", frappe.get_all(MAPPING, filters=mfilters, distinct=True, pluck="customer") or [""]]
	rows = frappe.get_all("Customer", filters=filters, or_filters=or_filters, fields=["name", "customer_name", "spos_mobile_normalized", "modified"],
		order_by="modified desc", limit_start=start, limit_page_length=page_length + 1)
	more = len(rows) > page_length
	rows = rows[:page_length]
	maps: dict[str, dict] = {}
	for m in frappe.get_all(MAPPING, filters={"customer": ["in", [r.name for r in rows] or [""]]},
			fields=["customer", "site_connection", "status", "last_synced_on", "conflict", "enabled"]):
		maps.setdefault(m.customer, {})[m.site_connection] = m
	out = []
	for r in rows:
		per = []
		for s in sites:
			m = maps.get(r.name, {}).get(s.name)
			per.append({"site_connection": s.name, "site_name": s.site_name,
				"status": ("Conflict" if m and m.conflict else m.status) if m and m.enabled else None})
		synced = [m.last_synced_on for m in maps.get(r.name, {}).values() if m.last_synced_on]
		states = {p["status"] for p in per}
		overall = ("Not linked" if states == {None} else "Needs review" if states & {"Needs Verification", "Conflict", "Disabled"}
			else "Failed" if "Failed" in states else "Pending" if states & {"Pending", "Creating", "Outcome Unknown", "Unavailable", "No Permission"}
			else "Partly linked" if None in states else "Linked")
		out.append({"customer": r.name, "customer_name": r.customer_name, "mobile": mask(r.spos_mobile_normalized), "sites": per,
			"last_synced": max(synced) if synced else None, "overall": overall})
	return {"rows": out, "start": start, "has_more": more}


@frappe.whitelist(methods=["GET"])
def get_reviews(limit: int | str = 50) -> dict:
	"""What a manager has to decide: business customers that could not be matched safely, failed changes, and
	conflicting shared values with the last synchronized, POS and business values."""
	_require_manager()
	limit = min(max(as_int(limit, 50), 1), 200)
	names = {s.name: s.site_name for s in get_enabled_sites()}
	events = frappe.get_all(EVENT, filters={"status": ["in", ["Needs Verification", "Dead", "Failed"]]},
		fields=["name", "site_connection", "remote_customer", "status", "last_error", "candidates", "attempts", "received_on"], order_by="modified desc",
		limit=limit)
	for e in events:
		e["site_name"] = names.get(e.site_connection, e.site_connection)
		e["candidates"] = json.loads(e.candidates or "[]")
	conflicts = []
	for m in frappe.get_all(MAPPING, filters={"conflict": ["is", "set"]}, fields=["name", "customer", "site_connection", "remote_customer", "conflict"],
			order_by="modified desc", limit=limit):
		fields = json.loads(m.conflict or "{}").get("fields", {})
		conflicts.append({"mapping": m.name, "customer": m.customer, "customer_name": frappe.db.get_value("Customer", m.customer, "customer_name"),
			"site_connection": m.site_connection, "site_name": names.get(m.site_connection, m.site_connection), "remote_customer": m.remote_customer,
			"fields": [{"field": f, **v} for f, v in fields.items()]})
	mappings = frappe.get_all(MAPPING, filters={"status": ["in", ["Needs Verification", "Failed", "Disabled"]], "enabled": 1},
		fields=["name", "customer", "site_connection", "status", "last_error", "attempts"], order_by="modified desc", limit=limit)
	for m in mappings:
		m["customer_name"] = frappe.db.get_value("Customer", m.customer, "customer_name")
		m["site_name"] = names.get(m.site_connection, m.site_connection)
	return {"events": events, "conflicts": conflicts, "mappings": mappings}


@frappe.whitelist(methods=["GET"])
def get_history(customer: str) -> dict:
	_require_manager()
	if not frappe.db.exists("Customer", customer):
		frappe.throw(_("Customer {0} does not exist.").format(customer))
	mappings = frappe.get_all(MAPPING, filters={"customer": customer}, fields=["name", "site_connection", "status", "remote_customer",
		"remote_customer_name", "mapping_source", "source_business", "verified_on", "last_synced_on", "remote_modified", "sync_version", "attempts",
		"next_retry_on", "last_error", "synced_values", "conflict"])
	for m in mappings:
		m["synced_values"] = json.loads(m.synced_values or "{}")
		if m["synced_values"].get("mobile"):
			m["synced_values"]["mobile"] = mask(m["synced_values"]["mobile"])
		m["conflict"] = json.loads(m.conflict or "{}").get("fields", {})
	logs = frappe.get_all("Sanvidhi Operation Log", filters={"operation": ["in", ["Customer Sync", "Customer Mapping", "Customer Create",
		"Customer Verification"]], "message": ["like", f"%{customer}%"]}, fields=["creation", "operation", "status", "site_connection", "message"],
		order_by="creation desc", limit=50)
	events = frappe.get_all(EVENT, filters={"customer": customer}, fields=["name", "site_connection", "status", "outcome", "source", "received_on",
		"processed_on", "decision", "decided_by"], order_by="creation desc", limit=20)
	return {"customer": customer, "customer_name": frappe.db.get_value("Customer", customer, "customer_name"), "mappings": mappings, "logs": logs,
		"events": events}


@frappe.whitelist(methods=["GET"])
def get_runs(site_connection: str | None = None, limit: int | str = 20) -> list[dict]:
	_require_manager()
	filters = {"site_connection": site_connection} if site_connection else {}
	return frappe.get_all(RUN, filters=filters, fields=["name", "run_type", "site_connection", "status", "started_on", "finished_on", "started_by",
		"scanned", "imported", "mapped", "updated", "skipped", "duplicate", "conflicts", "failed", "message"], order_by="creation desc",
		limit=min(max(as_int(limit, 20), 1), 100))


# ------------------------------------------------------------------ actions


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=60)
def sync_customers(site_connection: str | None = None) -> dict:
	"""Sync Customers: import each business's customers into the POS (read-only on the businesses; nothing is pushed)."""
	_require_manager()
	sites = [_require_site(site_connection)] if site_connection else [s.name for s in _sites()]
	runs, already_running = [], []
	for site in sites:
		result = sync.start_import(site, frappe.session.user)
		if result["started"]:
			runs.append(result["run"])
		else:
			already_running.append({"site": site, "run": result["run"]})
	started = [s for s in sites if s not in {a["site"] for a in already_running}]
	log_operation("Customer Sync", "Info", message=f"import queued for {', '.join(started) or 'none'}"
		+ (f", already running for {', '.join(a['site'] for a in already_running)}" if already_running else "") + f" by {frappe.session.user}")
	commit()
	return {"runs": runs, "already_running": already_running}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=5, seconds=60)
def bulk_push(site_connection: str, confirm: str | None = None) -> dict:
	"""Historical sync: every POS customer with a mobile number not yet on this business is set up there. Needs the
	business's code typed as confirmation."""
	_require_manager()
	site = _require_site(site_connection)
	code = frappe.db.get_value(CONNECTION, site, "site_code") or site
	if (confirm or "").strip() != code:
		frappe.throw(_("Type {0} to confirm the bulk sync.").format(code))
	if not frappe.db.get_value(CONNECTION, site, "allow_customer_creation"):
		frappe.throw(_("{0} does not allow the POS to create customers.").format(code))
	return sync.bulk_push(site, frappe.session.user)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=20, seconds=60)
def sync_selected(customers) -> dict:
	"""Queue the chosen customers for every business that exchanges customers automatically."""
	_require_manager()
	names = [clean_text(c, 140) for c in parse_list(customers)][:100]
	queued = {}
	for name in names:
		if frappe.db.exists("Customer", name):
			queued[name] = sync.queue_push(name, changed_at=frappe.utils.now_datetime())
	commit()
	return {"queued": queued, "without_mobile": [n for n, sites in queued.items() if not sites]}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=60)
def retry_failed(site_connection: str | None = None) -> dict:
	_require_manager()
	if site_connection:
		_require_site(site_connection)
	return {"queued": sync.retry_failed(site_connection)}


@frappe.whitelist(methods=["POST"])
def verify_mapping(customer: str, site_connection: str) -> dict:
	"""Read the customer's link on one business now (never creates anything)."""
	_require_manager()
	_require_site(site_connection)
	from sanvidhi_pos.services import customer_service

	with remote_errors():
		row = customer_service.ensure_everywhere(customer, [site_connection], create=False)[0]
	return {k: row.get(k) for k in ("site_connection", "site_name", "state", "message", "detail")}


@frappe.whitelist(methods=["POST"])
def resolve_review(event: str, choice: str) -> dict:
	"""choice: a candidate POS customer, __new__ (import as a new POS customer) or __ignore__ (leave it)."""
	_require_manager()
	with remote_errors():
		return sync.resolve_review(event, clean_text(choice, 140), frappe.session.user)


@frappe.whitelist(methods=["POST"])
def resolve_conflict(mapping: str, field: str, choice: str) -> dict:
	"""customer_name: pos | business. mobile, email: acknowledge (the Contact is changed by people, in ERPNext)."""
	_require_manager()
	if field not in sync.SHARED:
		frappe.throw(_("Unknown field."))
	with remote_errors():
		return sync.resolve_conflict(mapping, field, choice, frappe.session.user)


# ------------------------------------------------------------------ webhook (business sites)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=300, seconds=60)
def customer_webhook() -> dict:
	"""A business says a customer was created or changed. Signed (HMAC-SHA256), timed and used once; the customer
	itself is then read from that business by a background job."""
	body = frappe.request.get_data() if frappe.request else b""
	site_code = None
	try:
		data = webhook.parse(body)
		site_code = data["site"]
		conn_name = frappe.db.get_value(CONNECTION, {"site_code": site_code, "enabled": 1, "customer_sync_enabled": 1, "auto_customer_sync": 1}, "name")
		if not conn_name:
			raise webhook.WebhookRefused("no taking-part business with this code")
		conn = frappe.get_doc(CONNECTION, conn_name)
		secret = conn.get_password("webhook_secret", raise_exception=False)
		if not webhook.signature_ok(secret, body, frappe.get_request_header(webhook.SIGNATURE_HEADER)):
			raise webhook.WebhookRefused("bad signature")
		webhook.check_time(data["sent_at"])
		webhook.claim_once(frappe.get_request_header(webhook.SIGNATURE_HEADER))
	except webhook.WebhookRefused as e:
		log_operation("Customer Webhook", "Failed", message=f"refused ({site_code or 'unknown'}): {e}")
		commit()
		frappe.local.response.http_status_code = 403
		return {"ok": False}
	event = sync.queue_event(conn, data["customer"], data.get("modified") or None, source="Webhook", sent_at=data["sent_at"])
	commit()
	return {"ok": True, "queued": bool(event)}
