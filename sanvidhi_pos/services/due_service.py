# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Collecting unpaid balances of a customer, across every business at once.

balances  Reads the customer's unpaid invoices from each business site, live, and corrects them for what the POS
          knows and the site does not (balance_service). The result gets a fingerprint.
preview   Shows how an amount would be shared. Uses the balances just read, saves nothing.
collect   Reads the balances again. If they differ from what the cashier saw, nothing is recorded. Otherwise the
          money is shared in proportion to what each business is owed, oldest invoice first inside a business,
          and saved as one Sanvidhi Due Collection with one payment row per tender and invoice.
reverse   A manager takes back a collection recorded by mistake, while its counter is open and nothing was posted.

Every business of the POS profile takes part. A business stops the collection when its customer is not linked or not
valid, or its balance cannot be read; an invoice stops it when its payments must be reconciled, its sale is still being
recovered, or it is in another currency. Proportions without it would be wrong. Only a manager can leave a business or
an invoice out, with a reason that is saved on the collection.
"""

import hashlib
import json
import re
from contextlib import ExitStack, contextmanager

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.integrations.site_registry import get_connection, site_names_map
from sanvidhi_pos.services import allocation_service as alloc
from sanvidhi_pos.services import balance_service, counter_service, payment_service, posting_service, reconciliation_service
from sanvidhi_pos.services.customer_service import MAPPING
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import InvalidStateError, RemoteSiteError, SanvidhiPOSError
from sanvidhi_pos.utils.idempotency import MARKER_PREFIX
from sanvidhi_pos.utils.locks import TransactionBusyError, transaction_guard
from sanvidhi_pos.utils.permissions import MANAGE_ROLES, SELL_ROLES, is_manager, require_profile, require_roles
from sanvidhi_pos.utils.validators import clean_text

DUE = balance_service.DUE
TXN = balance_service.TXN
BATCH = balance_service.BATCH
INVOICE_FIELDS = ["name", "posting_date", "currency", "party_account_currency", "grand_total", "rounded_total", "outstanding_amount", "remarks"]
KEY = re.compile(re.escape(MARKER_PREFIX) + r"([0-9a-f-]{36})\]")
CACHE_SECONDS = 900
MAX_INVOICES = 1000


def _sites(pos_profile: str | None) -> list[str]:
	"""The businesses a user may collect for: those of the profile; for a manager without one, all enabled."""
	if pos_profile:
		return [r.site_connection for r in require_profile(pos_profile).sites]
	require_roles(MANAGE_ROLES)
	return frappe.get_all("Sanvidhi Site Connection", filters={"enabled": 1}, pluck="name", order_by="site_name asc")


# ------------------------------------------------------------------------------------ balances


class CustomerNotUsable(SanvidhiPOSError):
	"""The linked customer does not exist on the site any more, or is disabled there."""


def _read_site(conn, customer: str) -> tuple[list[dict], dict[str, list[dict]]]:
	client = SiteClient(conn)
	found = client.get_list("Customer", fields=["name", "disabled"], filters={"name": customer}, limit=1, operation="Dues Lookup")
	if not found or int(found[0].get("disabled") or 0):
		raise CustomerNotUsable(_("The linked customer {0} does not exist on {1} any more or is disabled. Correct the link on the Customers page.").format(customer, conn.site_name))
	invoices = client.get_all_pages("Sales Invoice", fields=INVOICE_FIELDS, filters=[["company", "=", conn.company], ["customer", "=", customer], ["docstatus", "=", 1],
		["is_return", "=", 0], ["outstanding_amount", ">", 0]], order_by="posting_date asc, name asc", max_rows=MAX_INVOICES, operation="Dues Lookup")
	if len(invoices) >= MAX_INVOICES:
		raise SanvidhiPOSError(_("More than {0} unpaid invoices. Collect for this business in ERPNext.").format(MAX_INVOICES))
	return invoices, reconciliation_service.read_credits(client, conn, [i["name"] for i in invoices])


def _review_site(site: str, customer: str) -> tuple:
	"""The invoices of one business, compared with the POS's own records."""
	conn = get_connection(site, purpose="dues")
	for _attempt in range(3):
		started = now_datetime()
		invoices, credits = _read_site(conn, customer)
		commit()  # reading took a while: look at the POS records as they are now
		ledger = balance_service.ledger(site, [i["name"] for i in invoices])
		if any(p.posted_on and p.posted_on >= started for e in ledger.values() for p in e.rows):
			continue  # posted while the site was read: its figures may be from before or after
		reviews = reconciliation_service.review(SiteClient(conn), conn, invoices, credits, ledger)
		if not any(r.required and any(p.posting_status == "Posting" for p in r.rows) for r in reviews.values()):
			return conn, invoices, reviews
	raise SanvidhiPOSError(_("Payments are being posted to {0} right now. Try again in a moment.").format(conn.site_name))


