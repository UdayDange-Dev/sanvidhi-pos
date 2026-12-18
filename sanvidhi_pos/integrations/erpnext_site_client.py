# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""HTTPS client for one business ERPNext site.

This module is the only place that reads a site's API credentials and the only place that sends
requests to business sites. Rules it enforces on every request:

- the destination is re-validated (scheme, trusted hosts, public addresses only) before sending;
- TLS certificates are verified, redirects are never followed;
- a connect and a read timeout are always set;
- credentials go only into the Authorization header and are never logged or returned;
- errors become `RemoteSiteError` subclasses with a sanitised message.
"""

import json
import time
from contextlib import contextmanager
from urllib.parse import quote

import frappe
import requests

from sanvidhi_pos.utils.audit import log_operation, sanitize_message
from sanvidhi_pos.utils.exceptions import (
	RemoteAuthError,
	RemoteConnectionError,
	RemoteNotFoundError,
	RemotePermissionError,
	RemoteServerError,
	RemoteSiteError,
	RemoteTimeoutError,
	RemoteValidationError,
	UnsafeDestinationError,
)
from sanvidhi_pos.utils.locks import heartbeat
from sanvidhi_pos.utils.validators import check_destination

USER_AGENT = "SanvidhiPOS/0.1 (+frappe)"
CONNECT_TIMEOUT = 5

# Tests replace this with a factory that returns a fake session (see sanvidhi_pos/tests/fake_site.py).
_session_factory = requests.Session


def set_session_factory(factory) -> None:
	global _session_factory
	_session_factory = factory or requests.Session


@contextmanager
def session_factory(factory):
	previous = _session_factory
	set_session_factory(factory)
	try:
		yield
	finally:
		set_session_factory(previous)


class SiteClient:
	"""Authenticated client for one `Sanvidhi Site Connection`."""

	def __init__(self, connection, *, transaction: str | None = None, batch: str | None = None):
		if isinstance(connection, str):
			connection = frappe.get_doc("Sanvidhi Site Connection", connection)
		self.conn = connection
		self.site = connection.name
		self.timeout = max(int(connection.request_timeout or 0) or 20, 1)
		self.transaction = transaction
		self.batch = batch
		self._session = None

	# ------------------------------------------------------------------ transport

	def _auth_header(self) -> str:
		key = self.conn.get_password("api_key", raise_exception=False)
		secret = self.conn.get_password("api_secret", raise_exception=False)
		if not key or not secret:
			raise RemoteAuthError("API key or secret is not configured.", site=self.site)
		return f"token {key}:{secret}"

	def _get_session(self):
		if self._session is None:
			self._session = _session_factory()
		return self._session

	def request(
		self,
		method: str,
		path: str,
		*,
		params: dict | None = None,
		payload: dict | None = None,
		operation: str | None = None,
		log_success: bool = False,
	):
		"""Send one request and return the decoded `message` / `data` value."""
		try:
			base_url = check_destination(self.conn.base_url)
		except UnsafeDestinationError as e:
			log_operation(operation or "Remote Request", "Failed", site=self.site, transaction=self.transaction,
				batch=self.batch, http_method=method, endpoint=path, message=str(e))
			raise RemoteConnectionError(str(e), site=self.site)

		url = base_url + path
		headers = {
			"Authorization": self._auth_header(),
			"Accept": "application/json",
			"User-Agent": USER_AGENT,
		}
		if payload is not None:
			headers["Content-Type"] = "application/json"

		# Last step before the request leaves: inside a guarded checkout action, confirm that this
		# worker still owns the transaction (atomic compare-token-and-renew). A worker that lost it
		# raises TransactionLockLost here and never sends this or any later request.
		heartbeat()
		started = time.monotonic()
		status_code = None
		try:
			response = self._get_session().request(
				method,
				url,
				params=params,
				data=json.dumps(payload, default=str) if payload is not None else None,
				headers=headers,
				timeout=(min(CONNECT_TIMEOUT, self.timeout), self.timeout),
				allow_redirects=False,
				verify=True,
			)
			status_code = response.status_code
			result = self._handle_response(response)
		except requests.exceptions.SSLError:
			error = RemoteConnectionError("TLS certificate verification failed.", site=self.site)
			self._log(operation, method, path, started, None, error)
			raise error
		except requests.exceptions.Timeout:
			error = RemoteTimeoutError(f"No response within {self.timeout} seconds.", site=self.site)
			self._log(operation, method, path, started, None, error)
			raise error
		except requests.exceptions.RequestException as e:
			error = RemoteConnectionError(f"Could not connect: {type(e).__name__}.", site=self.site)
			self._log(operation, method, path, started, None, error)
			raise error
		except RemoteSiteError as error:
			self._log(operation, method, path, started, status_code, error)
			raise

		if log_success:
			self._log(operation, method, path, started, status_code, None)
		return result

	def _log(self, operation, method, path, started, status_code, error):
		log_operation(
			operation or "Remote Request",
			"Failed" if error else "Success",
			site=self.site,
			transaction=self.transaction,
			batch=self.batch,
			http_method=method,
			endpoint=path,
			http_status=status_code,
			duration_ms=int((time.monotonic() - started) * 1000),
			message=str(error) if error else None,
		)

	def _handle_response(self, response):
		status = response.status_code
		if 300 <= status < 400:
			raise RemoteServerError("The site answered with a redirect, which is not followed.", http_status=status, site=self.site)

		body = None
		try:
			body = response.json()
		except ValueError:
			body = None

		if status < 300:
			if not isinstance(body, dict):
				raise RemoteServerError("The site did not return JSON.", http_status=status, site=self.site)
			if "message" in body:
				return body["message"]
			if "data" in body:
				return body["data"]
			return body

		message = extract_error_message(body) or response.reason or "Request failed"
		if status == 401:
			raise RemoteAuthError("The API key or secret was rejected.", http_status=status, site=self.site)
		if status == 403:
			raise RemotePermissionError(message, http_status=status, site=self.site)
		if status == 404:
			raise RemoteNotFoundError(message, http_status=status, site=self.site)
		if status == 429 or status >= 500:
			# 5xx can still mean the write happened: the caller reconciles before retrying.
			raise RemoteServerError(message, http_status=status, site=self.site)
		raise RemoteValidationError(message, http_status=status, site=self.site)

	# ------------------------------------------------------------------ helpers

	def call(self, method: str, operation: str | None = None, log_success: bool = False, **kwargs):
		return self.request("POST", f"/api/method/{method}", payload=kwargs, operation=operation, log_success=log_success)

	def get_list(
		self,
		doctype: str,
		*,
		fields: list[str],
		filters=None,
		or_filters=None,
		order_by: str | None = None,
		limit_start: int = 0,
		limit: int = 20,
		parent: str | None = None,
		operation: str | None = None,
	) -> list[dict]:
		kwargs = {
			"doctype": doctype,
			"fields": fields,
			"limit_start": limit_start,
			"limit_page_length": limit,
		}
		if filters:
			kwargs["filters"] = filters
		if or_filters:
			kwargs["or_filters"] = or_filters
		if order_by:
			kwargs["order_by"] = order_by
		if parent:
			kwargs["parent"] = parent
		return self.call("frappe.client.get_list", operation=operation, **kwargs) or []

	def get_all_pages(self, doctype: str, *, fields: list[str], page_size: int = 200, max_rows: int = 50_000, **kwargs) -> list[dict]:
		rows: list[dict] = []
		start = 0
		while True:
			page = self.get_list(doctype, fields=fields, limit_start=start, limit=page_size, **kwargs)
			rows.extend(page)
			if len(page) < page_size or len(rows) >= max_rows:
				return rows
			start += page_size

	def get_doc(self, doctype: str, name: str, operation: str | None = None) -> dict:
		path = f"/api/resource/{quote(doctype, safe='')}/{quote(str(name), safe='')}"
		return self.request("GET", path, operation=operation)

	def insert(self, doc: dict, operation: str | None = None) -> dict:
		return self.call("frappe.client.insert", operation=operation, log_success=True, doc=doc)

	def set_value(self, doctype: str, name: str, values: dict, operation: str | None = None) -> dict:
		"""Change named fields of one document. Callers pass only fields they are allowed to change there."""
		return self.call("frappe.client.set_value", operation=operation, log_success=True, doctype=doctype, name=name, fieldname=values)

	def submit(self, doc: dict, operation: str | None = None) -> dict:
		return self.call("frappe.client.submit", operation=operation, log_success=True, doc=doc)

	def delete(self, doctype: str, name: str, operation: str | None = None) -> None:
		self.call("frappe.client.delete", operation=operation, log_success=True, doctype=doctype, name=name)


def extract_error_message(body) -> str:
	"""Pull a human message out of a Frappe error response, without tracebacks or HTML."""
	if not isinstance(body, dict):
		return ""
	messages = []
	raw = body.get("_server_messages")
	if raw:
		try:
			for item in json.loads(raw):
				try:
					item = json.loads(item)
				except (TypeError, ValueError):
					pass
				text = item.get("message") if isinstance(item, dict) else item
				if text:
					messages.append(str(text))
		except (TypeError, ValueError):
			pass
	if not messages and body.get("exception"):
		exc = str(body["exception"])
		messages.append(exc.split(": ", 1)[1] if ": " in exc else exc)
	if not messages and body.get("message") and isinstance(body["message"], str):
		messages.append(body["message"])
	return sanitize_message(" ".join(messages), limit=400)
