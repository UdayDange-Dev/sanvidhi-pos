# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Payment Entries on the business sites: one per payment row, created once.

Off by default (`Post Payments to ERPNext` on the Site Connection). A payment is marked for posting when it is
recorded while the switch is on; payments recorded earlier are never posted.

posting_status of a marked payment:

    Not Posted ──claim──▶ Posting ──▶ Posted               read back from the site and matched
        ▲                    ├──▶ Verification Failed  the entry exists but does not match: a manager reconciles
        │                    ├──▶ Failed               the site refused it: a manager decides
        │                    └──▶ Outcome Unknown      no clear answer: the site is asked before anything is repeated
        └── the site could not be reached before anything was sent

Every attempt first looks for a Payment Entry with the payment's key in its remarks, so a repeated attempt finds
the entry of an earlier one instead of creating a second. Claiming commits before the first remote call.

After submitting, the entry and its invoice are read back: submitted, this company, customer, direction, method,
account, currency, amount, one allocation to this invoice, the payment's key, and the invoice's outstanding amount
lowered by exactly this payment. Only then is the payment Posted. A mismatch keeps the entry's number and becomes
Verification Failed: nothing automatic touches it again, and a manager's retry only reads and checks it again
(a new entry is created only after the manager cancelled the wrong one on the site).
"""

import frappe
from frappe import _
from frappe.utils import add_to_date, flt, get_datetime, getdate, now_datetime

from sanvidhi_pos.integrations import payment_accounts
from sanvidhi_pos.integrations import remote_payment_service as remote
from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.integrations.site_registry import get_connection
from sanvidhi_pos.services import reconciliation_service
from sanvidhi_pos.services.balance_service import BATCH, DUE, NOT_COUNTED, PAYMENT, TXN
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import InvalidStateError, RemoteSiteError, SanvidhiPOSError
from sanvidhi_pos.utils.idempotency import marker
from sanvidhi_pos.utils.permissions import MANAGE_ROLES, require_roles
from sanvidhi_pos.utils.validators import clean_text

CONN = "Sanvidhi Site Connection"
TOLERANCE = 0.005
#: A site that did not answer may still be working on the request: look again only after this long.
OUTCOME_WAIT_SECONDS = 180
STUCK_AFTER_MINUTES = 15
#: A payment whose background job never ran is picked up by the scheduler after this long.
FIRST_ATTEMPT_AFTER_MINUTES = 3
FIELDS = ("name", "parent", "parenttype", "mode_of_payment", "amount", "reference_no", "intended_site", "status", "recorded_on",
	"remote_invoice", "idempotency_key", "posting_due", "posting_status", "posting_attempts", "last_posting_attempt", "remote_payment_entry")
POSTED, VERIFICATION_FAILED = "Posted", "Verification Failed"
#: A manager may start these again; Verification Failed is only read and checked again.
MANUAL_STATES = ("Not Posted", "Outcome Unknown", "Failed", VERIFICATION_FAILED)


def posting_sites(sites) -> set[str]:
	return set(frappe.get_all(CONN, filters={"name": ["in", list(sites) or [""]], "post_payments": 1}, pluck="name"))


def require_ready(sites, modes) -> None:
	"""Refuse money for a business that posts payments but has no valid account for the method."""
	for site in sorted(posting_sites(sites)):
		conn = frappe.get_doc(CONN, site)
		valid = {r.mode_of_payment for r in conn.payment_accounts if r.check_status == "Valid"}
		for mode in modes:
			if mode not in valid:
				raise SanvidhiPOSError(_("{0} has no valid account for {1}. An administrator must set it on the Site Connection before this method can be used.").format(conn.site_name, mode))


# ------------------------------------------------------------------------------------ running


def enqueue(parenttype: str, parent: str) -> None:
	"""Post the marked payments of a sale, return or due collection, after the caller's commit."""
	if not frappe.db.exists(PAYMENT, {"parenttype": parenttype, "parent": parent, "posting_due": 1, "posting_status": "Not Posted"}):
		return
	if frappe.in_test or frappe.flags.sanvidhi_pos_sync:
		post_all(parenttype, parent)
		return
	frappe.enqueue("sanvidhi_pos.services.posting_service.post_all", queue="short", timeout=900, enqueue_after_commit=True,
		job_id=f"sanvidhi_pos::post::{parent}", deduplicate=True, parenttype=parenttype, parent=parent)


