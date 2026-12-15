# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Server-side paging shared by every list endpoint: offset + capped page size, and a has_more flag
taken from one extra row (no second COUNT query is needed to know whether another page exists)."""


def _int(value, default: int = 0) -> int:
	try:
		return int(value)
	except (TypeError, ValueError):
		return default


def page_args(start=0, page_length=None, default: int = 50, maximum: int = 200) -> tuple[int, int]:
	"""A non-negative offset and a page size between 1 and `maximum` (bad input falls back to the defaults)."""
	return max(_int(start), 0), min(max(_int(page_length, default), 1), maximum)


def paged(rows: list, page_length: int) -> dict:
	"""Callers fetch page_length + 1 rows; the extra row only tells whether another page exists."""
	return {"rows": rows[:page_length], "has_more": len(rows) > page_length}
