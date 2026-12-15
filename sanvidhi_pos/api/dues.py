# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Collecting unpaid balances, and the Payment Entries of recorded payments."""

import frappe
from frappe import _

from sanvidhi_pos.api import page_args, paged, parse_list
from sanvidhi_pos.services import due_service, payment_service, posting_service
from sanvidhi_pos.utils.permissions import AUDITOR, MANAGE_ROLES, SELL_ROLES, VIEW_ROLES, has_any_role, require_roles
from sanvidhi_pos.utils.validators import clean_text

DUE = "Sanvidhi Due Collection"


@frappe.whitelist(methods=["GET"])
def get_balances(customer: str, pos_profile: str | None = None, exclude=None) -> dict:
	"""Unpaid invoices of a customer, read live from every business site of the profile."""
	require_roles(SELL_ROLES)
	return due_service.read_for_screen(customer, pos_profile, parse_list(exclude))


@frappe.whitelist(methods=["POST"])
def preview(balance_hash: str, payments=None) -> dict:
	"""How these payments would be shared. Saves nothing, contacts no site."""
	require_roles(SELL_ROLES)
	return due_service.preview(balance_hash, parse_list(payments))


@frappe.whitelist(methods=["POST"])
def collect(customer: str, balance_hash: str, request_id: str, payments=None, pos_profile: str | None = None, terminal: str | None = None,
	exclude=None) -> dict:
	"""Record money received for unpaid invoices. Refused if a balance changed since it was shown."""
	require_roles(SELL_ROLES)
	doc = due_service.collect(customer, parse_list(payments), balance_hash, request_id, pos_profile, terminal, parse_list(exclude))
	return due_service.view(frappe.get_doc(DUE, doc.name))


@frappe.whitelist(methods=["GET"])
def list_collections(query: str | None = None, start=0, page_length=30) -> dict:
	"""Due collections, newest first: {rows, has_more}. Cashiers see their own."""
	require_roles(VIEW_ROLES)
	start, page_length = page_args(start, page_length, default=30, maximum=100)
	filters = {} if has_any_role(MANAGE_ROLES | {AUDITOR}) else {"cashier": frappe.session.user}
	q = clean_text(query, 100)
	rows = frappe.get_all(DUE, filters=filters, or_filters=[["name", "like", f"%{q}%"], ["customer_name", "like", f"%{q}%"]] if q else None,
		fields=["name", "status", "customer_name", "posting_datetime", "cashier", "amount", "remaining_due", "currency"],
		order_by="creation desc, name desc", limit_start=start, limit_page_length=page_length + 1)
	return paged(rows, page_length)


@frappe.whitelist(methods=["GET"])
def get_collection(name: str) -> dict:
	require_roles(VIEW_ROLES)
	doc = frappe.get_doc(DUE, name)
	due_service.require_access(doc)
	return due_service.view(doc)


@frappe.whitelist(methods=["POST"])
def reverse_collection(name: str, reason: str) -> dict:
	"""Take back a collection recorded by mistake. The record stays, marked Reversed."""
	require_roles(MANAGE_ROLES)
	return due_service.view(due_service.reverse(name, reason))


@frappe.whitelist(methods=["POST"])
def settle_payment(name: str, payment: str, reference: str | None = None, settled_on: str | None = None) -> dict:
	require_roles(MANAGE_ROLES)
	return due_service.view(payment_service.settle(name, payment, reference, settled_on, parenttype=DUE))


@frappe.whitelist(methods=["POST"])
def retry_posting(parenttype: str, parent: str, payment: str) -> dict:
	"""Post a payment whose Payment Entry failed. The business site is asked first whether it already exists."""
	require_roles(MANAGE_ROLES)
	return {"posting_status": posting_service.retry(parenttype, parent, payment)}


@frappe.whitelist(methods=["POST"])
def link_payment_entry(parenttype: str, parent: str, payment: str, payment_entry: str) -> dict:
	"""Link a payment to a Payment Entry that was made by hand in ERPNext. Checked on the business site."""
	from sanvidhi_pos.api import remote_errors

	require_roles(MANAGE_ROLES)
	with remote_errors():
		posting_service.link_entry(parenttype, parent, payment, payment_entry)
	return {"linked": payment_entry}


@frappe.whitelist(methods=["GET"])
def duplicate_references(payments=None) -> list[dict]:
	require_roles(SELL_ROLES)
	return payment_service.duplicate_references(None, parse_list(payments))
