# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Whitelisted endpoints. Each one checks roles / profile / ownership first, then calls a service."""

from contextlib import contextmanager

import frappe
from frappe import _

from sanvidhi_pos.utils.exceptions import RemoteSiteError
from sanvidhi_pos.utils.paging import page_args, paged  # noqa: F401  (re-exported for the API modules)


@contextmanager
def remote_errors():
	"""Turn a business-site failure into a safe user-facing error."""
	try:
		yield
	except RemoteSiteError as e:
		frappe.throw(str(e), title=_("Business site error"))


def parse_list(value) -> list:
	if value is None or value == "":
		return []
	if isinstance(value, str):
		value = frappe.parse_json(value)
	if not isinstance(value, list):
		frappe.throw(_("Expected a list."))
	return value


def as_int(value, default: int = 0) -> int:
	try:
		return int(value)
	except (TypeError, ValueError):
		return default
