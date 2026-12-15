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

A business whose balance cannot be read stops the collection: proportions without it would be wrong. A manager
may leave it out; that is saved on the collection.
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
from sanvidhi_pos.services import balance_service, counter_service, payment_service, posting_service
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


def _read_site(site: str, customer: str) -> tuple[list[dict], dict[str, list[dict]]]:
	conn = get_connection(site, purpose="dues")
	client = SiteClient(conn)
	base = [["company", "=", conn.company], ["customer", "=", customer], ["docstatus", "=", 1]]
	invoices = client.get_all_pages("Sales Invoice", fields=INVOICE_FIELDS, filters=[*base, ["is_return", "=", 0], ["outstanding_amount", ">", 0]],
		order_by="posting_date asc, name asc", max_rows=MAX_INVOICES, operation="Dues Lookup")
	credits: dict[str, list[dict]] = {}
	if invoices:
		for c in client.get_all_pages("Sales Invoice", fields=["name", "return_against", "grand_total", "rounded_total", "outstanding_amount"],
			filters=[*base, ["is_return", "=", 1], ["return_against", "in", [i["name"] for i in invoices]]], max_rows=MAX_INVOICES, operation="Dues Lookup"):
			credits.setdefault(c["return_against"], []).append(c)
	return invoices, credits


def _due_of(inv: dict, credits: list[dict], entry, batch, currency: str) -> dict:
	"""What can be collected for one invoice, and why if that is less than the site shows."""
	total = flt(inv.get("rounded_total") or inv.get("grand_total"), 3)
	outstanding = flt(inv["outstanding_amount"], 3)
	open_credit = sum(abs(flt(c["outstanding_amount"])) for c in credits)
	unposted = flt(entry.at_sale + entry.later - entry.posted, 3)
	due = max(flt(outstanding - open_credit - unposted + entry.refunded - entry.refund_posted, 3), 0)
	note = problem = None
	if inv["currency"] != currency or (inv.get("party_account_currency") or inv["currency"]) != inv["currency"]:
		problem = _("Kept in another currency ({0}). Collect it separately in ERPNext.").format(inv["currency"])
	elif batch and batch.status != "Submitted":
		problem = _("The sale {0} of this invoice is still being recovered. Finish it in Invoice Recovery first.").format(batch.transaction)
	else:
		# Paid on the site by an entry the POS does not know, while money recorded here is not posted: it may be
		# the same money. The lower figure is used, so nothing is collected twice.
		used_credit = sum(abs(flt(c.get("rounded_total") or c.get("grand_total"))) - abs(flt(c["outstanding_amount"])) for c in credits)
		foreign = flt(total - outstanding - entry.posted - max(used_credit - entry.refund_posted, 0), 2)
		if unposted > 0 and foreign > 0.005:
			note = _("{0} was entered in ERPNext and {1} at the POS is not linked to it. If it is the same money, a manager links the Payment Entry.").format(foreign, unposted)
	return {"invoice": inv["name"], "posting_date": str(inv["posting_date"]), "total": total, "site_outstanding": outstanding, "open_credit": flt(open_credit, 3),
		"unposted": unposted, "due": 0 if problem else due, "problem": problem, "note": note, "sale": batch.transaction if batch else None}


def balances(customer: str, pos_profile: str | None = None, exclude=None) -> dict:
	"""Live dues of a local customer, per business and invoice."""
	if not customer or not frappe.db.exists("Customer", customer):
		raise SanvidhiPOSError(_("Select a customer."))
	sites = _sites(pos_profile)
	exclude = {s for s in (exclude or []) if s in sites}
	if exclude and not is_manager():
		frappe.throw(_("Only a POS Manager can leave a business out of a collection."), frappe.PermissionError)
	mapped = dict(frappe.get_all(MAPPING, filters={"customer": customer, "enabled": 1, "site_connection": ["in", sites or [""]]},
		fields=["site_connection", "remote_customer"], as_list=True))
	names = site_names_map(sites)
	raw = {}
	for site in sites:
		if site in mapped and site not in exclude:
			try:
				raw[site] = _read_site(site, mapped[site])
			except (RemoteSiteError, SanvidhiPOSError) as e:
				raw[site] = str(e)

	commit()  # reading the sites took a while: look at the POS records as they are now
	found = {i["currency"] for r in raw.values() if not isinstance(r, str) for i in r[0]}
	default = frappe.defaults.get_global_default("currency")
	currency = default if default in found or not found else sorted(found)[0]
	businesses = []
	for site in sites:
		b = {"site_connection": site, "site_name": names.get(site, site), "remote_customer": mapped.get(site), "state": "ok", "error": None, "invoices": []}
		if site not in mapped:
			b["state"] = "not_linked"
		elif site in exclude:
			b["state"] = "left_out"
		elif isinstance(raw[site], str):
			b.update(state="unavailable", error=raw[site])
		else:
			invoices, credits = raw[site]
			ledger = balance_service.ledger(site, [i["name"] for i in invoices])
			batches = _batches(site, invoices)
			b["invoices"] = [_due_of(i, credits.get(i["name"], []), ledger[i["name"]], batches.get(i["name"]), currency) for i in invoices]
			b["invoices"] = [i for i in b["invoices"] if i["due"] or i["problem"] or i["note"]]
			if len(invoices) >= MAX_INVOICES:
				b.update(state="unavailable", error=_("More than {0} unpaid invoices. Collect for this business in ERPNext.").format(MAX_INVOICES))
		b["due"] = flt(sum(i["due"] for i in b["invoices"]), 3)
		businesses.append(b)
	out = {
		"customer": customer,
		"customer_name": frappe.db.get_value("Customer", customer, "customer_name"),
		"currency": currency,
		"digits": alloc.digits_of(currency),
		"businesses": businesses,
		"total_due": flt(sum(b["due"] for b in businesses), 3),
		"blocked": [b["site_name"] for b in businesses if b["state"] == "unavailable"],
		"can_exclude": is_manager(),
	}
	out["balance_hash"] = _fingerprint(out)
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
		[[i["invoice"], f"{i['due']:.3f}"] for i in x["invoices"]]) for x in b["businesses"])]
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
		"excess": float(result["unallocated"]), "remaining_due": float(result["remaining_due"]), "businesses": businesses}


