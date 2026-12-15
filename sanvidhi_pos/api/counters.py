# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Cash counter sessions and drawer movements. Physical cash tracking only, no settlement."""

import frappe
from frappe import _

from sanvidhi_pos.services import counter_service
from sanvidhi_pos.utils import denominations as cash_count
from sanvidhi_pos.utils.permissions import SELL_ROLES, can_use_profile, require_roles


@frappe.whitelist(methods=["GET"])
def get_terminal_session(terminal: str) -> dict:
	"""The terminal's counter state for the current user."""
	require_roles(SELL_ROLES)
	term = frappe.db.get_value("Sanvidhi POS Terminal", terminal, ["name", "terminal_name", "pos_profile", "enabled",
		"require_counter_session", "allow_multiple_sessions"], as_dict=True)
	if not term or not term.enabled or not can_use_profile(term.pos_profile):
		frappe.throw(_("POS Counter {0} is not available to you.").format(terminal or ""), frappe.PermissionError)
	session = counter_service.active_session(terminal)
	others = [s for s in counter_service.open_sessions(terminal) if s != session]
	return {
		"terminal": term,
		"requires_session": counter_service.terminal_requires_session(terminal, term.pos_profile),
		"session": counter_service.session_view(session) if session else None,
		"other_open_sessions": [{"name": s, "cashier": frappe.utils.get_fullname(frappe.db.get_value(counter_service.SESSION, s, "cashier"))} for s in others],
		"currency": frappe.defaults.get_global_default("currency"),
		"cash_modes": counter_service.cash_modes(),
		"denominations": cash_count.active(),
	}


@frappe.whitelist(methods=["GET"])
def payment_modes() -> list[dict]:
	"""Enabled modes of payment and whether each is drawer cash (ERPNext Mode of Payment type)."""
	require_roles(SELL_ROLES)
	return [{"name": m.name, "type": m.type, "is_cash": m.type == "Cash"}
		for m in frappe.get_all("Mode of Payment", filters={"enabled": 1}, fields=["name", "type"], order_by="name asc")]


@frappe.whitelist(methods=["GET"])
def cash_denominations() -> list[dict]:
	"""The notes and coins to count, notes first, highest first."""
	require_roles(SELL_ROLES)
	return cash_count.active()


@frappe.whitelist(methods=["POST"])
def open_counter(terminal: str, denominations=None, opening_notes: str | None = None, opening_cash=None) -> dict:
	"""`denominations`: [{currency_type, denomination, quantity}]. The server calculates the opening cash;
	`opening_cash`, if sent, must equal it."""
	doc = counter_service.open_session(terminal, denominations, opening_notes, opening_cash)
	return counter_service.session_view(doc.name)


@frappe.whitelist(methods=["POST"])
def record_cash_movement(counter_session: str, movement_type: str, amount, reason: str, reference_no: str | None = None,
	notes: str | None = None) -> dict:
	move = counter_service.record_movement(counter_session, movement_type, amount, reason, reference_no, notes)
	return {"movement": move.name, **counter_service.session_view(counter_session)}


@frappe.whitelist(methods=["POST"])
def close_counter(counter_session: str, denominations=None, closing_notes: str | None = None, counted_cash=None,
	expected_cash=None) -> dict:
	"""`denominations`: the closing count. The server calculates the counted cash and the variance.
	`expected_cash`, if sent, is what the cashier was shown; closing is refused if it has changed since."""
	counter_service.close_session(counter_session, denominations, closing_notes, counted_cash, expected_cash)
	return counter_service.session_view(counter_session)


@frappe.whitelist(methods=["GET"])
def get_session(counter_session: str) -> dict:
	return counter_service.session_view(counter_session)


@frappe.whitelist(methods=["GET"])
def counter_overview() -> dict:
	return counter_service.overview()


@frappe.whitelist(methods=["GET"])
def closed_sessions(start=0, page_length=30, only_issues=0) -> dict:
	"""Further pages of closed counter sessions (POS Counter Management), optionally only discrepancies or pending review."""
	return counter_service.closed_sessions(start=start, page_length=page_length, only_issues=only_issues)


@frappe.whitelist(methods=["POST"])
def review_session(counter_session: str, review_notes: str | None = None) -> dict:
	counter_service.review_session(counter_session, review_notes)
	return counter_service.session_view(counter_session)