def post_all(parenttype: str, parent: str) -> None:
	for name in frappe.get_all(PAYMENT, filters={"parenttype": parenttype, "parent": parent, "posting_due": 1, "posting_status": "Not Posted"},
		pluck="name", order_by="idx asc"):
		post(name)


def _write(row, values: dict) -> None:
	# Saving a sale rewrites its payment rows. Touching the parent under its lock makes a save based on an older
	# copy fail instead of undoing this change.
	frappe.db.get_value(row.parenttype, row.parent, "name", for_update=True)
	frappe.db.set_value(PAYMENT, row.name, values, update_modified=False)
	frappe.db.set_value(row.parenttype, row.parent, "modified", now_datetime(), update_modified=False)
	commit()
	row.update(values)


def _claim(name: str, manual: bool):
	commit()  # nothing is pending; ends the old snapshot so that the reads below are current
	ref = frappe.db.get_value(PAYMENT, name, ["parent", "parenttype"], as_dict=True)
	if not ref:
		return None
	frappe.db.get_value(ref.parenttype, ref.parent, "name", for_update=True)
	row = frappe.db.get_value(PAYMENT, name, FIELDS, as_dict=True, for_update=True)
	allowed = MANUAL_STATES if manual else ("Not Posted", "Outcome Unknown")
	waiting = row.posting_status == "Outcome Unknown" and row.last_posting_attempt \
		and get_datetime(row.last_posting_attempt) > add_to_date(now_datetime(), seconds=-OUTCOME_WAIT_SECONDS)
	if not row.posting_due or row.status in NOT_COUNTED or row.posting_status not in allowed or not row.remote_invoice or waiting:
		commit()
		return None
	row.was = row.posting_status
	_write(row, {"posting_status": "Posting", "posting_attempts": int(row.posting_attempts or 0) + 1, "last_posting_attempt": now_datetime(),
		"posting_error": None})
	return row


def post(name: str, manual: bool = False) -> str | None:
	"""Bring one payment to Posted. Never raises for a failure of the site: it is recorded on the payment."""
	row = _claim(name, manual)
	if not row:
		return None
	sending = False
	try:
		conn = get_connection(row.intended_site, purpose="payments")
		client = SiteClient(conn, transaction=row.parent)
		entry = _existing(client, conn, row, manual)
		before = None  # the invoice's outstanding amount just before this attempt created the entry
		if not entry:
			payload, before = _build(client, conn, row)
			sending = True
			entry = remote.create(client, payload)
		if int(entry.get("docstatus") or 0) == 0:
			sending = True
			entry = remote.submit(client, entry)
		problem, outstanding = _verify(client, conn, row, entry["name"], before)
		now = now_datetime()
		if problem:
			_write(row, {"posting_status": VERIFICATION_FAILED, "remote_payment_entry": entry["name"], "posted_on": now, "posting_verified_on": None,
				"remote_outstanding_after": outstanding, "posting_error": problem[:1000]})
			log_operation("Payment Verification", "Failed", site=conn.name, transaction=row.parent, message=f"{entry['name']}: {problem}")
		else:
			_write(row, {"posting_status": POSTED, "remote_payment_entry": entry["name"], "posted_on": now, "posting_verified_on": now,
				"remote_outstanding_after": outstanding, "posting_error": None})
			log_operation("Payment Posted", "Success", site=conn.name, transaction=row.parent,
				message=f"{row.mode_of_payment} {flt(row.amount)} -> {entry['name']} for {row.remote_invoice}, outstanding {outstanding}")
	except RemoteSiteError as e:
		if not e.retryable and not e.outcome_unknown:
			state = "Failed"
		else:  # after the request left, no answer is not a "no"
			state = "Outcome Unknown" if sending else "Not Posted"
		_failed(row, _kept(row, state, sending), str(e))
	except reconciliation_service.PostingMustWait as e:
		_failed(row, _kept(row, "Not Posted", sending), str(e))
	except SanvidhiPOSError as e:
		_failed(row, _kept(row, "Failed", sending), str(e))
	commit()
	return row.posting_status


def _kept(row, state: str, sending: bool) -> str:
	"""A manager's check of a mismatched entry that could not finish leaves it mismatched: it is never handed to the
	automatic retries, which would treat it as not posted."""
	return VERIFICATION_FAILED if row.get("was") == VERIFICATION_FAILED and not sending else state


