# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Payment Entry operations on a business site, through its standard API.

ERPNext fills in the account currencies, exchange rates, base amounts and ledger entries itself.
"""

from sanvidhi_pos.integrations.erpnext_site_client import SiteClient
from sanvidhi_pos.utils.idempotency import marker, remarks_for

DOCTYPE = "Payment Entry"


def build_payload(conn, invoice: dict, *, amount: float, refund: bool, account: str, mode: str, date: str, reference: str,
	key: str, source: str) -> dict:
	"""A receipt against a Sales Invoice, or (refund) money paid back against a credit note."""
	receivable = invoice.get("debit_to")
	return {
		"doctype": DOCTYPE,
		"payment_type": "Pay" if refund else "Receive",
		"company": conn.company,
		"posting_date": date,
		"mode_of_payment": mode,
		"party_type": "Customer",
		"party": invoice.get("customer"),
		"paid_from": account if refund else receivable,
		"paid_to": receivable if refund else account,
		"paid_amount": amount,
		"received_amount": amount,
		"reference_no": reference,
		"reference_date": date,
		"custom_remarks": 1,
		"remarks": remarks_for(key, source),
		# ERPNext expects a credit note's allocation as a negative amount.
		"references": [{"reference_doctype": "Sales Invoice", "reference_name": invoice["name"], "allocated_amount": -amount if refund else amount}],
	}


def find_by_key(client: SiteClient, conn, key: str) -> list[dict]:
	return client.get_list(DOCTYPE, fields=["name", "docstatus"], filters=[["company", "=", conn.company], ["remarks", "like", f"%{marker(key)}%"]],
		order_by="creation asc", limit=20, operation="Payment Reconcile")


def fetch(client: SiteClient, name: str) -> dict | None:
	from sanvidhi_pos.utils.exceptions import RemoteNotFoundError

	try:
		return client.get_doc(DOCTYPE, name, operation="Payment Reconcile")
	except RemoteNotFoundError:
		return None


def create(client: SiteClient, payload: dict) -> dict:
	return client.insert(payload, operation="Payment Entry Draft")


def submit(client: SiteClient, doc: dict) -> dict:
	return client.submit(doc, operation="Payment Entry Submit")