def preview(balance_hash: str, payments) -> dict:
	require_roles(SELL_ROLES)
	b = frappe.cache.get_value(_cache_key(clean_text(balance_hash, 64)))
	if not b:
		raise InvalidStateError(_("These balances are no longer current. Load them again."))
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
		b = balances(customer, pos_profile, exclude)
		if b["blocked"]:
			raise InvalidStateError(_("The balance of {0} could not be read, so the payment cannot be shared correctly. Nothing was recorded.").format(", ".join(b["blocked"])))
		if b["balance_hash"] != balance_hash:
			raise InvalidStateError(_("The balances changed since they were shown. Nothing was recorded. Load them again and check the new allocation."))
		doc = _save(b, payments, request_id, pos_profile, terminal)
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


def _save(b: dict, payments, request_id: str, pos_profile: str | None, terminal: str | None):
	tenders = payment_service.build_tenders(payments)
	if any(t["status"] != payment_service.RECORDED for t in tenders):
		raise SanvidhiPOSError(_("Only money that was received can be collected. Remove pending and failed payments."))
	if not tenders:
		raise SanvidhiPOSError(_("Enter what the customer paid."))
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
		"excluded_sites": ", ".join(x["site_name"] for x in b["businesses"] if x["state"] == "left_out") or None,
		"invoices": [{"site_connection": x["site_connection"], "company": companies.get(x["site_connection"]), "remote_invoice": i["invoice"],
			"remote_customer": source[x["site_connection"], i["invoice"]][0]["remote_customer"], "posting_date": i["posting_date"],
			"invoice_total": source[x["site_connection"], i["invoice"]][1]["total"], "outstanding": i["due"], "allocated": i["allocated"],
			"remaining": i["remaining"]} for x in shared["businesses"] for i in x["invoices"]],
		"payments": rows,
	})
	doc.flags.from_due_service = True
	doc.insert(ignore_permissions=True)
	_refresh_sales(doc)
	log_operation("Dues Collected", "Info", transaction=doc.name, message=f"{b['customer']} {shared['collected']} {b['currency']} of {shared['total_due']}: "
		+ ", ".join(f"{r['remote_invoice']} [{r['intended_site']}] {r['mode_of_payment']} {r['amount']}" for r in rows)
		+ (f" | left out: {doc.excluded_sites}" if doc.excluded_sites else ""))
	return doc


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
	names = site_names_map({i.site_connection for i in doc.invoices})
	return {
		"doc": {k: doc.get(k) for k in ("name", "status", "customer", "customer_name", "posting_datetime", "cashier", "terminal", "counter_session",
			"currency", "total_outstanding", "amount", "remaining_due", "allocation_method", "excluded_sites", "reversed_by", "reversed_on", "reversal_reason")},
		"cashier_name": frappe.utils.get_fullname(doc.cashier),
		"invoices": [{**{k: i.get(k) for k in ("site_connection", "remote_invoice", "posting_date", "invoice_total", "outstanding", "allocated", "remaining")},
			"site_name": names.get(i.site_connection, i.site_connection)} for i in doc.invoices],
		"tenders": payment_service.tenders_of(doc.payments),
		"payments": payment_service.payment_rows(doc),
		"can_manage": is_manager(),
		"can_reverse": is_manager() and doc.status == "Collected" and not any(payment_service.is_final(p) for p in doc.payments)
			and (not doc.counter_session or frappe.db.get_value(counter_service.SESSION, doc.counter_session, "status") == "Open"),
	}
