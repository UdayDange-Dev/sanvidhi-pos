# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Errors raised by Sanvidhi POS.

`RemoteSiteError` and its subclasses describe a failed call to a business site. Their message is
always safe to show to a user and to store: it never contains credentials, request bodies or raw
HTML. The API layer turns them into `frappe.throw` calls.
"""

import frappe


class SanvidhiPOSError(frappe.ValidationError):
	"""A rule of Sanvidhi POS was broken (bad cart, wrong state, missing configuration)."""


class UnsafeDestinationError(SanvidhiPOSError):
	"""A site URL is not allowed (scheme, private address, credentials in URL, ...)."""


class SiteUnavailableError(SanvidhiPOSError):
	"""A site connection exists but may not be used for the requested operation."""


class CustomerMappingRequired(SanvidhiPOSError):
	"""The selected customer has no identity on one of the business sites in the cart."""

	error_type = "Customer"


class MappingExistsError(frappe.DuplicateEntryError):
	"""Another request already holds the customer's mapping for this business."""


class InvalidStateError(SanvidhiPOSError):
	"""A transaction or batch is not in a state that allows the requested operation."""


class RemoteSiteError(Exception):
	"""A call to a business site failed."""

	error_type = "Remote Error"
	#: True when trying again later may succeed (network, timeouts, 5xx)
	retryable = True
	#: True when the remote side may have completed the operation even though we saw an error
	outcome_unknown = False

	def __init__(self, message: str, *, http_status: int | None = None, site: str | None = None):
		super().__init__(message)
		self.message = message
		self.http_status = http_status
		self.site = site

	def __str__(self) -> str:
		prefix = f"[{self.site}] " if self.site else ""
		return f"{prefix}{self.error_type}: {self.message}"


class RemoteConnectionError(RemoteSiteError):
	error_type = "Connection Error"


class RemoteTimeoutError(RemoteSiteError):
	error_type = "Timeout"
	outcome_unknown = True


class RemoteAuthError(RemoteSiteError):
	error_type = "Authentication Failed"
	retryable = False


class RemotePermissionError(RemoteSiteError):
	error_type = "Permission Denied"
	retryable = False


class RemoteNotFoundError(RemoteSiteError):
	error_type = "Not Found"
	retryable = False


class RemoteValidationError(RemoteSiteError):
	"""The business site rejected the request (ERPNext validation, mandatory field, stock, ...)."""

	error_type = "Rejected by Business Site"
	retryable = False


class RemoteServerError(RemoteSiteError):
	error_type = "Server Error"
	outcome_unknown = True