def _exclusions(raw, sites: list[str]) -> dict[tuple, str]:
	"""{(business, invoice or None): reason}. Only a manager, only with a reason."""
	out = {}
	if raw and not is_manager():
		frappe.throw(_("Only a POS Manager can leave a business or an invoice out of a collection."), frappe.PermissionError)
	for x in raw or []:
		if not isinstance(x, dict):
			raise SanvidhiPOSError(_("Enter the reason for leaving a business out."))
		site, invoice, reason = x.get("site_connection"), clean_text(x.get("invoice"), 140) or None, clean_text(x.get("reason"), 500)
		if site not in sites:
			raise SanvidhiPOSError(_("This business does not take part in the collection."))
		if not reason:
			raise SanvidhiPOSError(_("Enter the reason for leaving a business out."))
		out[site, invoice] = reason
	return out


def balances(customer: str, pos_profile: str | None = None, exclude=None) -> dict:
	"""Live dues of a local customer, per business and invoice."""
	return _balances(customer, pos_profile, exclude)[0]


def _balances(customer: str, pos_profile: str | None, exclude) -> tuple[dict, dict]:
	"""(what the screen shows, {(site, invoice): review}). Every business of the profile must be readable and every
	unpaid invoice collectable, or a manager leaves it out: anything else would share the money wrongly."""
	if not customer or not frappe.db.exists("Customer", customer):
		raise SanvidhiPOSError(_("Select a customer."))
	sites = _sites(pos_profile)
	left_out = _exclusions(exclude, sites)
	mapped = dict(frappe.get_all(MAPPING, filters={"customer": customer, "enabled": 1, "site_connection": ["in", sites or [""]]},
		fields=["site_connection", "remote_customer"], as_list=True))
	names = site_names_map(sites)
	businesses, reviews = [], {}
	for site in sites:
		b = {"site_connection": site, "site_name": names.get(site, site), "remote_customer": mapped.get(site), "state": "ok", "error": None, "invoices": []}
		businesses.append(b)
		if not mapped.get(site):
			b.update(state="not_linked", error=_("The customer is not linked on this business, so nobody knows what is owed there."))
		else:
			try:  # also for a business that is left out: what it is owed is recorded, if it can be read
				conn, invoices, found = _review_site(site, mapped[site])
			except CustomerNotUsable as e:
				b.update(state="invalid_customer", error=str(e))
			except (RemoteSiteError, SanvidhiPOSError) as e:
				b.update(state="unavailable", error=str(e))
			else:
				reconciliation_service.record_cases(conn, found, customer, mapped[site], {i["name"]: i.get("currency") for i in invoices})
				batches = _batches(site, invoices)
				b["invoices"] = [_row(i, found[i["name"]], batches.get(i["name"])) for i in invoices]
				reviews.update({(site, name): r for name, r in found.items()})
		if (site, None) in left_out:
			b.update(reason=left_out[site, None], was=b["state"], state="left_out")

	currency = _currency(businesses, left_out)
	for b in businesses:
		for i in b["invoices"]:
			if i["status"] == "ok" and i["open"] and i["currency"] != currency:
				i.update(status="currency", blocks=True, problem=_("Kept in {0}, but this collection is in {1}. Currencies are never mixed or converted. Collect it separately.").format(i["currency"] or "?", currency))
			if (b["site_connection"], i["invoice"]) in left_out:
				i.update(reason=left_out[b["site_connection"], i["invoice"]], was=i["status"], status="left_out")
			i["due"] = i["open"] if i["status"] == "ok" and b["state"] == "ok" else 0
		b["invoices"] = [i for i in b["invoices"] if i["open"] or i["problem"] or i["status"] == "left_out"]
		b["due"] = flt(sum(i["due"] for i in b["invoices"]), 3)
	out = {
		"customer": customer,
		"customer_name": frappe.db.get_value("Customer", customer, "customer_name"),
		"currency": currency,
		"digits": alloc.digits_of(currency),
		"businesses": businesses,
		"total_due": flt(sum(b["due"] for b in businesses), 3),
		"blockers": _blockers(businesses),
		"excluded": _excluded(businesses),
		"can_exclude": is_manager(),
	}
	out["balance_hash"] = _fingerprint(out)
	return out, reviews


