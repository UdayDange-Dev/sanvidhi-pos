# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Physical cash-drawer management: counter sessions and cash movements.

This is drawer tracking at the counter, not accounting and not settlement between businesses:

- nothing here creates a Payment Entry, touches a business site or moves money between companies;
- "cash" means a payment whose ERPNext Mode of Payment has type *Cash*; UPI, card, bank and other
  modes are reported but never counted as drawer cash;
- a payment belongs to the session that was open when it was recorded (stored on the payment row),
  so it is counted once, in the drawer it physically entered;
- which business a cash payment is for (`intended_site`) says nothing about where the notes are: all of it is in
  this drawer until it is taken out. Amounts left due were never received and are not in any figure.

    Expected closing cash = opening + cash sales + cash from dues + cash in - cash out - cash refunds (+ manager adjustments)
    Variance              = counted - expected

Opening and counted cash are never typed as totals: the cashier counts notes and coins, and the total is
calculated here from the denomination count (`utils/denominations.py`).
"""

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from sanvidhi_pos.utils import denominations as cash_count
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.db import commit
from sanvidhi_pos.utils.exceptions import InvalidStateError, SanvidhiPOSError
from sanvidhi_pos.utils.paging import page_args, paged
from sanvidhi_pos.utils.permissions import (
	MANAGE_ROLES,
	SELL_ROLES,
	VIEW_ROLES,
	can_use_profile,
	has_any_role,
	is_manager,
	require_roles,
)
from sanvidhi_pos.utils.validators import clean_text

SESSION = "Sanvidhi POS Counter Session"
MOVEMENT = "Sanvidhi POS Cash Movement"
TERMINAL = "Sanvidhi POS Terminal"
TXN = "Sanvidhi POS Transaction"
PAYMENT = "Sanvidhi POS Payment"
DUE = "Sanvidhi Due Collection"

# A sale's cash counts while its invoices exist or are being created. Cash recorded on a checkout that
# then failed or was cancelled is reported separately (it was normally handed back) and not counted.
COUNTED_SALE_STATUSES = ("Processing", "Completed", "Partially Completed")
COUNTED_REFUND_STATUSES = ("Completed", "Partially Completed")
# Payment attempts that brought no money (see payment_service).
NOT_RECEIVED = ("Pending", "Failed", "Reversed")
BLOCKING_STATUSES = ("Pending", "Processing")
MAX_AMOUNT = 10**9


# ------------------------------------------------------------------------------------ helpers


def _amount(value, *, allow_zero=True, allow_negative=False) -> float:
	# flt() turns any text into 0; an amount typed wrongly must be refused, not recorded as zero.
	if value is None or isinstance(value, bool):
		raise SanvidhiPOSError(_("Invalid amount."))
	try:
		amount = round(float(str(value).strip()), 2)
	except (TypeError, ValueError):
		raise SanvidhiPOSError(_("Invalid amount."))
	if amount != amount or abs(amount) > MAX_AMOUNT:
		raise SanvidhiPOSError(_("Invalid amount."))
	if amount < 0 and not allow_negative:
		raise SanvidhiPOSError(_("The amount cannot be negative."))
	if amount == 0 and not allow_zero:
		raise SanvidhiPOSError(_("The amount must not be zero."))
	return amount


def is_cash_mode(mode_of_payment: str | None) -> bool:
	return bool(mode_of_payment) and frappe.db.get_value("Mode of Payment", mode_of_payment, "type") == "Cash"


def cash_modes() -> list[str]:
	return frappe.get_all("Mode of Payment", filters={"enabled": 1, "type": "Cash"}, pluck="name", order_by="name asc")


def drawer_currency() -> str:
	currency = frappe.defaults.get_global_default("currency")
	if not currency:
		raise SanvidhiPOSError(_("Set a default currency in System Settings / Global Defaults before opening a counter."))
	return currency


def terminal_requires_session(terminal: str | None, pos_profile: str | None) -> bool:
	if terminal and frappe.db.get_value(TERMINAL, terminal, "require_counter_session"):
		return True
	return bool(pos_profile and frappe.db.get_value("Sanvidhi POS Profile", pos_profile, "require_counter_session"))


def open_sessions(terminal: str | None = None, cashier: str | None = None) -> list[str]:
	filters = {"status": "Open", "docstatus": 0}
	if terminal:
		filters["terminal"] = terminal
	if cashier:
		filters["cashier"] = cashier
	return frappe.get_all(SESSION, filters=filters, pluck="name", order_by="creation asc")


def active_session(terminal: str | None, user: str | None = None) -> str | None:
	"""The open session of this user on this terminal."""
	user = user or frappe.session.user
	if not terminal:
		return None
	names = open_sessions(terminal, user)
	return names[0] if names else None


def session_for_payment(txn, user: str | None = None) -> str | None:
	"""The drawer a payment recorded now goes into.

	The user's own open session on the transaction's terminal; for a manager recording at a counter,
	the single open session on that terminal; otherwise the user's single open session anywhere.
	"""
	user = user or frappe.session.user
	if txn.terminal:
		mine = open_sessions(txn.terminal, user)
		if mine:
			return hold_open(mine[0])
		if is_manager(user):
			on_terminal = open_sessions(txn.terminal)
			if len(on_terminal) == 1:
				return hold_open(on_terminal[0])
	mine_anywhere = open_sessions(cashier=user)
	return hold_open(mine_anywhere[0]) if len(mine_anywhere) == 1 else None


def hold_open(session: str) -> str:
	"""Keep the session open until the caller commits: `close_session` waits on the same row, so a payment
	or a confirmed checkout is either in its figures or refused, never added to a drawer being closed."""
	if frappe.db.get_value(SESSION, session, "status", for_update=True) != "Open":
		raise InvalidStateError(_("Counter session {0} has just been closed. Reload the page and try again.").format(session))
	return session


def require_checkout_session(txn, hold: bool = False) -> str | None:
	"""Called before a sale is prepared or confirmed. Returns the session to record on the transaction.
	`hold` (confirm only): keep it open until the caller commits. Preparing talks to the business sites for
	a while, so it does not hold the drawer; confirming checks the session again."""
	if txn.is_return:
		return txn.counter_session
	required = terminal_requires_session(txn.terminal, txn.pos_profile)
	if required and not txn.terminal:
		raise InvalidStateError(_("POS Profile {0} needs a POS counter with an open counter session. Select a POS counter first.").format(txn.pos_profile))
	session = active_session(txn.terminal) if txn.terminal else None
	if required and not session:
		raise InvalidStateError(_("Open POS counter {0} (opening cash) before checking out.").format(txn.terminal))
	return hold_open(session) if session and hold else session


def _get_session(name: str, *, for_update=False):
	if for_update and name:
		# Lock first, read afterwards. Under REPEATABLE READ every plain read sees the data as of the first
		# one in the database transaction; reading before waiting for the lock would miss the payments
		# recorded while waiting. Nothing has been written yet, so the commit only ends the old snapshot.
		commit()
		frappe.db.get_value(SESSION, name, "name", for_update=True)
	if not name or not frappe.db.exists(SESSION, name):
		raise SanvidhiPOSError(_("Counter session {0} does not exist.").format(name or ""))
	return frappe.get_doc(SESSION, name)


def require_session_access(session, write: bool = False) -> None:
	"""Viewers read all; cashiers read and act on their own sessions only."""
	user = frappe.session.user
	if has_any_role(MANAGE_ROLES):
		return
	if session.cashier == user and has_any_role(SELL_ROLES):
		return
	if not write and has_any_role({"Sanvidhi POS Auditor"}):
		return
	frappe.throw(_("You are not permitted to access counter session {0}.").format(session.name), frappe.PermissionError)


# ------------------------------------------------------------------------------------ figures


def _empty_site(site: str | None) -> dict:
	return {"site_connection": site or None, "cash_sales": 0.0, "cash_dues": 0.0, "cash_refunds": 0.0}


def _due_payments(session_name: str) -> list[dict]:
	"""Money received in this session for invoices sold earlier."""
	P = frappe.qb.DocType(PAYMENT)
	D = frappe.qb.DocType(DUE)
	rows = (
		frappe.qb.from_(P).join(D).on(P.parent == D.name)
		.select(P.mode_of_payment, P.amount, P.is_cash, P.intended_site, P.reference_no, P.recorded_by, P.recorded_on,
			D.name.as_("transaction"), D.status, D.customer_name)
		.where(P.counter_session == session_name).where(P.parenttype == DUE).where(P.status.notin(NOT_RECEIVED)).orderby(P.recorded_on)
	).run(as_dict=True)
	for r in rows:
		r.update(is_due=1, is_return=0)
	return rows


def compute(session_name: str) -> dict:
	"""Live figures of a session, from its opening float, payments and movements."""
	s = frappe.db.get_value(SESSION, session_name, ["name", "opening_cash", "currency"], as_dict=True)
	P = frappe.qb.DocType(PAYMENT)
	T = frappe.qb.DocType(TXN)
	rows = (
		frappe.qb.from_(P)
		.join(T).on(P.parent == T.name)
		.select(P.name, P.amount, P.is_cash, P.mode_of_payment, P.intended_site, P.reference_no,
			T.name.as_("transaction"), T.status, T.is_return, T.customer_name)
		.where(P.counter_session == session_name)
		.where(P.parenttype == TXN)
		.where(P.status.notin(NOT_RECEIVED))
		.orderby(P.recorded_on)
	).run(as_dict=True)

	cash_sales = cash_refunds = cash_dues = non_cash = 0.0
	uncounted = []
	by_site: dict[str | None, dict] = {}
	sales_with_cash = set()
	for r in rows:
		amount = flt(r.amount)
		if not r.is_cash:
			if not r.is_return and r.status in COUNTED_SALE_STATUSES:
				non_cash += amount
			continue
		counted = (r.status in COUNTED_REFUND_STATUSES) if r.is_return else (r.status in COUNTED_SALE_STATUSES)
		if not counted:
			uncounted.append({"transaction": r.transaction, "status": r.status, "amount": amount, "is_return": r.is_return})
			continue
		entry = by_site.setdefault(r.intended_site or None, _empty_site(r.intended_site))
		if r.is_return:
			cash_refunds += amount
			entry["cash_refunds"] += amount
		else:
			cash_sales += amount
			entry["cash_sales"] += amount
			sales_with_cash.add(r.transaction)

	for r in _due_payments(session_name):
		if not r.is_cash:
			non_cash += flt(r.amount)
			continue
		cash_dues += flt(r.amount)
		by_site.setdefault(r.intended_site, _empty_site(r.intended_site))["cash_dues"] += flt(r.amount)

	moves = frappe.get_all(MOVEMENT, filters={"counter_session": session_name, "docstatus": 1},
		fields=["movement_type", "amount", "after_closing"])
	cash_in = sum(flt(m.amount) for m in moves if m.movement_type == "Cash In")
	cash_out = sum(flt(m.amount) for m in moves if m.movement_type == "Cash Out")
	adjustments = sum(flt(m.amount) for m in moves if m.movement_type == "Adjustment" and not m.after_closing)
	post_close = sum(flt(m.amount) for m in moves if m.movement_type == "Adjustment" and m.after_closing)

	expected = flt(flt(s.opening_cash) + cash_sales + cash_dues + cash_in - cash_out - cash_refunds + adjustments, 2)
	names = {}
	site_codes = [k for k in by_site if k]
	if site_codes:
		names = dict(frappe.get_all("Sanvidhi Site Connection", filters={"name": ["in", site_codes]}, fields=["name", "site_name"], as_list=True))
	businesses = []
	for code, entry in by_site.items():
		entry["site_name"] = names.get(code, code) if code else None
		entry["net_cash"] = flt(entry["cash_sales"] + entry["cash_dues"] - entry["cash_refunds"], 2)
		businesses.append(entry)

	blocking = frappe.get_all(TXN, filters={"counter_session": session_name, "status": ["in", BLOCKING_STATUSES]},
		fields=["name", "status", "last_error"], order_by="creation asc")
	return {
		"opening_cash": flt(s.opening_cash, 2),
		"cash_sales": flt(cash_sales, 2),
		"cash_dues": flt(cash_dues, 2),
		"cash_in": flt(cash_in, 2),
		"cash_out": flt(cash_out, 2),
		"cash_refunds": flt(cash_refunds, 2),
		"adjustments": flt(adjustments, 2),
		"post_close_adjustments": flt(post_close, 2),
		"expected_cash": expected,
		"non_cash_total": flt(non_cash, 2),
		"sale_count": len(sales_with_cash),
		"cash_by_business": businesses,
		"uncounted": uncounted,
		"blocking_transactions": [b.name for b in blocking],
		"blocking_checkouts": blocking,
		"currency": s.currency,
	}


# ------------------------------------------------------------------------------------ actions


def variance_status(variance) -> str:
	v = flt(variance, 2)
	return "Cash Matched" if abs(v) < 0.005 else "Cash Short" if v < 0 else "Cash Excess"


def open_session(terminal: str, denominations, opening_notes: str | None = None, opening_cash=None) -> "frappe.model.document.Document":
	"""Open a drawer. `denominations`: the counted notes and coins; their total is the opening cash.
	`opening_cash`, if sent, is only checked against that total."""
	require_roles(SELL_ROLES)
	term = frappe.db.get_value(TERMINAL, terminal, ["name", "enabled", "pos_profile", "allow_multiple_sessions", "terminal_name"], as_dict=True, for_update=True)
	if not term or not term.enabled:
		raise SanvidhiPOSError(_("POS Counter {0} is not available.").format(terminal or ""))
	if not frappe.db.get_value("Sanvidhi POS Profile", term.pos_profile, "enabled") or not can_use_profile(term.pos_profile):
		frappe.throw(_("You are not assigned to POS counter {0}.").format(term.terminal_name), frappe.PermissionError)
	rows, amount = cash_count.count(denominations, opening_cash)
	user = frappe.session.user

	if open_sessions(cashier=user, terminal=terminal):
		raise InvalidStateError(_("You already have an open counter session on {0}.").format(term.terminal_name))
	others = open_sessions(terminal=terminal)
	if others and not term.allow_multiple_sessions:
		cashier = frappe.db.get_value(SESSION, others[0], "cashier")
		raise InvalidStateError(_("POS Counter {0} already has an open counter session ({1}, {2}). Close it first.").format(
			term.terminal_name, others[0], frappe.utils.get_fullname(cashier)))

	doc = frappe.get_doc({
		"doctype": SESSION,
		"terminal": terminal,
		"pos_profile": term.pos_profile,
		"cashier": user,
		"status": "Open",
		"currency": drawer_currency(),
		"opening_datetime": now_datetime(),
		"opening_cash": amount,
		"opening_denominations": rows,
		"opening_notes": clean_text(opening_notes, 1000) or None,
	})
	doc.flags.from_counter_service = True
	doc.insert(ignore_permissions=True)
	log_operation("Counter Opened", "Info", transaction=doc.name, message=f"{terminal} opening {amount} {doc.currency} (counted by denomination)")
	commit()
	return doc


def record_movement(session: str, movement_type: str, amount, reason: str, reference_no: str | None = None,
	notes: str | None = None) -> "frappe.model.document.Document":
	require_roles(SELL_ROLES)
	if movement_type not in ("Cash In", "Cash Out", "Adjustment"):
		raise SanvidhiPOSError(_("Invalid movement type."))
	doc = _get_session(session, for_update=True)
	require_session_access(doc, write=True)
	manager = is_manager()
	reason = clean_text(reason, 140)
	if not reason:
		raise SanvidhiPOSError(_("A reason is required for every cash movement."))

	after_closing = False
	if movement_type == "Adjustment":
		if not manager:
			frappe.throw(_("Only a POS Manager can record a cash adjustment."), frappe.PermissionError)
		value = _amount(amount, allow_zero=False, allow_negative=True)
		after_closing = doc.status == "Closed"
	else:
		if doc.status != "Open":
			raise InvalidStateError(_("Counter session {0} is closed. A correction must be recorded by a manager as an adjustment.").format(doc.name))
		value = _amount(amount, allow_zero=False)

	if movement_type == "Cash Out":
		limit = flt(frappe.get_cached_doc("Sanvidhi POS Settings").cashier_cash_out_limit)
		if not manager and value > limit:
			frappe.throw(_("A cash out of {0} needs a POS Manager (cashier limit {1}).").format(
				frappe.format_value(value, {"fieldtype": "Currency", "options": doc.currency}),
				frappe.format_value(limit, {"fieldtype": "Currency", "options": doc.currency})), frappe.PermissionError)
		available = compute(doc.name)["expected_cash"]
		if value > available + 0.005:
			raise SanvidhiPOSError(_("Cash out {0} is more than the cash expected in the drawer ({1}).").format(value, available))

	move = frappe.get_doc({
		"doctype": MOVEMENT,
		"counter_session": doc.name,
		"movement_type": movement_type,
		"amount": value,
		"currency": doc.currency,
		"posting_datetime": now_datetime(),
		"terminal": doc.terminal,
		"recorded_by": frappe.session.user,
		"approved_by": frappe.session.user if manager and (movement_type != "Cash In") else None,
		"after_closing": 1 if after_closing else 0,
		"reason": reason,
		"reference_no": clean_text(reference_no, 140) or None,
		"notes": clean_text(notes, 1000) or None,
	})
	move.flags.from_counter_service = True
	move.insert(ignore_permissions=True)
	move.submit()

	if after_closing:
		post = compute(doc.name)["post_close_adjustments"]
		doc.flags.from_counter_service = True
		doc.post_close_adjustments = post
		doc.adjusted_variance = flt(flt(doc.variance) - post, 2)
		doc.review_status = "Pending Review"
		doc.save(ignore_permissions=True)
	log_operation(f"Cash {movement_type}" if movement_type == "Adjustment" else movement_type, "Info", transaction=doc.name,
		message=f"{move.name} {value} {doc.currency}: {reason}")
	commit()
	return move


def close_session(session: str, denominations, closing_notes: str | None = None, counted_cash=None,
	expected_cash=None) -> "frappe.model.document.Document":
	"""Close a drawer. `denominations`: the notes and coins counted now; their total is the actual cash.
	Expected cash comes only from the session's ledger (`compute`); nothing is adjusted to hide a variance.
	`expected_cash`, if sent, is the figure the cashier saw: it is only compared, never used."""
	require_roles(SELL_ROLES)
	doc = _get_session(session, for_update=True)
	require_session_access(doc, write=True)
	if doc.status != "Open" or doc.docstatus != 0:
		raise InvalidStateError(_("Counter session {0} is already closed.").format(doc.name))
	rows, counted = cash_count.count(denominations, counted_cash)
	figures = compute(doc.name)
	if figures["blocking_transactions"]:
		raise InvalidStateError(_("Finish or cancel these checkouts before closing the counter: {0}").format(", ".join(figures["blocking_transactions"])))
	if expected_cash not in (None, "") and abs(_amount(expected_cash, allow_negative=True) - figures["expected_cash"]) >= 0.005:
		raise InvalidStateError(_("The expected cash is now {0}, not {1}: cash was recorded on this counter while it was being counted. Check the figures and close again.").format(
			figures["expected_cash"], flt(expected_cash, 2)))

	variance = flt(counted - figures["expected_cash"], 2)
	notes = clean_text(closing_notes, 2000) or None
	if variance and not notes:
		raise SanvidhiPOSError(_("The counted cash differs from the expected cash by {0}. Add a closing note explaining the difference.").format(variance))

	doc.flags.from_counter_service = True
	doc.update({k: figures[k] for k in ("cash_sales", "cash_dues", "cash_in", "cash_out", "cash_refunds", "adjustments", "expected_cash", "non_cash_total", "sale_count")})
	doc.counted_cash = counted
	doc.set("closing_denominations", rows)
	doc.variance = variance
	doc.variance_status = variance_status(variance)
	doc.adjusted_variance = variance
	doc.post_close_adjustments = 0
	doc.closing_notes = notes
	doc.closing_datetime = now_datetime()
	doc.closed_by = frappe.session.user
	doc.status = "Closed"
	doc.review_status = "Pending Review"
	doc.set("cash_by_business", [{k: b[k] for k in ("site_connection", "site_name", "cash_sales", "cash_dues", "cash_refunds", "net_cash")} for b in figures["cash_by_business"]])
	doc.save(ignore_permissions=True)
	doc.submit()
	log_operation("Counter Closed", "Info" if not variance else "Failed", transaction=doc.name,
		message=f"expected {figures['expected_cash']} counted {counted} variance {variance} {doc.currency}")
	commit()
	return doc


def review_session(session: str, review_notes: str | None = None) -> "frappe.model.document.Document":
	require_roles(MANAGE_ROLES)
	doc = _get_session(session, for_update=True)
	if doc.status != "Closed":
		raise InvalidStateError(_("Only a closed counter session can be reviewed."))
	doc.flags.from_counter_service = True
	doc.review_status = "Reviewed"
	doc.reviewed_by = frappe.session.user
	doc.reviewed_on = now_datetime()
	doc.review_notes = clean_text(review_notes, 2000) or None
	doc.save(ignore_permissions=True)
	log_operation("Counter Reviewed", "Info", transaction=doc.name, message=doc.review_notes)
	commit()
	return doc


# ------------------------------------------------------------------------------------ read models


def _count_rows(rows) -> list[dict]:
	return [{"currency_type": r.currency_type, "denomination": flt(r.denomination), "quantity": r.quantity, "amount": flt(r.amount)} for r in rows]


def session_view(name: str) -> dict:
	doc = _get_session(name)
	require_session_access(doc)
	live = doc.status == "Open"
	figures = compute(doc.name)
	summary = figures if live else {
		**{k: flt(doc.get(k)) for k in ("opening_cash", "cash_sales", "cash_dues", "cash_in", "cash_out", "cash_refunds", "adjustments", "expected_cash", "non_cash_total")},
		"sale_count": doc.sale_count,
		"cash_by_business": [r.as_dict() for r in doc.cash_by_business],
		"post_close_adjustments": flt(doc.post_close_adjustments),
		"uncounted": figures["uncounted"],
		# Cash of a checkout that failed before the closing and was completed by a retry after it.
		"late_cash": flt((figures["cash_sales"] - figures["cash_refunds"]) - (flt(doc.cash_sales) - flt(doc.cash_refunds)), 2),
		"blocking_transactions": [],
		"blocking_checkouts": [],
		"currency": doc.currency,
	}
	P = frappe.qb.DocType(PAYMENT)
	T = frappe.qb.DocType(TXN)
	payments = (
		frappe.qb.from_(P).join(T).on(P.parent == T.name)
		.select(P.mode_of_payment, P.amount, P.is_cash, P.intended_site, P.reference_no, P.recorded_by, P.recorded_on,
			T.name.as_("transaction"), T.status, T.is_return, T.customer_name)
		.where(P.counter_session == doc.name).where(P.parenttype == TXN).where(P.status.notin(NOT_RECEIVED)).orderby(P.recorded_on)
	).run(as_dict=True)
	payments += _due_payments(doc.name)
	movements = frappe.get_all(MOVEMENT, filters={"counter_session": doc.name, "docstatus": 1},
		fields=["name", "movement_type", "amount", "posting_datetime", "recorded_by", "approved_by", "reason", "reference_no", "notes", "after_closing"],
		order_by="posting_datetime asc")
	return {
		"session": {k: doc.get(k) for k in ("name", "terminal", "pos_profile", "cashier", "status", "currency", "opening_datetime",
			"opening_notes", "closing_datetime", "closed_by", "counted_cash", "variance", "variance_status", "adjusted_variance",
			"closing_notes", "review_status", "reviewed_by", "reviewed_on", "review_notes")},
		"opening_denominations": _count_rows(doc.opening_denominations),
		"closing_denominations": _count_rows(doc.closing_denominations),
		"denominations": cash_count.active() if doc.status == "Open" else [],
		"terminal_name": frappe.db.get_value(TERMINAL, doc.terminal, "terminal_name"),
		"cashier_name": frappe.utils.get_fullname(doc.cashier),
		"summary": summary,
		"payments": payments,
		"movements": movements,
		"can_act": doc.status == "Open" and (doc.cashier == frappe.session.user or has_any_role(MANAGE_ROLES)),
		"can_review": doc.status == "Closed" and has_any_role(MANAGE_ROLES),
		"can_adjust": has_any_role(MANAGE_ROLES),
		"cash_out_limit": flt(frappe.get_cached_doc("Sanvidhi POS Settings").cashier_cash_out_limit),
		"is_manager": is_manager(),
	}


def overview() -> dict:
	"""POS Counter Management page: POS counters (terminals), open sessions with live figures, latest closings."""
	require_roles(VIEW_ROLES)
	mine_only = not has_any_role(MANAGE_ROLES | {"Sanvidhi POS Auditor"})
	user = frappe.session.user
	tolerance = flt(frappe.get_cached_doc("Sanvidhi POS Settings").variance_tolerance)

	open_filters = {"status": "Open", "docstatus": 0}
	if mine_only:
		open_filters["cashier"] = user
	active = []
	for s in frappe.get_all(SESSION, filters=open_filters, fields=["name", "terminal", "cashier", "opening_datetime", "currency"], order_by="opening_datetime asc"):
		active.append({**s, "cashier_name": frappe.utils.get_fullname(s.cashier), **compute(s.name)})

	terminals = frappe.get_all(TERMINAL, filters={"enabled": 1}, fields=["name", "terminal_name", "pos_profile", "location", "require_counter_session"], order_by="terminal_name asc")
	if mine_only:
		terminals = [t for t in terminals if can_use_profile(t.pos_profile)]
	by_terminal = {}
	for s in active:
		by_terminal.setdefault(s["terminal"], []).append(s["name"])
	for t in terminals:
		t["open_sessions"] = by_terminal.get(t.name, [])

	closed = closed_sessions(start=0, page_length=CLOSED_PAGE)
	return {
		"scope": "mine" if mine_only else "all",
		"terminals": terminals,
		"active": active,
		"closed": closed["rows"],
		"closed_more": closed["has_more"],
		# counted over every closed session in scope, not only the page shown
		"pending_review": _closed_count(mine_only, user, tolerance, pending=True),
		"discrepancies": _closed_count(mine_only, user, tolerance, pending=True, beyond_tolerance=True),
		"tolerance": tolerance,
		"can_review": has_any_role(MANAGE_ROLES),
	}


CLOSED_PAGE = 30
CLOSED_FIELDS = ("name", "terminal", "cashier", "closing_datetime", "currency", "opening_cash", "cash_sales", "cash_dues", "cash_in",
	"cash_out", "cash_refunds", "expected_cash", "counted_cash", "variance", "adjusted_variance", "review_status")


def _closed_query(mine_only: bool, user: str, tolerance: float, pending: bool = False, beyond_tolerance: bool = False,
	issues: bool = False):
	"""Closed (submitted) counter sessions in the viewer's scope. pending: not yet reviewed; beyond_tolerance: the
	difference after adjustments exceeds the tolerance; issues: either of the two (the page's "discrepancies or
	pending review" filter)."""
	from frappe.query_builder.functions import Abs, Coalesce

	S = frappe.qb.DocType(SESSION)
	q = frappe.qb.from_(S).where((S.status == "Closed") & (S.docstatus == 1))
	if mine_only:
		q = q.where(S.cashier == user)
	is_pending = (S.review_status == "Pending Review") | S.review_status.isnull()
	is_beyond = Abs(Coalesce(S.adjusted_variance, 0)) > tolerance + 0.005
	if pending:
		q = q.where(is_pending)
	if beyond_tolerance:
		q = q.where(is_beyond)
	if issues:
		q = q.where(is_pending | is_beyond)
	return q, S


def _closed_count(mine_only: bool, user: str, tolerance: float, **kw) -> int:
	from frappe.query_builder.functions import Count

	q, S = _closed_query(mine_only, user, tolerance, **kw)
	return int(q.select(Count(S.name)).run()[0][0] or 0)


def closed_sessions(start=0, page_length=CLOSED_PAGE, only_issues=0) -> dict:
	"""Closed counter sessions, newest closing first, a page at a time: {rows, has_more}. Filtering for
	discrepancies / pending review happens here, over every session, not in the browser over one page."""
	require_roles(VIEW_ROLES)
	mine_only = not has_any_role(MANAGE_ROLES | {"Sanvidhi POS Auditor"})
	tolerance = flt(frappe.get_cached_doc("Sanvidhi POS Settings").variance_tolerance)
	start, page_length = page_args(start, page_length, default=CLOSED_PAGE, maximum=100)
	q, S = _closed_query(mine_only, frappe.session.user, tolerance, issues=str(only_issues or "0").strip().lower() in ("1", "true"))
	rows = (q.select(*[S[f] for f in CLOSED_FIELDS])
		.orderby(S.closing_datetime, order=frappe.qb.desc).orderby(S.name, order=frappe.qb.desc)
		.limit(page_length + 1).offset(start)).run(as_dict=True)
	for c in rows:
		c["cashier_name"] = frappe.utils.get_fullname(c.cashier)
		c["discrepancy"] = abs(flt(c.adjusted_variance)) > tolerance + 0.005
	return paged(rows, page_length)
