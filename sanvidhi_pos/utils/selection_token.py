# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Opaque selection tokens: the browser chooses a business's customer without ever seeing its ID.

When the server offers a business's customer to the counter (a search result, or a candidate to confirm), it sends
a token instead of the customer's ID. The token is encrypted and authenticated (Fernet, with a key derived from the
site's encryption key for this purpose only), so the browser can neither read the ID inside nor change it. It is
bound to:

- the purpose (``select`` a search result, ``match`` a candidate for the cart's customer, ``link`` the managers' tool);
- the user it was issued to;
- the POS profile;
- the local customer and the cart (for ``match``);
- the business (site connection);
- the business's customer it stands for;
- an expiry (10 minutes).

`redeem` refuses a token used by anyone else, with another profile, customer, cart, business or purpose, after
expiry, or altered in any way. The refusal message never contains what was inside.
"""

import base64
import hashlib
import json
import time

import frappe
from cryptography.fernet import Fernet, InvalidToken
from frappe import _

from sanvidhi_pos.utils.exceptions import SanvidhiPOSError

TTL_SECONDS = 600
SELECT, MATCH, LINK = "select", "match", "link"  # a search result; a candidate for the cart's customer; the manual link tool


class InvalidSelectionError(SanvidhiPOSError):
	"""A selection token is expired, altered or used outside its scope."""


def _now() -> int:
	return int(time.time())


def _fernet() -> Fernet:
	from frappe.utils.password import get_encryption_key

	digest = hashlib.sha256(b"sanvidhi-pos:selection-token:v1:" + get_encryption_key().encode()).digest()
	return Fernet(base64.urlsafe_b64encode(digest))


def issue(purpose: str, *, site: str, remote: str, profile: str | None = None, customer: str | None = None,
		transaction: str | None = None) -> str:
	payload = {"v": 1, "k": purpose, "u": frappe.session.user, "p": profile or "", "c": customer or "", "t": transaction or "",
		"s": site, "r": remote, "e": _now() + TTL_SECONDS}
	return _fernet().encrypt(json.dumps(payload, separators=(",", ":")).encode()).decode()


def redeem(token, purpose: str, *, profile: str | None = None, customer: str | None = None, transaction: str | None = None,
		site: str | None = None, allowed_sites: set[str] | None = None) -> dict:
	"""The token's content after every check: {"site", "remote"}. Raises InvalidSelectionError otherwise."""
	refused = InvalidSelectionError(_("This choice is no longer valid. Search for the customer again."))
	if not isinstance(token, str) or not token or len(token) > 2000:
		raise refused
	try:
		data = json.loads(_fernet().decrypt(token.encode()))
	except (InvalidToken, ValueError, TypeError):
		raise refused from None
	if not isinstance(data, dict) or data.get("v") != 1 or data.get("k") != purpose:
		raise refused
	if data.get("u") != frappe.session.user or data.get("p") != (profile or ""):
		raise refused
	if data.get("c") != (customer or "") or data.get("t") != (transaction or ""):
		raise refused
	if site is not None and data.get("s") != site:
		raise refused
	if allowed_sites is not None and data.get("s") not in allowed_sites:
		raise refused
	if not isinstance(data.get("e"), int) or data["e"] < _now():
		raise InvalidSelectionError(_("This choice has expired. Search for the customer again."))
	if not data.get("s") or not data.get("r"):
		raise refused
	return {"site": data["s"], "remote": data["r"]}