def _row(inv: dict, r, batch) -> dict:
	"""One unpaid invoice as shown. `open` is what could be collected; `status` says whether it may be."""
	row = {"invoice": inv["name"], "posting_date": str(inv["posting_date"]), "currency": inv.get("currency"), "total": r.total, "site_outstanding": r.outstanding,
		"open_credit": r.open_credit, "unposted": r.unposted, "unexplained": r.unexplained, "open": r.due, "status": "ok", "problem": None, "blocks": False,
		"sale": batch.transaction if batch else None}
	if not inv.get("currency") or (inv.get("party_account_currency") or inv["currency"]) != inv["currency"]:
		row.update(status="currency", blocks=r.blocks or bool(r.due), problem=_("The receivable account is kept in {0}, the invoice in {1}. Collect it in ERPNext.").format(
			inv.get("party_account_currency") or "?", inv.get("currency") or "?"))
	elif batch and batch.status != "Submitted":
		row.update(status="recovery", blocks=True, problem=_("The sale {0} of this invoice is still being recovered. Finish it in Invoice Recovery first.").format(batch.transaction))
	elif r.required:
		row.update(status="reconcile", blocks=r.blocks, problem=r.problem)
	return row


def _currency(businesses: list[dict], left_out: dict) -> str | None:
	"""The currency of the collection: the company's own if anything is owed in it, else the one that is."""
	default = frappe.defaults.get_global_default("currency")
	found = {i["currency"] for b in businesses if b["state"] == "ok" for i in b["invoices"]
		if i["open"] and i["status"] == "ok" and (b["site_connection"], i["invoice"]) not in left_out}
	return default if default in found or not found else sorted(found)[0]


def _blockers(businesses: list[dict]) -> list[dict]:
	out = []
	for b in businesses:
		base = {"site_connection": b["site_connection"], "site_name": b["site_name"]}
		if b["state"] not in ("ok", "left_out"):
			out.append({**base, "invoice": None, "kind": b["state"], "message": b["error"]})
		elif b["state"] == "ok":
			out += [{**base, "invoice": i["invoice"], "kind": i["status"], "message": i["problem"]} for i in b["invoices"]
				if i["status"] != "left_out" and i["blocks"]]
	return out


def _excluded(businesses: list[dict]) -> list[dict]:
	"""What a manager left out, with what is known to be open there."""
	out = []
	for b in businesses:
		base = {"site_connection": b["site_connection"], "site_name": b["site_name"], "remote_customer": b["remote_customer"]}
		if b["state"] == "left_out":
			currencies = sorted({i["currency"] or "?" for i in b["invoices"]})
			unclear = [i["invoice"] for i in b["invoices"] if i["status"] != "ok" and not i["open"]]
			known = b["was"] == "ok" and len(currencies) <= 1 and not unclear
			out.append({**base, "invoice": None, "reason": b["reason"], "problem": b["error"] or ", ".join(f"{i['invoice']}: {i['site_outstanding']} {i['currency']}" for i in b["invoices"])[:500] or None,
				"known": known, "outstanding": flt(sum(i["open"] for i in b["invoices"]), 3) if known else 0, "currency": currencies[0] if len(currencies) == 1 else None})
		else:
			out += [{**base, "invoice": i["invoice"], "reason": i["reason"], "problem": i["problem"], "known": i["was"] in ("ok", "currency") and bool(i["open"]),
				"outstanding": i["open"] or i["site_outstanding"], "currency": i["currency"]} for i in b["invoices"] if i["status"] == "left_out"]
	return out