def _failed(row, state: str, message: str) -> None:
	_write(row, {"posting_status": state, "posting_error": message[:1000]})
	log_operation("Payment Posting", "Failed", site=row.intended_site, transaction=row.parent, message=f"{state}: {message}")


def _existing(client, conn, row, manual: bool) -> dict | None:
	found = remote.find_by_key(client, conn, row.idempotency_key)
	live = [f for f in found if int(f.get("docstatus") or 0) in (0, 1)]
	if len(live) > 1:
		raise SanvidhiPOSError(_("More than one Payment Entry on {0} carries this payment's key: {1}. Check them there.").format(
			conn.site_name, ", ".join(f["name"] for f in live)))
	if live:
		return remote.fetch(client, live[0]["name"])
	if found and not manual:
		raise SanvidhiPOSError(_("Payment Entry {0} was cancelled on {1}. A manager must decide whether it is posted again.").format(found[0]["name"], conn.site_name))
	return None


def _is_refund(row) -> bool:
	return row.parenttype == TXN and bool(frappe.db.get_value(TXN, row.parent, "is_return"))


def _customer(row) -> str | None:
	if row.parenttype == DUE:
		return frappe.db.get_value("Sanvidhi Due Collection Invoice", {"parent": row.parent, "site_connection": row.intended_site,
			"remote_invoice": row.remote_invoice}, "remote_customer")
	return frappe.db.get_value(BATCH, {"transaction": row.parent, "site_connection": row.intended_site}, "remote_customer")


def _build(client, conn, row) -> tuple[dict, float]:
	"""The Payment Entry, after checking the invoice and the account as they are on the site right now, and the
	invoice's outstanding amount it was checked against."""
	refund = _is_refund(row)
	invoice = client.get_doc("Sales Invoice", row.remote_invoice, operation="Payment Posting")
	_check_invoice(conn, invoice, row, refund)
	reconciliation_service.check_before_posting(client, conn, invoice, refund, row.name)
	account = next((a for a in conn.payment_accounts if a.mode_of_payment == row.mode_of_payment), None)
	if not account:
		raise SanvidhiPOSError(_("{0} has no account for {1}. Set it on the Site Connection.").format(conn.site_name, row.mode_of_payment))
	problem = payment_accounts.check_rows(conn, [account], client)[row.mode_of_payment]
	if problem:
		raise SanvidhiPOSError(problem)
	payload = remote.build_payload(conn, invoice, amount=flt(row.amount), refund=refund, account=account.remote_account,
		mode=account.remote_mode_of_payment, date=str(getdate(row.recorded_on)), reference=row.reference_no or row.parent,
		key=row.idempotency_key, source=row.parent)
	return payload, flt(invoice.get("outstanding_amount"))


