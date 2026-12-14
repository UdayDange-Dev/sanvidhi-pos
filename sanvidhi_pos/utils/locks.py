# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""One checkout action per transaction at a time.

Checkout steps commit after every remote call (see `utils.db.commit`), and a commit releases the
transaction's row lock (SELECT ... FOR UPDATE). Without a further guard, a second request for the
same transaction (a double click, a second tab, a retry racing a prepare) could start while the
first is still talking to the business sites, and both would create or delete remote drafts.

`transaction_guard` holds a Redis lock for the whole action, across those commits.

Lifecycle (every Redis operation is one atomic command or Lua script, from redis-py's `Lock`):

acquire    SET key <random token> NX PX <timeout>. The token is unique to this holder and kept in
           thread-local storage; nobody else can renew or release with it.
heartbeat  Right before every call to a business site and before every commit of a guarded action:
           a Lua script compares the stored token with ours and, only if they match, resets the
           expiry (PEXPIRE) in the same step. There is no GET-then-EXPIRE window. If the token no
           longer matches (the lock expired; someone else may hold it) or Redis cannot confirm it,
           the action stops with `TransactionLockLost` before sending that request or committing.
release    A Lua script deletes the key only if it still holds our token, so a holder whose lock
           expired can never delete a successor's lock.
expiry     A crashed worker never releases; its lock expires after LOCK_TIMEOUT_SECONDS.

LOCK_TIMEOUT_SECONDS is longer than the longest single remote call (connect timeout plus the
highest configurable read timeout) and is renewed right before each call, so the lock of a worker
that is making progress does not expire. What this cannot guarantee is set out in
docs/developer-guide.md (Locking): a worker that stalls for longer than the timeout after a
heartbeat (paused process, lost Redis connection, a reply trickling in for longer than the read
timeout) can outlive its lock. The per-batch Submitting claim and reconciliation by idempotency key
remain the last line of defence against duplicate invoices.

A second action on the same transaction waits briefly, then is refused with `TransactionBusyError`;
it never runs alongside the first. Always take this guard before the row lock, so the order is the
same everywhere and the two cannot deadlock.
"""

from contextlib import contextmanager
from functools import wraps

import frappe
from frappe import _
from redis.exceptions import LockError, RedisError

from sanvidhi_pos.utils.exceptions import InvalidStateError

#: Longest single call to a business site: connect timeout (erpnext_site_client.CONNECT_TIMEOUT)
#: plus the highest read timeout a site connection may configure (Request Timeout, at most 120 s).
MAX_REMOTE_CALL_SECONDS = 5 + 120
#: Lock expiry. Renewed before every remote call and commit; also how long a crashed worker's lock lingers.
LOCK_TIMEOUT_SECONDS = 180
#: How long a second request waits for the first to finish before it is refused.
WAIT_SECONDS = 3

assert LOCK_TIMEOUT_SECONDS >= MAX_REMOTE_CALL_SECONDS + 30, "the lock must outlast one remote call"


class TransactionBusyError(InvalidStateError):
	"""Another checkout action holds this transaction's guard. Raised before anything is done."""


class TransactionLockLost(frappe.ValidationError):
	"""This action's guard expired or could not be confirmed mid-way; it stopped before its next
	remote call or commit. Deliberately not a SanvidhiPOSError, so the per-site error handling of
	checkout does not catch it and carry on with the next business site."""


class _Guard:
	__slots__ = ("transaction", "lock", "renewals", "lost")

	def __init__(self, transaction: str, lock):
		self.transaction = transaction
		self.lock = lock
		self.renewals = 0
		self.lost = False


def _key(transaction: str) -> str:
	return frappe.cache.make_key(f"sanvidhi_pos:transaction_guard:{transaction}")


def _active() -> list:
	guards = getattr(frappe.local, "sanvidhi_pos_guards", None)
	if guards is None:
		guards = frappe.local.sanvidhi_pos_guards = []
	return guards


def heartbeat() -> None:
	"""Confirm and renew every guard held by this request or job. Call right before a remote call
	or a commit. No-op outside a guarded action (product sync, connection tests, background
	submission; the latter is protected by the per-batch Submitting claim instead)."""
	for guard in list(_active()):
		if guard.lost:
			raise TransactionLockLost(_lost_message(guard.transaction))
		try:
			guard.lock.reacquire()  # Lua: stored token == ours ? PEXPIRE : refuse. One atomic step.
		except (LockError, RedisError) as e:
			guard.lost = True
			raise TransactionLockLost(_lost_message(guard.transaction)) from e
		guard.renewals += 1


def _lost_message(transaction: str) -> str:
	return _("Transaction {0}: this checkout action lost its hold on the transaction and stopped before contacting a "
		"business site again. Refresh the transaction; recovery checks each business site before anything is retried.").format(transaction)


def _record_loss(guard: "_Guard", when: str, discard: bool) -> None:
	"""Audit an ownership loss. Never raises, so it cannot hide the error being raised."""
	try:
		from sanvidhi_pos.utils.audit import log_operation
		from sanvidhi_pos.utils.db import commit, rollback

		if discard:
			rollback()  # this worker's uncommitted writes must not be saved by the commit below
		log_operation("Transaction Lock Lost", "Failed", transaction=guard.transaction,
			message=f"The transaction lock was no longer held {when}, after {guard.renewals} renewals.")
		commit(check_lock=False)
	except Exception:
		pass


@contextmanager
def transaction_guard(transaction: str, wait: float | None = None):
	wait = WAIT_SECONDS if wait is None else wait
	lock = frappe.cache.lock(_key(transaction), timeout=LOCK_TIMEOUT_SECONDS, blocking_timeout=wait)
	if not lock.acquire(blocking=wait > 0):  # SET key token NX PX timeout
		raise TransactionBusyError(
			_("Transaction {0} is busy with another checkout action. Wait a moment and refresh.").format(transaction))
	guard = _Guard(transaction, lock)
	_active().append(guard)
	failed = False
	try:
		yield guard
	except TransactionLockLost:
		failed = True
		if guard.lost:
			_record_loss(guard, "at a heartbeat", discard=True)
		raise
	except BaseException:
		failed = True
		raise
	finally:
		if guard in _active():
			_active().remove(guard)
		try:
			lock.release()  # Lua: stored token == ours ? DEL : refuse. Never deletes a successor's lock.
		except (LockError, RedisError):
			if not guard.lost:
				guard.lost = True
				_record_loss(guard, "when the action ended", discard=failed)


def guarded(fn):
	"""Run `fn(transaction, ...)` under `transaction_guard(transaction)`."""

	@wraps(fn)
	def wrapper(*args, **kwargs):
		transaction = args[0] if args else kwargs["transaction"]
		with transaction_guard(transaction):
			return fn(*args, **kwargs)

	return wrapper


def is_guarded(transaction: str) -> bool:
	return frappe.cache.lock(_key(transaction)).locked()
