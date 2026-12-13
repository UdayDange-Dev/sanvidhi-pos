# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Returns: routed to the original business site and original invoice. Managers only."""

import frappe

from sanvidhi_pos.api import parse_list
from sanvidhi_pos.services import return_service
from sanvidhi_pos.utils.permissions import MANAGE_ROLES, require_roles
from sanvidhi_pos.utils.validators import clean_text

TXN = "Sanvidhi POS Transaction"


@frappe.whitelist(methods=["GET"])
def find_sales(query: str | None = None) -> list[dict]:
	require_roles(MANAGE_ROLES)
	q = clean_text(query, 100)
	or_filters = [["name", "like", f"%{q}%"], ["customer_name", "like", f"%{q}%"], ["invoice_references", "like", f"%{q}%"]] if q else None
	return frappe.get_all(TXN, filters={"is_return": 0, "status": ["in", ["Completed", "Partially Completed"]]}, or_filters=or_filters,
		fields=["name", "customer_name", "posting_datetime", "invoice_total", "currency", "invoice_references", "return_status"],
		order_by="creation desc", limit=30)


@frappe.whitelist(methods=["GET"])
def get_returnable(transaction: str) -> list[dict]:
	require_roles(MANAGE_ROLES)
	return return_service.returnable_lines(transaction)


@frappe.whitelist(methods=["POST"])
def create_return(transaction: str, lines=None) -> dict:
	"""Create the return transaction. Then use checkout.prepare_checkout / confirm_checkout on it."""
	require_roles(MANAGE_ROLES)
	ret = return_service.create_return(transaction, parse_list(lines))
	return {"name": ret.name, "status": ret.status}
