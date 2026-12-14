# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""One checkout action per transaction at a time.

Checkout steps commit after every remote call (see `utils.db.commit`), and a commit releases the
transaction's row lock (SELECT ... FOR UPDATE). Without a further guard, a second request for the
same transaction (a double click, a second tab, a retry racing a prepare) could start while the
first is still talking to the business sites, and both would create or delete remote drafts.

`transaction_guard` holds a Redis lock for the whole action, across those commits. A second action
on the same transaction waits briefly, then is refused with a clear message; it never runs
alongside the first. Always take this guard before the row lock, so the order is the same
everywhere and the two cannot deadlock.
"""

from contextlib import contextmanager

import frappe
from frappe import _
from redis.exceptions import LockError

from sanvidhi_pos.utils.exceptions import InvalidStateError

# Longest a guard can be held if its worker dies without releasing it. Prepare and confirm make
# a few remote calls per site, each with its own timeout; this leaves ample headroom.
LOCK_TIMEOUT_SECONDS = 600
# How long a second request waits for the first to finish before it is refused.
WAIT_SECONDS = 3


class TransactionBusyError(InvalidStateError):
	"""Another checkout action holds this transaction's guard."""


def _key(transaction: str) -> str:
	return frappe.cache.make_key(f"sanvidhi_pos:transaction_guard:{transaction}")


@contextmanager
def transaction_guard(transaction: str, wait: float | None = None):
	wait = WAIT_SECONDS if wait is None else wait
	lock = frappe.cache.lock(_key(transaction), timeout=LOCK_TIMEOUT_SECONDS, blocking_timeout=wait)
	if not lock.acquire(blocking=wait > 0):
		raise TransactionBusyError(
			_("Transaction {0} is busy with another checkout action. Wait a moment and refresh.").format(transaction))
	try:
		yield
	finally:
		try:
			lock.release()
		except LockError:
			pass  # expired after LOCK_TIMEOUT_SECONDS; nothing left to release


def guarded(fn):
	"""Run `fn(transaction, ...)` under `transaction_guard(transaction)`."""
	from functools import wraps

	@wraps(fn)
	def wrapper(*args, **kwargs):
		transaction = args[0] if args else kwargs["transaction"]
		with transaction_guard(transaction):
			return fn(*args, **kwargs)

	return wrapper


def is_guarded(transaction: str) -> bool:
	return frappe.cache.lock(_key(transaction)).locked()