def _batches(site: str, invoices: list[dict]) -> dict[str, dict]:
	"""{invoice: POS batch}, found by the key in the invoice's remarks, so also when the POS never learned its number."""
	keys = {}
	for i in invoices:
		match = KEY.search(i.get("remarks") or "")
		if match:
			keys[match.group(1)] = i["name"]
	rows = frappe.get_all(BATCH, filters={"site_connection": site, "idempotency_key": ["in", list(keys) or [""]]}, fields=["idempotency_key", "transaction", "status"])
	return {keys[r.idempotency_key]: r for r in rows}


def _fingerprint(b: dict) -> str:
	payload = [b["customer"], b["currency"], sorted((x["site_connection"], x["state"], x["remote_customer"] or "",
		[[i["invoice"], i["status"], f"{i['due']:.3f}"] for i in x["invoices"]] if x["state"] != "left_out" else []) for x in b["businesses"])]
	return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def _cache_key(balance_hash: str) -> str:
	return f"sanvidhi_pos:dues:{frappe.session.user}:{balance_hash}"


def read_for_screen(customer: str, pos_profile: str | None = None, exclude=None) -> dict:
	require_roles(SELL_ROLES)
	out = balances(customer, pos_profile, exclude)
	frappe.cache.set_value(_cache_key(out["balance_hash"]), out, expires_in_sec=CACHE_SECONDS)
	return out


# ------------------------------------------------------------------------------------ sharing


def _share(b: dict, amount) -> dict:
	result = alloc.allocate(amount, {x["site_connection"]: x["due"] for x in b["businesses"] if x["due"]}, b["digits"])
	got = {r["key"]: r["allocated"] for r in result["rows"]}
	businesses = []
	for x in b["businesses"]:
		if not x["due"]:
			continue
		paid = dict(alloc.oldest_first(got[x["site_connection"]], [(i["invoice"], i["due"]) for i in x["invoices"]], b["digits"]))
		businesses.append({"site_connection": x["site_connection"], "site_name": x["site_name"], "due": x["due"], "allocated": float(got[x["site_connection"]]),
			"remaining": flt(x["due"] - float(got[x["site_connection"]]), b["digits"]),
			"invoices": [{"invoice": i["invoice"], "posting_date": i["posting_date"], "due": i["due"], "allocated": float(paid.get(i["invoice"], 0)),
				"remaining": flt(i["due"] - float(paid.get(i["invoice"], 0)), b["digits"])} for i in x["invoices"] if i["due"]]})
	return {"method": result["method"], "total_due": float(result["total_outstanding"]), "collected": float(result["collected"]),
		"excess": float(result["unallocated"]), "remaining_due": float(result["remaining_due"]), "businesses": businesses, "excluded": b["excluded"]}


def preview(balance_hash: str, payments) -> dict:
	require_roles(SELL_ROLES)
	b = frappe.cache.get_value(_cache_key(clean_text(balance_hash, 64)))
	if not b:
		raise InvalidStateError(_("These balances are no longer current. Load them again."))
	if b["blockers"]:
		raise InvalidStateError(_("The payment cannot be shared before every listed problem is solved."))
	return _share(b, sum((alloc.to_decimal(p.get("amount")) for p in payment_service.parse(payments) if p.get("status") != "Failed"), alloc.Decimal(0)))


# ------------------------------------------------------------------------------------ collect


