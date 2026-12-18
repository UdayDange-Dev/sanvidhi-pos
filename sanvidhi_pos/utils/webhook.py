# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Checks for the customer webhook a business site sends (an ERPNext Webhook on Customer).

A call is accepted only when all of these hold:

1. the body is small and is JSON with the business's site code, the customer ID and the time it was sent;
2. the site code names an enabled connection with automatic customer sync on and a webhook secret;
3. the `X-Frappe-Webhook-Signature` header is the base64 HMAC-SHA256 of the exact body with that secret (what
   ERPNext's Webhook sends when "Enable Security" is on);
4. the sending time, which is inside the signed body, is within `MAX_SKEW_SECONDS` of now;
5. the same signature has not been seen before (replay protection, kept in Redis for longer than the time window).

The payload is never trusted for data: it only says which customer to read again from that business.
"""

import base64
import hashlib
import hmac
import json
from datetime import datetime, timezone

import frappe
from frappe.utils import get_datetime, now_datetime

SIGNATURE_HEADER = "X-Frappe-Webhook-Signature"
MAX_BODY_BYTES = 4096
MAX_SKEW_SECONDS = 300
REPLAY_TTL_SECONDS = 2 * MAX_SKEW_SECONDS + 60


class WebhookRefused(Exception):
	"""Why a webhook call was refused. The reason is logged; the caller only ever gets a generic answer."""


def sign(secret: str, body: bytes) -> str:
	return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def signature_ok(secret: str, body: bytes, signature: str | None) -> bool:
	if not secret or not signature:
		return False
	return hmac.compare_digest(sign(secret, body), signature.strip())


def parse(body: bytes) -> dict:
	if not body or len(body) > MAX_BODY_BYTES:
		raise WebhookRefused("body missing or too large")
	try:
		data = json.loads(body)
	except ValueError:
		raise WebhookRefused("body is not JSON") from None
	if not isinstance(data, dict):
		raise WebhookRefused("body is not an object")
	out = {k: str(data.get(k) or "").strip()[:140] for k in ("site", "customer", "modified", "sent_at")}
	if not out["site"] or not out["customer"] or not out["sent_at"]:
		raise WebhookRefused("site, customer and sent_at are required")
	return out


def sent_time(value: str) -> datetime:
	"""The sending time as this site's local time. A value with a UTC offset is converted; a value without one is
	taken as the business's system time, which must be the same time zone as this site's."""
	try:
		parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError:
		try:
			parsed = get_datetime(value)
		except Exception:
			raise WebhookRefused("sent_at is not a time") from None
	if parsed.tzinfo:
		from frappe.utils import convert_utc_to_system_timezone

		parsed = convert_utc_to_system_timezone(parsed.astimezone(timezone.utc).replace(tzinfo=None)).replace(tzinfo=None)
	return parsed


def check_time(value: str, now: datetime | None = None) -> None:
	now = now or now_datetime()
	if abs((now - sent_time(value)).total_seconds()) > MAX_SKEW_SECONDS:
		raise WebhookRefused("sent_at is outside the allowed time window")


def claim_once(signature: str) -> None:
	"""Refuse a signature seen before (Redis SET NX with expiry: atomic across workers)."""
	key = frappe.cache.make_key("sanvidhi_pos:customer_webhook:" + hashlib.sha256(signature.encode()).hexdigest())
	if not frappe.cache.set(key, "1", ex=REPLAY_TTL_SECONDS, nx=True):
		raise WebhookRefused("replayed")
