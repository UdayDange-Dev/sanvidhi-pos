# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Audit trail (`Sanvidhi Operation Log`). Messages are sanitised; payloads are never stored."""

import re

import frappe
from frappe.utils import strip_html

_REDACTIONS = [
	# Authorization header values: token key:secret, Bearer xyz, Basic xyz
	(re.compile(r"(?i)\b(token|bearer|basic)\s+[^\s,;\"']+"), r"\1 [redacted]"),
	# key=value or "key": "value" for secret-looking keys
	(
		re.compile(r"(?i)([\"']?(?:api[_-]?key|api[_-]?secret|password|passwd|pwd|secret|authorization|sid)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&}]+"),
		r"\1[redacted]",
	),
]


def sanitize_message(text, limit: int = 500) -> str:
	if text is None:
		return ""
	clean = strip_html(str(text))
	for pattern, repl in _REDACTIONS:
		clean = pattern.sub(repl, clean)
	clean = re.sub(r"\s+", " ", clean).strip()
	return clean[:limit]


def log_operation(
	operation: str,
	status: str,
	*,
	site: str | None = None,
	transaction: str | None = None,
	batch: str | None = None,
	http_method: str | None = None,
	endpoint: str | None = None,
	http_status: int | None = None,
	duration_ms: int | None = None,
	message=None,
) -> None:
	"""Write one audit row. Never raises: auditing must not break a checkout."""
	try:
		frappe.get_doc(
			{
				"doctype": "Sanvidhi Operation Log",
				"operation": operation,
				"status": status,
				"site_connection": site,
				"transaction_ref": transaction,
				"invoice_batch": batch,
				"user": frappe.session.user if frappe.session else None,
				"http_method": http_method,
				"endpoint": (endpoint or "")[:140] or None,
				"http_status": http_status,
				"duration_ms": duration_ms,
				"message": sanitize_message(message),
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Sanvidhi POS: could not write operation log")