def _verify(client, conn, row, name: str, before: float | None) -> tuple[str | None, float | None]:
	"""Read the submitted entry and its invoice back from the site: (what does not match, the invoice's outstanding).

	`before` is the outstanding amount the entry was created against; it is None when an earlier attempt created the
	entry, and then the outstanding amount is recorded but cannot be compared."""
	refund = _is_refund(row)
	invoice = client.get_doc("Sales Invoice", row.remote_invoice, operation="Payment Verification")
	outstanding = flt(invoice.get("outstanding_amount"))
	entry = remote.fetch(client, name)
	if not entry:
		return _("Payment Entry {0} could not be found on {1} after it was submitted.").format(name, conn.site_name), outstanding
	amount = flt(row.amount)
	allocated_wanted = -amount if refund else amount
	account = next((a for a in conn.payment_accounts if a.mode_of_payment == row.mode_of_payment), None)
	mine = [r for r in entry.get("references") or [] if r.get("reference_doctype") == "Sales Invoice" and r.get("reference_name") == row.remote_invoice]
	others = [r.get("reference_name") for r in entry.get("references") or [] if r not in mine]
	allocated = flt(sum(flt(r.get("allocated_amount")) for r in mine), 3)
	party_currency = entry.get("paid_to_account_currency" if refund else "paid_from_account_currency")
	money_account = entry.get("paid_from" if refund else "paid_to")
	problems = [message for ok, message in (
		(int(entry.get("docstatus") or 0) == 1, _("it is not submitted")),
		(entry.get("company") == conn.company, _("company {0} instead of {1}").format(entry.get("company"), conn.company)),
		(entry.get("payment_type") == ("Pay" if refund else "Receive"), _("it is a {0} entry").format(entry.get("payment_type"))),
		(entry.get("party_type") == "Customer" and entry.get("party") == invoice.get("customer"),
			_("customer {0} instead of {1}").format(entry.get("party"), invoice.get("customer"))),
		(not party_currency or not invoice.get("currency") or party_currency == invoice.get("currency"),
			_("currency {0} instead of {1}").format(party_currency, invoice.get("currency"))),
		(abs(flt(entry.get("paid_amount")) - amount) <= TOLERANCE, _("amount {0} instead of {1}").format(flt(entry.get("paid_amount")), amount)),
		(not account or entry.get("mode_of_payment") == account.remote_mode_of_payment,
			_("mode of payment {0} instead of {1}").format(entry.get("mode_of_payment"), account and account.remote_mode_of_payment)),
		(not account or money_account == account.remote_account, _("account {0} instead of {1}").format(money_account, account and account.remote_account)),
		(bool(row.idempotency_key) and marker(row.idempotency_key) in (entry.get("remarks") or ""), _("it does not carry this payment's key")),
		(len(mine) == 1 and abs(allocated - allocated_wanted) <= TOLERANCE,
			_("{0} allocated to {1} instead of {2}").format(allocated, row.remote_invoice, allocated_wanted)),
		(not others, _("it also pays {0}").format(", ".join(str(o) for o in others))),
		(int(invoice.get("docstatus") or 0) == 1, _("invoice {0} is no longer submitted").format(row.remote_invoice)),
		(before is None or abs(outstanding - flt(before - allocated_wanted, 3)) <= TOLERANCE,
			_("invoice {0} has {1} outstanding instead of {2}").format(row.remote_invoice, outstanding, before is not None and flt(before - allocated_wanted, 3))),
	) if not ok]
	if not problems:
		return None, outstanding
	return _("Payment Entry {0} on {1} does not match this payment: {2}. A manager must check it there and reconcile it.").format(
		name, conn.site_name, "; ".join(problems)), outstanding


def _check_invoice(conn, invoice: dict, row, refund: bool) -> None:
	name = invoice.get("name")
	if int(invoice.get("docstatus") or 0) != 1:
		raise SanvidhiPOSError(_("{0} is not a submitted invoice on {1}.").format(name, conn.site_name))
	if invoice.get("company") != conn.company or (_customer(row) and invoice.get("customer") != _customer(row)):
		raise SanvidhiPOSError(_("{0} on {1} belongs to another company or customer.").format(name, conn.site_name))
	if bool(int(invoice.get("is_return") or 0)) != refund:
		raise SanvidhiPOSError(_("{0} on {1} is not the kind of invoice this payment belongs to.").format(name, conn.site_name))
	if invoice.get("party_account_currency") and invoice["party_account_currency"] != invoice.get("currency"):
		raise SanvidhiPOSError(_("{0} is kept in another currency than its receivable account. Post this payment in ERPNext.").format(name))
	open_amount = flt(invoice.get("outstanding_amount")) * (-1 if refund else 1)
	if open_amount + TOLERANCE < flt(row.amount):
		raise SanvidhiPOSError(_("Only {0} is open on {1}, but the payment is {2}. If it was already entered in ERPNext, link that Payment Entry.").format(
			max(open_amount, 0), name, flt(row.amount)))


# ------------------------------------------------------------------------------------ scheduler