@contextmanager
def _customer_locks(pairs: list[tuple[str, str]]):
	"""One collection at a time per customer of a business, also when two local customers are linked to it."""
	with ExitStack() as stack:
		try:
			for site, customer in sorted(pairs):
				stack.enter_context(transaction_guard(f"dues:{site}:{customer}"))
		except TransactionBusyError:
			raise InvalidStateError(_("Another collection for this customer is being saved. Wait a moment and load the balances again."))
		yield


def collect(customer: str, payments, balance_hash: str, request_id: str, pos_profile: str | None = None, terminal: str | None = None,
	exclude=None):
	require_roles(SELL_ROLES)
	request_id = clean_text(request_id, 64)
	if not request_id:
		raise SanvidhiPOSError(_("The request has no ID."))
	done = _by_request(request_id, customer)
	if done:
		return done
	sites = _sites(pos_profile)
	terminal = clean_text(terminal, 140) or None
	if terminal and pos_profile and frappe.db.get_value("Sanvidhi POS Terminal", terminal, "pos_profile") != pos_profile:
		raise SanvidhiPOSError(_("POS counter {0} does not belong to this POS profile.").format(terminal))
	mapped = frappe.get_all(MAPPING, filters={"customer": customer, "enabled": 1, "site_connection": ["in", sites or [""]]},
		fields=["site_connection", "remote_customer"])
	with _customer_locks([(m.site_connection, m.remote_customer) for m in mapped]):
		commit()  # whatever another collection saved while this one waited must be visible
		done = _by_request(request_id, customer)
		if done:
			return done
		b, reviews = _balances(customer, pos_profile, exclude)
		if b["blockers"]:
			raise InvalidStateError(_("Nothing was recorded. The payment cannot be shared correctly: {0}").format(
				"; ".join(f"{x['site_name']}{' ' + x['invoice'] if x['invoice'] else ''}: {x['message']}" for x in b["blockers"][:5])))
		if b["balance_hash"] != balance_hash:
			raise InvalidStateError(_("The balances changed since they were shown. Nothing was recorded. Load them again and check the new allocation."))
		doc = _save(b, reviews, payments, request_id, pos_profile, terminal)
		commit()
	posting_service.enqueue(DUE, doc.name)
	return doc


def _by_request(request_id: str, customer: str):
	name = frappe.db.get_value(DUE, {"request_id": request_id}, ["name", "customer", "cashier"], as_dict=True)
	if not name:
		return None
	if name.customer != customer or name.cashier != frappe.session.user:
		raise InvalidStateError(_("This request was already used."))
	return frappe.get_doc(DUE, name.name)


