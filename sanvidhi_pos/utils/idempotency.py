# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Stable identifiers that make remote invoice creation safe to retry.

Every remote invoice carries `[SPOS:<key>]` in its standard `remarks` field. The key is derived
from the transaction's UUID, the site and the batch type, so it is the same on every attempt, and
looking it up on the business site tells us whether an earlier attempt already created the invoice.
"""

import hashlib
import json
import uuid

# Fixed namespace for Sanvidhi POS keys. Never change it: existing invoices are found by it.
NAMESPACE = uuid.UUID("6f1c2a52-5b6e-4c1f-9d3e-2a7b8c9d0e1f")
MARKER_PREFIX = "[SPOS:"


def new_transaction_uuid() -> str:
	return str(uuid.uuid4())


def batch_key(transaction_uuid: str, site_code: str, batch_type: str) -> str:
	if not transaction_uuid or not site_code or not batch_type:
		raise ValueError("transaction_uuid, site_code and batch_type are required")
	return str(uuid.uuid5(NAMESPACE, f"{transaction_uuid}|{site_code.upper()}|{batch_type}"))


def marker(key: str) -> str:
	return f"{MARKER_PREFIX}{key}]"


def remarks_for(key: str, transaction_name: str) -> str:
	return f"Sanvidhi POS {transaction_name} {marker(key)}"


def preview_hash(batches: list[dict]) -> str:
	"""Fingerprint of what the cashier was shown: every site's draft invoice and totals."""
	payload = sorted(
		(
			str(b.get("site_connection")),
			str(b.get("remote_invoice")),
			f"{float(b.get('grand_total') or 0):.4f}",
			str(b.get("currency") or ""),
		)
		for b in batches
	)
	return hashlib.sha256(json.dumps(payload).encode()).hexdigest()