def auto_post() -> None:
	"""Scheduler: payments whose job never ran, could not reach the site, or got no clear answer."""
	for name in frappe.get_all(PAYMENT, filters={"posting_status": "Posting", "last_posting_attempt": ["<", add_to_date(now_datetime(), minutes=-STUCK_AFTER_MINUTES)]},
		pluck="name", limit=50):
		row = frappe.db.get_value(PAYMENT, name, FIELDS, as_dict=True)
		_failed(row, "Outcome Unknown", _("The posting was interrupted. The business site is asked before it is repeated."))
	conns = {c.name: c for c in frappe.get_all(CONN, filters={"enabled": 1, "post_payments": 1},
		fields=["name", "enable_automatic_retry", "max_retry_attempts", "retry_backoff_minutes"])}
	if not conns:
		return
	now = now_datetime()
	for r in frappe.get_all(PAYMENT, filters={"posting_due": 1, "posting_status": ["in", ["Not Posted", "Outcome Unknown"]], "status": ["not in", NOT_COUNTED],
		"intended_site": ["in", list(conns)], "remote_invoice": ["is", "set"]}, fields=["name", "intended_site", "posting_attempts", "last_posting_attempt", "recorded_on"],
		order_by="recorded_on asc, parent asc, idx asc", limit=100):
		conn, tries = conns[r.intended_site], int(r.posting_attempts or 0)
		if not tries:
			ready = get_datetime(r.recorded_on) < add_to_date(now, minutes=-FIRST_ATTEMPT_AFTER_MINUTES)
		else:
			wait = max(int(conn.retry_backoff_minutes or 5), 1) * tries
			ready = conn.enable_automatic_retry and tries < int(conn.max_retry_attempts or 0) \
				and get_datetime(r.last_posting_attempt) < add_to_date(now, minutes=-wait)
		if ready:
			post(r.name)


# ------------------------------------------------------------------------------------ manager actions


def _row_of(parenttype: str, parent: str, payment: str):
	if parenttype not in (TXN, DUE):
		raise SanvidhiPOSError(_("Invalid payment."))
	row = frappe.db.get_value(PAYMENT, {"name": payment, "parent": parent, "parenttype": parenttype}, FIELDS, as_dict=True)
	if not row:
		raise SanvidhiPOSError(_("This payment does not exist any more. Reload the page."))
	return row