def _save(b: dict, reviews: dict, payments, request_id: str, pos_profile: str | None, terminal: str | None):
	tenders = payment_service.build_tenders(payments)
	if any(t["status"] != payment_service.RECORDED for t in tenders):
		raise SanvidhiPOSError(_("Only money that was received can be collected. Remove pending and failed payments."))
	if not tenders:
		raise SanvidhiPOSError(_("Enter what the customer paid."))
	commit()  # nothing is written yet; everything below must see the POS records as they are now
	shared = _share(b, sum(t["amount"] for t in tenders))
	if shared["excess"]:
		raise SanvidhiPOSError(_("The payment is {0} more than the customer owes ({1}). Advances are not accepted here.").format(shared["excess"], shared["total_due"]))

	paid = {x["site_connection"]: x["allocated"] for x in shared["businesses"] if x["allocated"]}
	posting_service.require_ready(paid, {t["mode_of_payment"] for t in tenders})
	session = counter_service.session_for_payment(frappe._dict(terminal=terminal))
	payment_service.check_drawer(tenders, session, terminal, pos_profile, b["currency"])
	invoices = [i["invoice"] for x in shared["businesses"] for i in x["invoices"] if i["allocated"]]
	for site in paid:  # a correction of the same sale waits, and then sees this collection
		for sale in balance_service.sales_of(site, invoices):
			frappe.db.get_value(TXN, sale, "name", for_update=True)
	_check_unchanged(reviews, shared)

	posting = posting_service.posting_sites(paid)
	parts = alloc.split_tenders([t["amount"] for t in tenders], paid, b["digits"])
	rows, left = [], {x["site_connection"]: [[i["invoice"], alloc.to_units(i["allocated"], b["digits"]), alloc.to_units(i["due"], b["digits"])]
		for i in x["invoices"] if i["allocated"]] for x in shared["businesses"]}
	for tender, part in zip(tenders, parts, strict=True):
		for site, amount in part.items():
			units = alloc.to_units(amount, b["digits"])
			for inv in left[site]:
				take = min(units, inv[1])
				if not take:
					continue
				rows.append({**payment_service.row_of(tender, site, session, site in posting), "amount": float(alloc.from_units(take, b["digits"])),
					"remote_invoice": inv[0], "outstanding_before": float(alloc.from_units(inv[2], b["digits"])),
					"outstanding_after": float(alloc.from_units(inv[2] - take, b["digits"]))})
				inv[1] -= take
				inv[2] -= take
				units -= take
	if any(inv[1] for items in left.values() for inv in items) or alloc.to_units(sum(alloc.to_decimal(r["amount"]) for r in rows), b["digits"]) != alloc.to_units(shared["collected"], b["digits"]):
		raise SanvidhiPOSError(_("The payment could not be allocated exactly. Nothing was recorded."))

	source = {(x["site_connection"], i["invoice"]): (x, i) for x in b["businesses"] for i in x["invoices"]}
	companies = dict(frappe.get_all("Sanvidhi Site Connection", filters={"name": ["in", list(paid)]}, fields=["name", "company"], as_list=True))
	doc = frappe.get_doc({
		"doctype": DUE, "status": "Collected", "customer": b["customer"], "customer_name": b["customer_name"], "posting_datetime": now_datetime(),
		"cashier": frappe.session.user, "pos_profile": pos_profile, "terminal": terminal, "counter_session": session, "currency": b["currency"],
		"total_outstanding": shared["total_due"], "amount": shared["collected"], "remaining_due": shared["remaining_due"],
		"allocation_method": shared["method"], "request_id": request_id,
		"excluded_sites": ", ".join(x["site_name"] + (f" {x['invoice']}" if x["invoice"] else "") for x in b["excluded"])[:140] or None,
		"exclusions": [{"site_connection": x["site_connection"], "remote_invoice": x["invoice"], "customer": b["customer"], "remote_customer": x["remote_customer"],
			"problem": x["problem"], "outstanding": x["outstanding"], "outstanding_known": x["known"], "currency": x["currency"], "reason": x["reason"],
			"excluded_by": frappe.session.user, "excluded_on": now_datetime()} for x in b["excluded"]],
		"invoices": [{"site_connection": x["site_connection"], "company": companies.get(x["site_connection"]), "remote_invoice": i["invoice"],
			"remote_customer": source[x["site_connection"], i["invoice"]][0]["remote_customer"], "posting_date": i["posting_date"],
			"invoice_total": source[x["site_connection"], i["invoice"]][1]["total"], "outstanding": i["due"], "allocated": i["allocated"],
			"remaining": i["remaining"]} for x in shared["businesses"] for i in x["invoices"]],
		"payments": rows,
	})
	doc.flags.from_due_service = True
	doc.insert(ignore_permissions=True)
	for site, invoice in sorted({(r["intended_site"], r["remote_invoice"]) for r in rows}):
		if reviews[site, invoice].unexplained:
			reconciliation_service.known_before(site, invoice, reviews[site, invoice], doc.name, {"customer": b["customer"], "customer_name": b["customer_name"],
				"remote_customer": source[site, invoice][0]["remote_customer"], "currency": b["currency"]})
	_refresh_sales(doc)
	log_operation("Dues Collected", "Info", transaction=doc.name, message=f"{b['customer']} {shared['collected']} {b['currency']} of {shared['total_due']}: "
		+ ", ".join(f"{r['remote_invoice']} [{r['intended_site']}] {r['mode_of_payment']} {r['amount']}" for r in rows)
		+ "".join(f" | left out: {x['site_name']} {x['invoice'] or ''} ({x['reason']})" for x in b["excluded"]))
	return doc


