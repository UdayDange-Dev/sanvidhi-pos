# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""The transaction lock's heartbeat, expiry and safe release, against the bench's real Redis.

"Another worker" is a second redis-py Lock on the same key with its own random token, which is
exactly what a second gunicorn worker or background job would hold.
"""

import re
import time

import frappe
import redis
from redis.exceptions import ConnectionError as RedisConnectionError

from sanvidhi_pos.integrations.erpnext_site_client import CONNECT_TIMEOUT
from sanvidhi_pos.services import checkout_service
from sanvidhi_pos.tests.utils import SanvidhiTestCase
from sanvidhi_pos.utils import audit, locks
from sanvidhi_pos.utils.locks import TransactionBusyError, TransactionLockLost, heartbeat, is_guarded, transaction_guard

LOG = "Sanvidhi Operation Log"


def ttl_ms(key: str) -> int:
	return redis.Redis.pttl(frappe.cache, key)


def expire_now(key: str) -> None:
	"""Let the lock run out, as if its holder had stalled past LOCK_TIMEOUT_SECONDS."""
	redis.Redis.pexpire(frappe.cache, key, 1)
	deadline = time.monotonic() + 2
	while redis.Redis.exists(frappe.cache, key) and time.monotonic() < deadline:
		time.sleep(0.005)


class TestLockHeartbeat(SanvidhiTestCase):
	def setUp(self):
		super().setUp()
		for name, value in (("WAIT_SECONDS", 0.2),):
			self.addCleanup(setattr, locks, name, getattr(locks, name))
			setattr(locks, name, value)

	# ------------------------------------------------------------------ helpers

	def other_worker(self, transaction: str, timeout: int = 60):
		lock = frappe.cache.lock(locks._key(transaction), timeout=timeout)
		self.assertTrue(lock.acquire(blocking=False), "the other worker could not take the free lock")

		def release():
			try:
				lock.release()
			except Exception:
				pass

		self.addCleanup(release)
		return lock

	def watch(self, hook=None):
		"""Record every request reaching either fake site as (site, method, remaining lock ms); run `hook` first."""
		calls = []
		for site in (self.asfsl, self.sai):
			original = site.handle

			def handle(http_method, url, params, data, headers, _site=site, _original=original):
				method = url.split("/api/method/")[-1] if "/api/method/" in url else url
				calls.append([_site.host, method])
				if hook:
					hook(_site, method, calls)
				return _original(http_method, url, params, data, headers)

			site.handle = handle
			self.addCleanup(setattr, site, "handle", original)
		return calls

	def drafts(self):
		return len(self.asfsl.invoices(docstatus=0)), len(self.sai.invoices(docstatus=0))

	def loss_logs(self, transaction):
		return frappe.get_all(LOG, filters={"operation": "Transaction Lock Lost", "transaction_ref": transaction},
			fields=["status", "message"])

	# ------------------------------------------------------------------ tests

	def test_lock_outlasts_the_longest_remote_call(self):
		self.assertEqual(locks.MAX_REMOTE_CALL_SECONDS, CONNECT_TIMEOUT + 120)
		self.assertGreaterEqual(locks.LOCK_TIMEOUT_SECONDS, locks.MAX_REMOTE_CALL_SECONDS + 30)
		self.assertLessEqual(locks.LOCK_TIMEOUT_SECONDS, 240)  # a crashed worker's lock clears in minutes

	def test_renewed_immediately_before_every_remote_call(self):
		txn = self.mixed_cart()
		key = locks._key(txn.name)

		def hook(site, method, calls):
			calls[-1].append(ttl_ms(key))  # what the lock had left when this request arrived
			redis.Redis.pexpire(frappe.cache, key, 500)  # pretend time passed until the next call

		calls = self.watch(hook)
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"])
		self.assertGreaterEqual(len(calls), 4)
		for _host, method, left in calls:
			self.assertGreater(left, (locks.LOCK_TIMEOUT_SECONDS - 5) * 1000, f"{method} was sent on an unrenewed lock")
		self.assertFalse(is_guarded(txn.name))

	def test_long_action_spans_several_lock_lifetimes(self):
		self.addCleanup(setattr, locks, "LOCK_TIMEOUT_SECONDS", locks.LOCK_TIMEOUT_SECONDS)
		locks.LOCK_TIMEOUT_SECONDS = 1
		txn = self.mixed_cart()
		key = locks._key(txn.name)

		def slow(site, method, calls):
			self.assertTrue(redis.Redis.exists(frappe.cache, key), "lock expired while the action was working")
			time.sleep(0.4)

		calls = self.watch(slow)
		started = time.monotonic()
		preview = checkout_service.prepare(txn.name)
		elapsed = time.monotonic() - started
		self.assertTrue(preview["ready"])
		self.assertGreater(elapsed, 2 * locks.LOCK_TIMEOUT_SECONDS, (elapsed, len(calls)))
		self.assertEqual(self.drafts(), (1, 1))
		self.assertEqual(self.loss_logs(txn.name), [])
		self.assertFalse(is_guarded(txn.name))

	def test_lost_lock_sends_no_further_remote_call(self):
		txn = self.mixed_cart()
		key = locks._key(txn.name)
		state = {}

		def take_over(site, method, calls):
			if site is self.asfsl and method == "frappe.client.insert" and "other" not in state:
				expire_now(key)
				state["other"] = self.other_worker(txn.name)
				state["at"] = len(calls)

		calls = self.watch(take_over)
		with self.assertRaises(TransactionLockLost):
			checkout_service.prepare(txn.name)
		self.assertEqual(len(calls), state["at"], f"requests were sent after the lock was lost: {calls[state['at']:]}")
		self.assertNotIn(self.sai.host, {c[0] for c in calls if c[1] == "frappe.client.insert"})
		other = state["other"]
		self.assertTrue(other.owned(), "the successor's lock was released or overwritten")
		self.assertEqual(redis.Redis.get(frappe.cache, key), other.local.token)

		logs = self.loss_logs(txn.name)
		self.assertEqual(len(logs), 1)
		self.assertIn("at a heartbeat", logs[0].message)
		self.assertIsNone(re.search(r"[0-9a-f]{32}", logs[0].message), "a lock token was written to the log")

		# Recovery once the other worker is done: drafts are found by key and replaced, never duplicated.
		other.release()
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"])
		self.assertEqual(self.drafts(), (1, 1))

	def test_original_holder_cannot_renew_or_release_successors_lock(self):
		txn = self.mixed_cart()
		key = locks._key(txn.name)
		with self.assertRaises(TransactionLockLost):
			with transaction_guard(txn.name) as guard:
				heartbeat()  # still ours: renews
				self.assertEqual(guard.renewals, 1)
				expire_now(key)
				other = self.other_worker(txn.name)
				heartbeat()  # token no longer ours: refused, nothing extended
		self.assertTrue(guard.lost)
		self.assertTrue(other.owned())
		self.assertEqual(redis.Redis.get(frappe.cache, key), other.local.token)
		self.assertGreater(ttl_ms(key), 55_000)  # the successor's own expiry, untouched
		heartbeat()  # outside any guarded action: nothing to check

	def test_redis_failure_during_renewal_stops_the_action(self):
		txn = self.mixed_cart()
		state = {}

		def break_redis(site, method, calls):
			if "broken" not in state:
				guard = locks._active()[-1]

				def unreachable():
					raise RedisConnectionError("Redis unreachable")

				guard.lock.reacquire = unreachable
				state["broken"] = len(calls)

		calls = self.watch(break_redis)
		with self.assertRaises(TransactionLockLost):
			checkout_service.prepare(txn.name)
		self.assertEqual(len(calls), state["broken"])  # ownership could not be confirmed: nothing more sent
		self.assertFalse(is_guarded(txn.name))  # the lock itself was still ours and was released

	def test_expiry_after_the_last_call_is_logged_not_raised(self):
		txn = self.mixed_cart()
		with transaction_guard(txn.name):
			expire_now(locks._key(txn.name))
		logs = self.loss_logs(txn.name)
		self.assertEqual(len(logs), 1)
		self.assertIn("when the action ended", logs[0].message)

	def test_logging_failure_does_not_hide_the_lock_loss(self):
		txn = self.mixed_cart()

		def broken_log(*args, **kwargs):
			raise RuntimeError("audit store down")

		self.addCleanup(setattr, audit, "log_operation", audit.log_operation)
		audit.log_operation = broken_log
		with self.assertRaises(TransactionLockLost):
			with transaction_guard(txn.name):
				expire_now(locks._key(txn.name))
				self.other_worker(txn.name)
				heartbeat()

	def test_crashed_worker_lock_expires_and_recovery_does_not_duplicate(self):
		txn = self.mixed_cart()
		preview = checkout_service.prepare(txn.name)
		self.assertEqual(self.drafts(), (1, 1))

		crashed = frappe.cache.lock(locks._key(txn.name), timeout=1)  # a worker that died holding the lock
		self.assertTrue(crashed.acquire(blocking=False))
		with self.assertRaises(TransactionBusyError):
			checkout_service.prepare(txn.name)
		time.sleep(1.1)  # expires by itself; nobody released it

		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"])
		self.assertEqual(self.drafts(), (1, 1))  # the earlier drafts were found by key and replaced
		status = checkout_service.confirm(txn.name, preview["preview_hash"], request_id="after-crash")
		self.assertEqual(status["status"], "Completed")
		self.assertEqual((len(self.asfsl.invoices(docstatus=1)), len(self.sai.invoices(docstatus=1))), (1, 1))
