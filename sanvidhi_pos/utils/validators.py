# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Input validation, including the SSRF guard for business-site URLs."""

import ipaddress
import re
import socket
from urllib.parse import urlsplit

import frappe
from frappe import _

from sanvidhi_pos.utils.exceptions import SanvidhiPOSError, UnsafeDestinationError

SITE_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,29}$")
HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")

MAX_QTY = 1_000_000
MAX_CART_LINES = 200

# Replaced in tests so that example hostnames resolve without network access.
_resolver = socket.getaddrinfo


def validate_site_code(code: str | None) -> str:
	code = (code or "").strip().upper()
	if not SITE_CODE_RE.match(code):
		raise SanvidhiPOSError(
			_("Site Code must be 2-30 characters: letters, digits, hyphen or underscore, starting with a letter or digit.")
		)
	return code


def parse_base_url(url: str | None) -> tuple[str, str, str, int | None]:
	"""Return (normalised url, scheme, host, port) for a bare `scheme://host[:port]` URL.

	Anything else is refused: credentials, paths, queries and fragments have no place in a base URL
	and are a common way to smuggle a different destination past a naive check.
	"""
	raw = (url or "").strip()
	if not raw:
		raise UnsafeDestinationError(_("Base URL is required."))
	if any(ch.isspace() for ch in raw) or "\\" in raw:
		raise UnsafeDestinationError(_("Base URL must not contain spaces or backslashes."))

	parts = urlsplit(raw)
	scheme = (parts.scheme or "").lower()
	if scheme not in ("https", "http"):
		raise UnsafeDestinationError(_("Base URL must start with https://"))
	if parts.username is not None or parts.password is not None or "@" in parts.netloc:
		raise UnsafeDestinationError(_("Base URL must not contain a username or password."))
	if parts.path not in ("", "/") or parts.query or parts.fragment:
		raise UnsafeDestinationError(_("Base URL must be only the scheme and host, e.g. https://erp.example.com"))

	try:
		host = (parts.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
	except UnicodeError:
		raise UnsafeDestinationError(_("Base URL host is not a valid hostname."))
	try:
		port = parts.port
	except ValueError:
		raise UnsafeDestinationError(_("Base URL port is not valid."))

	if not host:
		raise UnsafeDestinationError(_("Base URL has no host."))
	if not _is_ip_literal(host) and not HOST_RE.match(host):
		raise UnsafeDestinationError(_("Base URL host is not a valid hostname."))

	netloc = host if not _is_ipv6(host) else f"[{host}]"
	if port and not ((scheme == "https" and port == 443) or (scheme == "http" and port == 80)):
		netloc = f"{netloc}:{port}"
	return f"{scheme}://{netloc}", scheme, host, port


def _is_ip_literal(host: str) -> bool:
	try:
		ipaddress.ip_address(host)
		return True
	except ValueError:
		return False


def _is_ipv6(host: str) -> bool:
	try:
		return ipaddress.ip_address(host).version == 6
	except ValueError:
		return False


def get_trusted_hosts() -> set[str]:
	settings = frappe.get_cached_doc("Sanvidhi POS Settings")
	return {(row.host or "").strip().lower().rstrip(".") for row in settings.trusted_hosts if row.host}


def insecure_http_allowed(host: str) -> bool:
	"""Plain HTTP is allowed only for a trusted host, only when enabled, only in developer mode."""
	settings = frappe.get_cached_doc("Sanvidhi POS Settings")
	return bool(
		frappe.conf.developer_mode
		and settings.allow_insecure_http_for_trusted_hosts
		and host in get_trusted_hosts()
	)


def is_public_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
	if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
		ip = ip.ipv4_mapped
	return bool(
		ip.is_global
		and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified)
	)


def resolve_host(host: str, port: int | None) -> list[str]:
	try:
		infos = _resolver(host, port or 443, proto=socket.IPPROTO_TCP)
	except (socket.gaierror, UnicodeError, OSError):
		raise UnsafeDestinationError(_("The host {0} could not be resolved.").format(host))
	return sorted({info[4][0] for info in infos})


def check_destination(url: str) -> str:
	"""Validate a base URL as a destination for server-side requests and return it normalised.

	Called when a site connection is saved and again before every request, so a DNS record that
	changes after configuration (DNS rebinding) is caught at request time.
	"""
	normalised, scheme, host, port = parse_base_url(url)
	trusted = host in get_trusted_hosts()

	if scheme != "https" and not insecure_http_allowed(host):
		raise UnsafeDestinationError(
			_("Only https:// URLs are allowed. Plain HTTP is accepted only for trusted hosts in developer mode.")
		)

	if trusted:
		return normalised

	addresses = resolve_host(host, port)
	for addr in addresses:
		ip = ipaddress.ip_address(addr.split("%", 1)[0])
		if not is_public_address(ip):
			raise UnsafeDestinationError(
				_("The host {0} resolves to a private or reserved address. Add it to Trusted Hosts in Sanvidhi POS Settings only if it is a business site you control.").format(host)
			)
	return normalised


def validate_qty(qty) -> float:
	try:
		value = float(qty)
	except (TypeError, ValueError):
		raise SanvidhiPOSError(_("Quantity must be a number."))
	if not (0 < value <= MAX_QTY) or value != value:  # NaN check
		raise SanvidhiPOSError(_("Quantity must be greater than 0 and at most {0}.").format(MAX_QTY))
	return value


def validate_percentage(value, maximum: float = 100.0) -> float:
	try:
		pct = float(value or 0)
	except (TypeError, ValueError):
		raise SanvidhiPOSError(_("Discount must be a number."))
	if pct < 0 or pct > maximum or pct != pct:
		raise SanvidhiPOSError(_("Discount must be between 0 and {0}%.").format(maximum))
	return pct


def clean_text(value, max_length: int = 140) -> str:
	"""Trim user text used in searches or remote filters."""
	text = (value or "").strip()
	return text[:max_length]