def _check_unchanged(reviews: dict, shared: dict) -> None:
	"""The sales are locked now. A correction or refund saved after the balances were read changes what is due."""
	for x in shared["businesses"]:
		names = [i["invoice"] for i in x["invoices"] if i["allocated"]]
		for name, e in balance_service.ledger(x["site_connection"], names).items():
			r = reviews[x["site_connection"], name]
			if {(p.payment, flt(p.amount, 3)) for p in e.rows} != {(p.payment, flt(p.amount, 3)) for p in r.rows}:
				raise InvalidStateError(_("A payment of {0} was just changed. Nothing was recorded. Load the balances again.").format(name))


def _refresh_sales(doc) -> None:
	pairs = {(p.intended_site, p.remote_invoice) for p in doc.payments}
	for sale in sorted({s for site, invoice in pairs for s in balance_service.sales_of(site, [invoice])}):
		balance_service.refresh_due(sale)


# ------------------------------------------------------------------------------------ after collecting


def reverse(name: str, reason: str):
	require_roles(MANAGE_ROLES)
	reason = clean_text(reason, 500)
	if not reason:
		raise SanvidhiPOSError(_("Enter the reason."))
	with transaction_guard(name):
		commit()
		frappe.db.get_value(DUE, name, "name", for_update=True)
		doc = frappe.get_doc(DUE, name)
		if doc.status != "Collected":
			raise InvalidStateError(_("{0} is already reversed.").format(name))
		for p in doc.payments:
			payment_service.refuse_final(p, name)
		if doc.counter_session:
			counter_service.hold_open(doc.counter_session)
		payment_service.mark_reversed(doc.payments)
		doc.update({"status": "Reversed", "reversed_by": frappe.session.user, "reversed_on": now_datetime(), "reversal_reason": reason})
		doc.flags.from_due_service = True
		doc.save(ignore_permissions=True)
		_refresh_sales(doc)
		log_operation("Due Collection Reversed", "Info", transaction=name, message=f"{flt(doc.amount)} {doc.currency}: {reason}")
		commit()
	return doc


def require_access(doc) -> None:
	from sanvidhi_pos.utils.permissions import AUDITOR, has_any_role

	if has_any_role(MANAGE_ROLES | {AUDITOR}) or (has_any_role(SELL_ROLES) and doc.cashier == frappe.session.user):
		return
	frappe.throw(_("You are not permitted to access {0}.").format(doc.name), frappe.PermissionError)


def view(doc) -> dict:
	names = site_names_map({i.site_connection for i in [*doc.invoices, *doc.exclusions]})
	return {
		"doc": {k: doc.get(k) for k in ("name", "status", "customer", "customer_name", "posting_datetime", "cashier", "terminal", "counter_session",
			"currency", "total_outstanding", "amount", "remaining_due", "allocation_method", "excluded_sites", "reversed_by", "reversed_on", "reversal_reason")},
		"cashier_name": frappe.utils.get_fullname(doc.cashier),
		"invoices": [{**{k: i.get(k) for k in ("site_connection", "remote_invoice", "posting_date", "invoice_total", "outstanding", "allocated", "remaining")},
			"site_name": names.get(i.site_connection, i.site_connection)} for i in doc.invoices],
		"exclusions": [{**{k: x.get(k) for k in ("site_connection", "remote_invoice", "problem", "outstanding", "outstanding_known", "currency", "reason", "excluded_on")},
			"site_name": names.get(x.site_connection, x.site_connection), "excluded_by": frappe.utils.get_fullname(x.excluded_by)} for x in doc.exclusions],
		"tenders": payment_service.tenders_of(doc.payments),
		"payments": payment_service.payment_rows(doc),
		"can_manage": is_manager(),
		"can_reverse": is_manager() and doc.status == "Collected" and not any(payment_service.is_final(p) for p in doc.payments)
			and (not doc.counter_session or frappe.db.get_value(counter_service.SESSION, doc.counter_session, "status") == "Open"),
	}