def retry(parenttype: str, parent: str, payment: str) -> str:
	require_roles(MANAGE_ROLES)
	row = _row_of(parenttype, parent, payment)
	if not row.posting_due:
		raise InvalidStateError(_("This payment was recorded while posting was off, so the POS does not post it. Enter it in ERPNext and link the Payment Entry."))
	if row.posting_status == POSTED:
		raise InvalidStateError(_("This payment is already posted as {0}.").format(row.remote_payment_entry))
	log_operation("Posting Retry Requested", "Info", site=row.intended_site, transaction=parent,
		message=f"{row.mode_of_payment} {flt(row.amount)}" + (f" (check {row.remote_payment_entry} again)" if row.posting_status == VERIFICATION_FAILED else ""))
	state = post(payment, manual=True)
	if state is None:
		raise InvalidStateError(_("This payment is being posted, or the business site may still be working on the last attempt. Try again in {0} minutes.").format(
			OUTCOME_WAIT_SECONDS // 60))
	return state


def link_entry(parenttype: str, parent: str, payment: str, payment_entry: str, reason: str) -> str:
	"""Record that a payment was entered in ERPNext by hand. Read-only on the site: the entry must fit the payment.
	Returns the invoice or credit note."""
	require_roles(MANAGE_ROLES)
	reason = clean_text(reason, 500)
	if not reason:
		raise SanvidhiPOSError(_("Enter the reason: how do you know that this is the same money?"))
	row = _row_of(parenttype, parent, payment)
	name = clean_text(payment_entry, 140)
	if not name:
		raise SanvidhiPOSError(_("Enter the number of the Payment Entry."))
	if row.status in NOT_COUNTED or row.posting_status not in ("Not Posted", "Failed", "Outcome Unknown"):
		raise InvalidStateError(_("This payment is {0} / {1} and cannot be linked.").format(row.status, row.posting_status))
	invoice = row.remote_invoice or frappe.db.get_value(BATCH, {"transaction": parent, "site_connection": row.intended_site, "status": "Submitted"}, "remote_invoice")
	if not invoice:
		raise InvalidStateError(_("The business has not issued the invoice of this payment yet."))
	conn = get_connection(row.intended_site, purpose="dues")
	entry = remote.fetch(SiteClient(conn, transaction=parent), name)
	if not entry or int(entry.get("docstatus") or 0) != 1:
		raise SanvidhiPOSError(_("{0} is not a submitted Payment Entry on {1}.").format(name, conn.site_name))
	wanted = "Pay" if _is_refund(row) else "Receive"
	if entry.get("company") != conn.company or entry.get("payment_type") != wanted or (_customer(row) and entry.get("party") != _customer(row)):
		raise SanvidhiPOSError(_("{0} has another company, customer or direction than this payment.").format(name))
	party_currency = entry.get("paid_to_account_currency" if wanted == "Pay" else "paid_from_account_currency")
	currency = frappe.db.get_value(parenttype, parent, "currency")
	if party_currency and currency and party_currency != currency:
		raise SanvidhiPOSError(_("{0} is in {1}, the payment is in {2}.").format(name, party_currency, currency))
	allocated = sum(abs(flt(r.get("allocated_amount"))) for r in entry.get("references") or [] if r.get("reference_name") == invoice)

	commit()
	frappe.db.get_value(CONN, conn.name, "name", for_update=True)  # two links to the same entry wait for each other
	row = _row_of(parenttype, parent, payment)
	if row.posting_status not in ("Not Posted", "Failed", "Outcome Unknown"):
		raise InvalidStateError(_("This payment has just changed. Reload the page."))
	used = sum(flt(a) for a in frappe.get_all(PAYMENT, filters={"intended_site": conn.name, "remote_payment_entry": name, "remote_invoice": invoice,
		"posting_status": "Posted"}, pluck="amount"))
	if allocated + TOLERANCE < used + flt(row.amount):
		raise SanvidhiPOSError(_("{0} pays {1} of invoice {2}, of which {3} is already linked. It does not cover {4}.").format(
			name, flt(allocated), invoice, flt(used), flt(row.amount)))
	# read back above: submitted, company, direction, customer, currency and enough allocated to this invoice
	_write(row, {"posting_status": POSTED, "remote_payment_entry": name, "remote_invoice": invoice, "posted_on": now_datetime(),
		"posting_verified_on": now_datetime(), "posting_error": None})
	reconciliation_service.record_decision(conn.name, _original(row, invoice), "Linked", reason, amount=row.amount, voucher_type="Payment Entry", voucher=name,
		document=invoice, payment=row, values={"remote_customer": entry.get("party")})
	commit()
	return invoice


def _original(row, document: str) -> str:
	"""The invoice a payment or refund belongs to."""
	if _is_refund(row):
		return frappe.db.get_value(BATCH, {"transaction": row.parent, "site_connection": row.intended_site, "status": "Submitted"}, "return_against_invoice") or document
	return document


def release_entry(parenttype: str, parent: str, payment: str, reason: str) -> str:
	"""Undo a link: the entry was cancelled on the site or pays something else there, or it was linked by mistake.
	An entry that the POS created and that is still valid there stays linked. Returns the invoice or credit note."""
	require_roles(MANAGE_ROLES)
	row = _row_of(parenttype, parent, payment)
	reason = clean_text(reason, 500)
	if not reason:
		raise SanvidhiPOSError(_("Enter the reason."))
	if row.posting_status not in (POSTED, VERIFICATION_FAILED) or not row.remote_payment_entry or row.status in NOT_COUNTED:
		raise InvalidStateError(_("This payment is not linked to a Payment Entry."))
	conn = get_connection(row.intended_site, purpose="dues")
	name, document = row.remote_payment_entry, row.remote_invoice
	entry = remote.fetch(SiteClient(conn, transaction=parent), name)
	pays = bool(entry) and int(entry.get("docstatus") or 0) == 1 and any(r.get("reference_name") == document for r in entry.get("references") or [])
	if pays and marker(row.idempotency_key or "") in (entry.get("remarks") or ""):
		raise InvalidStateError(_("{0} was created by the POS for this payment and is still valid on {1}. If it is wrong, cancel it there first.").format(name, conn.site_name))
	commit()
	frappe.db.get_value(CONN, conn.name, "name", for_update=True)
	row = _row_of(parenttype, parent, payment)
	if row.posting_status not in (POSTED, VERIFICATION_FAILED) or row.remote_payment_entry != name:
		raise InvalidStateError(_("This payment has just changed. Reload the page."))
	_write(row, {"posting_status": "Failed" if row.posting_due else "Not Posted", "remote_payment_entry": None, "posted_on": None,
		"posting_verified_on": None, "remote_outstanding_after": None, "posting_error": _("Released from {0}: {1}").format(name, reason)[:1000]})
	reconciliation_service.record_decision(conn.name, _original(row, document), "Released", reason, amount=row.amount, voucher_type="Payment Entry", voucher=name,
		document=document, payment=row)
	commit()
	return document
