# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Cart and checkout. Prices, taxes and totals are never accepted from the client."""

import frappe

from sanvidhi_pos.api import parse_list, remote_errors
from sanvidhi_pos.services import cart_service, checkout_service, payment_service
from sanvidhi_pos.utils.permissions import SELL_ROLES, require_roles, require_transaction_access

TXN = "Sanvidhi POS Transaction"


def _txn(name: str, write: bool):
	txn = frappe.get_doc(TXN, name)
	require_transaction_access(txn, write=write)
	return txn


@frappe.whitelist(methods=["POST"])
def save_cart(pos_profile: str, items=None, customer: str | None = None, terminal: str | None = None,
	transaction: str | None = None) -> dict:
	require_roles(SELL_ROLES)
	txn = cart_service.save_cart(pos_profile, parse_list(items), customer=customer, terminal=terminal, transaction=transaction)
	return cart_service.cart_payload(txn)


@frappe.whitelist(methods=["GET"])
def get_cart(transaction: str) -> dict:
	require_roles(SELL_ROLES)
	return cart_service.cart_payload(_txn(transaction, write=False))


@frappe.whitelist(methods=["GET"])
def held_carts(pos_profile: str) -> list[dict]:
	require_roles(SELL_ROLES)
	return cart_service.held_carts(pos_profile)


@frappe.whitelist(methods=["POST"])
def discard_cart(transaction: str) -> dict:
	require_roles(SELL_ROLES)
	cart_service.discard_cart(transaction)
	return {"discarded": transaction}


@frappe.whitelist(methods=["POST"])
def prepare_checkout(transaction: str) -> dict:
	"""Create a draft invoice on each site and return the sites' own figures for review."""
	require_roles(SELL_ROLES)
	with remote_errors():
		return checkout_service.prepare(transaction)


@frappe.whitelist(methods=["GET"])
def get_preview(transaction: str) -> dict:
	require_roles(SELL_ROLES)
	return checkout_service.build_preview(_txn(transaction, write=False))


@frappe.whitelist(methods=["POST"])
def confirm_checkout(transaction: str, preview_hash: str, request_id: str | None = None, payments=None) -> dict:
	"""`payments` (sales): what was received, per business; each business must be paid exactly. Left out, the
	payments saved during the review are used."""
	require_roles(SELL_ROLES)
	with remote_errors():
		return checkout_service.confirm(transaction, preview_hash, request_id, None if payments is None else parse_list(payments))


@frappe.whitelist(methods=["POST"])
def back_to_cart(transaction: str) -> dict:
	require_roles(SELL_ROLES)
	with remote_errors():
		return checkout_service.back_to_cart(transaction)


@frappe.whitelist(methods=["POST"])
def cancel_transaction(transaction: str) -> dict:
	require_roles(SELL_ROLES)
	with remote_errors():
		return checkout_service.cancel(transaction)


@frappe.whitelist(methods=["GET"])
def get_status(transaction: str) -> dict:
	require_roles(SELL_ROLES | {"Sanvidhi POS Auditor"})
	return checkout_service.status_payload(_txn(transaction, write=False))


@frappe.whitelist(methods=["POST"])
def record_payments(transaction: str, payments=None) -> dict:
	"""Save or correct payments, or (on a return) refunds. Nothing is settled or sent to any site."""
	require_roles(SELL_ROLES)
	txn = _txn(transaction, write=True)
	rows = payment_service.record_payments(txn, parse_list(payments))
	return {"payment_status": txn.payment_status, "payments": rows}


@frappe.whitelist(methods=["GET"])
def duplicate_references(transaction: str, payments=None) -> list[dict]:
	"""Transaction IDs already recorded for the same payment method. The cashier is warned, not stopped."""
	require_roles(SELL_ROLES)
	_txn(transaction, write=True)
	return payment_service.duplicate_references(transaction, parse_list(payments))
