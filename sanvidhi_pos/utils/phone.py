# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Mobile numbers: one normalised form for matching a customer across businesses.

The number as typed is always kept for display. The normalised form is digits only, with the country code
and no leading +, e.g. 919876543210:

- an Indian mobile number is recognised with or without +91, 91 or a leading 0, and with any spaces,
  brackets, dots or hyphens: "+91 98765 43210", "098765-43210", "919876543210" and "98765 43210" are all
  919876543210. It must have 10 digits starting with 6, 7, 8 or 9;
- any other country must be written with its code after + or 00 ("+44 7700 900123" gives 447700900123),
  8 to 15 digits in all (E.164);
- anything else (a landline without a code, too few or too many digits, letters) does not normalise:
  `normalize_mobile` returns None and the number is never used to match anyone.
"""

import re

from frappe import _

from sanvidhi_pos.utils.exceptions import SanvidhiPOSError

_ALLOWED = re.compile(r"^\(?\+?[\d\s().\-/]+$")  # "+91 …", "(+91) …", "0091 …"
_INDIAN_MOBILE = re.compile(r"^[6-9]\d{9}$")


def normalize_mobile(value) -> str | None:
	text = str(value or "").strip()
	if not text or not _ALLOWED.match(text):
		return None
	bare = re.sub(r"[\s().\-/]", "", text)
	international = bare.startswith("+") or bare.startswith("00")
	digits = re.sub(r"\D", "", text)
	if international:
		if digits.startswith("00"):
			digits = digits[2:]
		if digits.startswith("91"):
			return digits if _INDIAN_MOBILE.match(digits[2:]) else None
		return digits if 8 <= len(digits) <= 15 and not digits.startswith("0") else None
	if len(digits) == 10 and _INDIAN_MOBILE.match(digits):
		return "91" + digits
	if len(digits) == 11 and digits.startswith("0") and _INDIAN_MOBILE.match(digits[1:]):
		return "91" + digits[1:]
	if len(digits) == 12 and digits.startswith("91") and _INDIAN_MOBILE.match(digits[2:]):
		return digits
	return None


def require_mobile(value) -> tuple[str, str]:
	"""(as typed, normalised) for a number a cashier entered, or a clear error."""
	text = str(value or "").strip()
	if not text:
		raise SanvidhiPOSError(_("Enter the customer's mobile number."))
	normalized = normalize_mobile(text)
	if not normalized:
		raise SanvidhiPOSError(_("{0} is not a valid mobile number. Use a 10-digit Indian mobile number, or + and the country code.").format(text[:40]))
	return text[:40], normalized


def search_pattern(normalized: str) -> str:
	"""A LIKE pattern that finds the number however it was formatted when stored: the last ten digits with a
	wildcard between each one. It can find too much, never too little; callers compare normalised values."""
	tail = normalized[-10:]
	return "%" + "%".join(tail) + "%"


def digits_query(query) -> str | None:
	"""The digits of a search text that is a phone number (at least 4 digits and nothing but phone characters)."""
	text = str(query or "").strip()
	if not text or not _ALLOWED.match(text):
		return None
	digits = re.sub(r"\D", "", text)
	return digits if len(digits) >= 4 else None


def _name_tokens(name) -> list[str]:
	return [t for t in re.sub(r"[^\w\s]", " ", str(name or "").casefold()).split() if t]


def names_compatible(a, b) -> bool:
	"""Do two names plausibly belong to the same person? Equal ignoring case, spacing and punctuation, or one is
	the other with words added ("Ramesh Patil" / "Ramesh B. Patil"); the first word must agree. A different
	name is a material conflict: never matched automatically."""
	ta, tb = _name_tokens(a), _name_tokens(b)
	if not ta or not tb:
		return False
	if ta == tb:
		return True
	short, long = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
	return short[0] == long[0] and all(t in long for t in short)


def mask(normalized: str | None) -> str:
	"""For logs: never the whole number."""
	return f"…{normalized[-4:]}" if normalized else "-"
