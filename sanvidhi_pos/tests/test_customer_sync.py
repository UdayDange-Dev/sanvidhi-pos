# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Unified customer master: two-way customer synchronisation with the business sites.

Every business site is a fake (tests/fake_site.py); nothing here reaches a real ERPNext site. Background jobs are
captured and run by the test, in order, so each step can be checked."""

import json
import random
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from sanvidhi_pos.api import customer_sync as sync_api
from sanvidhi_pos.api import customers as customers_api
from sanvidhi_pos.services import customer_service as cs
from sanvidhi_pos.services import customer_sync_service as sync
from sanvidhi_pos.tests.utils import ASFSL, CASHIER, MANAGER, SAI, SanvidhiTestCase, unused_name_word
from sanvidhi_pos.utils import webhook
from sanvidhi_pos.utils.exceptions import MappingExistsError

MAPPING, EVENT, RUN, CONN = sync.MAPPING, sync.EVENT, sync.RUN, sync.CONNECTION
SINCE = "2026-12-01 00:00:00"
MOBILE, NORM = "9876543210", "919876543210"
REAL_JOB_ACTIVE = sync._job_active  # before any test patches it


# ------------------------------------------------------------------------------------------------ pure rules


class TestSyncRules(UnitTestCase):
	def local(self, customer_name="Ravi Kumar", **kw):
		return {"name": "C-1", "customer_name": customer_name, "email": None, "mobile": NORM, "gstins": set(), "linked_here": False, **kw}

	def remote(self, name="Ravi Kumar", mobile=NORM, **kw):
		return {"customer_name": name, "mobile": mobile, "email": None, "gstin": None, **kw}

	def test_backoff_grows_and_is_capped(self):
		self.assertEqual([sync.backoff_minutes(n) for n in (1, 2, 3, 4)], [5, 15, 45, 135])
		self.assertEqual(sync.backoff_minutes(9), sync.MAX_BACKOFF_MINUTES)

	def test_one_mobile_match_with_a_compatible_name_links(self):
		decision, local, _ = sync.classify(self.remote(), [self.local()], [])
		self.assertEqual((decision, local["name"]), ("link", "C-1"))

	def test_unsafe_mobile_matches_need_a_person(self):
		cases = {
			"several": ([self.local(), self.local("Ravi K", name="C-2")], self.remote()),
			"other name": ([self.local("Suresh Patil")], self.remote()),
			"gstin": ([self.local(gstins={"27AAAAA0000A1Z5"})], self.remote(gstin="29BBBBB1111B1Z5")),
			"email": ([self.local(email="a@x.test")], self.remote(email="b@x.test")),
			"already linked there": ([self.local(linked_here=True)], self.remote()),
		}
		for label, (by_mobile, remote) in cases.items():
			with self.subTest(label):
				decision, local, reason = sync.classify(remote, by_mobile, [])
				self.assertEqual(decision, "verify")
				self.assertIsNone(local)
				self.assertTrue(reason)

	def test_a_name_alone_never_links(self):
		self.assertEqual(sync.classify(self.remote(mobile=None), [], [self.local()])[0], "verify")
		self.assertEqual(sync.classify(self.remote(), [], [self.local(mobile=None)])[0], "verify")
		self.assertEqual(sync.classify(self.remote(mobile=None), [], [])[0], "create")
		self.assertEqual(sync.classify(self.remote(), [], [self.local(mobile="919000000001")])[0], "create")  # namesake, other number

	def test_reconcile_fields(self):
		synced = {"customer_name": "Ravi", "mobile": NORM, "email": None}
		take, conflicts = sync.reconcile_fields(synced, dict(synced), {**synced, "customer_name": "Ravi Kumar"})
		self.assertEqual((take, conflicts), ({"customer_name": "Ravi Kumar"}, {}))
		take, conflicts = sync.reconcile_fields(synced, {**synced, "customer_name": "Ravi K"}, {**synced, "customer_name": "Ravi Kumar"})
		self.assertEqual(take, {})
		self.assertEqual(conflicts["customer_name"], {"last": "Ravi", "pos": "Ravi K", "business": "Ravi Kumar", "kind": "both_changed"})
		take, conflicts = sync.reconcile_fields(synced, dict(synced), {**synced, "mobile": "919000000001"})
		self.assertEqual(take, {})  # mobile from a business is never applied
		self.assertEqual(conflicts["mobile"]["kind"], "business_contact_change")

	def test_webhook_signature_and_body(self):
		body = json.dumps({"site": "X", "customer": "CUST-1", "sent_at": "2026-12-18 10:00:00"}).encode()
		sig = webhook.sign("s3cret", body)
		self.assertTrue(webhook.signature_ok("s3cret", body, sig))
		self.assertFalse(webhook.signature_ok("other", body, sig))
		self.assertFalse(webhook.signature_ok("s3cret", body + b" ", sig))
		self.assertFalse(webhook.signature_ok("", body, sig))
		self.assertFalse(webhook.signature_ok("s3cret", body, None))
		for bad in (b"", b"[]", b"not json", b"x" * (webhook.MAX_BODY_BYTES + 1), json.dumps({"site": "X"}).encode()):
			with self.subTest(bad=bad[:20]), self.assertRaises(webhook.WebhookRefused):
				webhook.parse(bad)


# ------------------------------------------------------------------------------------------------ integration


class SyncTestCase(SanvidhiTestCase):
	def setUp(self):
		super().setUp()
		self.jobs: list[tuple[str, str, dict]] = []

		def capture(method, job_id, **kwargs):
			if not any(j[1] == job_id for j in self.jobs):  # a queued job id is not queued twice
				self.jobs.append((method, job_id, kwargs))

		p = patch.object(sync, "_enqueue", side_effect=capture)
		p.start()
		self.addCleanup(p.stop)
		frappe.cache.delete_keys("sanvidhi_pos:customer_sync_fields:")
		for site in (ASFSL, SAI):
			frappe.db.set_value(CONN, site, {"webhook_secret": None, "auto_customer_sync": 0, "auto_customer_sync_since": None,
				"customer_sync_watermark": None})

	def enable(self, *sites, since=SINCE):
		for site in sites or (ASFSL, SAI):
			frappe.db.set_value(CONN, site, {"auto_customer_sync": 1, "auto_customer_sync_since": since})

	def run_jobs(self, limit=100):
		ran = []
		while self.jobs and len(ran) < limit:
			method, _, kwargs = self.jobs.pop(0)
			ran.append((method, kwargs, getattr(sync, method)(**kwargs)))
		return ran

	def conn(self, site):
		return frappe.get_doc(CONN, site)

	def mapping(self, customer, site):
		return frappe.db.get_value(MAPPING, {"customer": customer, "site_connection": site},
			["name", "status", "remote_customer", "mapping_source", "synced_values", "conflict", "attempts", "next_retry_on", "source_business"], as_dict=True)

	def local_by_mobile(self, norm=NORM):
		return frappe.get_all("Customer", filters={"spos_mobile_normalized": norm}, fields=["name", "customer_name", "spos_source"])

	def import_(self, site):
		return sync.reconcile_site(site, "import", user="Administrator")

	def created_on(self, fake):
		return [c for c in fake.tables["Customer"] if (c.get("customer_pos_id") or "").startswith("SPOS-")]


class TestInitialImport(SyncTestCase):
	def test_import_from_asfsl_creates_unified_customers_and_pushes_nothing(self):
		self.enable()
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no="+91 98765 43210", modified="2026-11-01 09:00:00.000000")
		self.asfsl.add_customer("CUST-A2", "Meena Shah", mobile_no="9123456780", email_id="Meena@Example.test", modified="2026-11-02 09:00:00.000000")
		self.asfsl.add_customer("CUST-A3", "Cash Buyer", modified="2026-11-03 09:00:00.000000")  # no mobile
		result = self.import_(ASFSL)
		self.assertEqual(result["status"], "Completed")
		self.assertEqual(result["imported"], 3)
		ravi = self.local_by_mobile()
		self.assertEqual(len(ravi), 1)
		self.assertEqual(ravi[0].spos_source, ASFSL)
		m = self.mapping(ravi[0].name, ASFSL)
		self.assertEqual((m.status, m.remote_customer, m.mapping_source), ("Linked", "CUST-A1", "Imported from Business"))
		self.assertEqual(json.loads(m.synced_values), {"customer_name": "Ravi Kumar", "mobile": NORM, "email": None})
		self.assertTrue(frappe.db.exists("Customer", {"customer_name": "Cash Buyer"}))
		# historical customers are not pushed anywhere: no job, nothing on SAI
		self.assertEqual(self.jobs, [])
		self.assertEqual(self.created_on(self.sai), [])
		run = frappe.get_doc(RUN, result["run"])
		self.assertEqual((run.run_type, run.status, run.imported), ("Import", "Completed", 3))

	def test_import_from_sai_maps_an_existing_pos_customer_by_mobile(self):
		local = cs.create_local_customer("Ravi Kumar", "09876543210")["name"]
		self.sai.add_customer("CUST-S9", "RAVI  kumar", mobile_no="91 9876543210")
		result = self.import_(SAI)
		self.assertEqual(result["mapped"], 1)
		m = self.mapping(local, SAI)
		self.assertEqual((m.status, m.remote_customer, m.mapping_source), ("Linked", "CUST-S9", "Linked Existing"))
		self.assertEqual(len(self.local_by_mobile()), 1)  # no second POS customer

	def test_walk_in_customers_are_never_imported(self):
		self.import_(ASFSL)
		self.assertFalse(frappe.db.exists("Customer", {"customer_name": "Walk-in ASFSL"}))
		self.assertFalse(frappe.db.exists(MAPPING, {"remote_customer": "Walk-in ASFSL"}))

	def test_import_is_idempotent(self):
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		self.import_(ASFSL)
		again = self.import_(ASFSL)
		self.assertEqual(again["imported"], 0)
		self.assertEqual(len(self.local_by_mobile()), 1)
		self.assertEqual(frappe.db.count(MAPPING, {"site_connection": ASFSL, "remote_customer": "CUST-A1"}), 1)

	def test_without_the_gstin_field_the_import_still_works(self):
		self.asfsl.has_gstin = False
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		self.assertEqual(self.import_(ASFSL)["imported"], 1)

	def test_a_business_that_is_down_fails_the_run_without_touching_data(self):
		self.asfsl.down = True
		before = frappe.db.count("Customer")
		result = self.import_(ASFSL)
		self.assertEqual(result["status"], "Failed")
		self.assertTrue(result["message"])
		self.assertEqual(frappe.db.count("Customer"), before)


class TestMatching(SyncTestCase):
	def test_duplicate_mobile_needs_a_manager_who_can_link_it(self):
		a = cs.create_local_customer("Ravi Kumar", MOBILE)["name"]
		b = frappe.get_doc({"doctype": "Customer", "customer_name": "Ravi K", "customer_type": "Individual", "mobile_no": "+91 98765 43210",
			"customer_group": frappe.db.get_value("Customer Group", {"is_group": 0}), "territory": frappe.db.get_value("Territory", {"is_group": 0})}
			).insert(ignore_permissions=True).name
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		self.import_(ASFSL)
		ev = frappe.get_all(EVENT, filters={"remote_customer": "CUST-A1"}, fields=["name", "status", "candidates", "last_error"])[0]
		self.assertEqual(ev.status, "Needs Verification")
		candidates = json.loads(ev.candidates)
		self.assertEqual({c["customer"] for c in candidates}, {a, b})
		self.assertTrue(all("98765" not in (c["mobile"] or "") for c in candidates))  # masked
		self.assertIsNone(self.mapping(a, ASFSL))
		sync.resolve_review(ev.name, b, MANAGER)
		self.assertEqual(self.mapping(b, ASFSL).remote_customer, "CUST-A1")
		self.assertEqual(frappe.db.get_value(EVENT, ev.name, ["status", "decided_by"]), ("Resolved", MANAGER))

	def test_name_only_match_is_never_linked(self):
		existing = cs.create_local_customer("Gopal Rao", None, mobile_required=False)["name"]
		self.asfsl.add_customer("CUST-A1", "Gopal Rao")
		self.import_(ASFSL)
		self.assertEqual(frappe.db.get_value(EVENT, {"remote_customer": "CUST-A1"}, "status"), "Needs Verification")
		self.assertIsNone(self.mapping(existing, ASFSL))
		self.assertEqual(frappe.db.count("Customer", {"customer_name": "Gopal Rao"}), 1)

	def test_gstin_conflict_needs_a_manager(self):
		local = cs.create_local_customer("Ravi Kumar", MOBILE)["name"]
		self.sai.add_customer("CUST-S1", "Ravi Kumar", mobile_no=MOBILE, gstin="27AAAAA0000A1Z5")
		self.import_(SAI)
		self.assertEqual(self.mapping(local, SAI).status, "Linked")
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE, gstin="29BBBBB1111B1Z5")
		self.import_(ASFSL)
		self.assertIn("GSTIN", frappe.db.get_value(EVENT, {"remote_customer": "CUST-A1", "status": "Needs Verification"}, "last_error"))
		self.assertIsNone(self.mapping(local, ASFSL))

	def test_two_business_customers_with_one_mobile_on_the_same_business(self):
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE, modified="2026-11-01 00:00:00.000000")
		self.asfsl.add_customer("CUST-A2", "Ravi Kumar", mobile_no=MOBILE, modified="2026-11-02 00:00:00.000000")
		result = self.import_(ASFSL)
		self.assertEqual(result["imported"], 1)
		self.assertEqual(frappe.db.get_value(EVENT, {"remote_customer": "CUST-A2"}, "status"), "Needs Verification")
		self.assertEqual(len(self.local_by_mobile()), 1)

	def test_one_business_customer_is_never_linked_to_two_pos_customers(self):
		a = cs.create_local_customer("Ravi Kumar", MOBILE)["name"]
		b = cs.create_local_customer("Asha Patil", "9123456780")["name"]
		cs.map_customer(a, ASFSL, "CUST-ASF-01")
		with self.assertRaises(MappingExistsError):
			cs.map_customer(b, ASFSL, "CUST-ASF-01")
		# mappings without a business customer yet are not limited
		cs._save_mapping(a, SAI, status="Pending")
		cs._save_mapping(b, SAI, status="Pending")
		self.assertEqual(frappe.db.count(MAPPING, {"site_connection": SAI, "status": "Pending"}), 2)
		self.assertIsNone(frappe.db.get_value(MAPPING, {"customer": a, "site_connection": SAI}, "remote_customer"))


class TestBusinessToPos(SyncTestCase):
	def test_customer_created_in_asfsl_reaches_pos_and_sai(self):
		self.enable()
		self.asfsl.add_customer("CUST-A7", "Kiran Desai", mobile_no="+91 91234 56780", gstin="27AAAAA0000A1Z5", customer_group="Dealer",
			territory="Pune", credit_limit=50000, tax_category="In-State")
		event = sync.queue_event(self.conn(ASFSL), "CUST-A7", self.asfsl.customer("CUST-A7")["modified"])
		self.assertEqual(self.run_jobs()[0][2], "Done")
		local = self.local_by_mobile("919123456780")[0].name
		self.assertEqual(frappe.db.get_value(EVENT, event, ["status", "customer"]), ("Done", local))
		self.run_jobs()  # the push to SAI
		created = self.created_on(self.sai)
		self.assertEqual(len(created), 1)
		sai_row = created[0]
		self.assertEqual(sai_row["customer_pos_id"], cs.marker(local, SAI))
		self.assertEqual(self.mapping(local, SAI).remote_customer, sai_row["name"])
		# SAI's own group and territory; nothing business-specific of ASFSL went across
		sent = sai_row["inserted"]
		self.assertEqual((sent["customer_group"], sent["territory"]), ("Individual", "India"))
		for field in ("gstin", "tax_id", "tax_category", "credit_limit", "default_price_list", "customer_details", "address"):
			self.assertNotIn(field, sent)
		self.assertNotEqual(frappe.db.get_value("Customer", local, "customer_group"), "Dealer")
		self.assertEqual(self.created_on(self.asfsl), [])  # nothing sent back to its source

	def test_customer_created_in_sai_reaches_asfsl(self):
		self.enable()
		self.sai.add_customer("CUST-S7", "Lata Joshi", mobile_no="9988776655")
		sync.queue_event(self.conn(SAI), "CUST-S7", self.sai.customer("CUST-S7")["modified"])
		self.run_jobs()
		self.assertEqual([c["customer_name"] for c in self.created_on(self.asfsl)], ["Lata Joshi"])

	def test_customers_without_mobile_are_imported_but_not_pushed(self):
		self.enable()
		self.asfsl.add_customer("CUST-A8", "Counter Sale Farmer")
		sync.queue_event(self.conn(ASFSL), "CUST-A8", self.asfsl.customer("CUST-A8")["modified"])
		self.run_jobs()
		local = frappe.db.get_value("Customer", {"customer_name": "Counter Sale Farmer"})
		self.assertTrue(local)
		self.assertIsNone(self.mapping(local, SAI))
		self.assertEqual(self.created_on(self.sai), [])

	def test_rename_in_asfsl_updates_pos_and_sai_name_only(self):
		self.enable()
		self.asfsl.add_customer("CUST-A1", "Ravi", mobile_no=MOBILE)
		sync.queue_event(self.conn(ASFSL), "CUST-A1", self.asfsl.customer("CUST-A1")["modified"])
		self.run_jobs()
		local = self.local_by_mobile()[0].name
		self.asfsl.change_customer("CUST-A1", customer_name="Ravi Kumar", customer_group="Dealer", gstin="27AAAAA0000A1Z5")
		result = sync.reconcile_site(ASFSL, "incremental")
		self.assertEqual(result["updated"], 1)
		self.assertEqual(frappe.db.get_value("Customer", local, "customer_name"), "Ravi Kumar")
		self.run_jobs()
		self.assertEqual(self.sai.customer(self.mapping(local, SAI).remote_customer)["customer_name"], "Ravi Kumar")
		self.assertEqual([w["values"] for w in self.sai.customer_writes], [{"customer_name": "Ravi Kumar"}])
		self.assertNotEqual(frappe.db.get_value("Customer", local, "customer_group"), "Dealer")

	def test_mobile_change_in_erpnext_is_flagged_not_applied(self):
		self.enable(ASFSL)
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		self.import_(ASFSL)
		local = self.local_by_mobile()[0].name
		self.asfsl.change_customer("CUST-A1", mobile_no="9000000001")
		self.assertEqual(sync.reconcile_site(ASFSL, "incremental")["conflicts"], 1)
		self.assertEqual(frappe.db.get_value("Customer", local, "spos_mobile_normalized"), NORM)
		conflict = json.loads(self.mapping(local, ASFSL).conflict)["fields"]["mobile"]
		self.assertEqual((conflict["last"], conflict["pos"], conflict["business"]), (NORM, NORM, "919000000001"))
		self.assertEqual(self.asfsl.customer_writes, [])  # no Contact or customer written
		reviews = sync_api.get_reviews()
		self.assertEqual(reviews["conflicts"][0]["fields"][0]["field"], "mobile")
		sync.resolve_conflict(self.mapping(local, ASFSL).name, "mobile", "acknowledge", MANAGER)
		self.assertIsNone(self.mapping(local, ASFSL).conflict)

	def test_disabled_and_deleted_business_customers_are_flagged_never_deleted(self):
		self.enable(ASFSL)
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		self.asfsl.add_customer("CUST-A2", "Asha Patil", mobile_no="9123456780")
		self.import_(ASFSL)
		ravi, asha = self.local_by_mobile()[0].name, self.local_by_mobile("919123456780")[0].name
		self.asfsl.change_customer("CUST-A1", disabled=1)
		self.asfsl.tables["Customer"] = [c for c in self.asfsl.tables["Customer"] if c["name"] != "CUST-A2"]
		sync.reconcile_site(ASFSL, "full")
		self.assertEqual(self.mapping(ravi, ASFSL).status, "Disabled")
		self.assertEqual(self.mapping(asha, ASFSL).status, "Needs Verification")
		self.assertTrue(frappe.db.exists("Customer", ravi) and frappe.db.exists("Customer", asha))
		# a disabled customer is never replaced by a new one at the counter
		self.assertEqual(cs.ensure_everywhere(ravi, [ASFSL])[0]["state"], "disabled")
		self.assertEqual(self.created_on(self.asfsl), [])

	def test_missed_webhook_is_recovered_by_the_incremental_check(self):
		self.enable()
		frappe.db.set_value(CONN, ASFSL, "customer_sync_watermark", "2026-12-18 09:00:00")
		self.asfsl.add_customer("CUST-A9", "Missed Webhook", mobile_no="9811111111")
		sync.scheduled_incremental()
		self.assertEqual({j[2]["site"] for j in self.jobs}, {ASFSL, SAI})
		self.run_jobs()
		self.assertTrue(frappe.db.exists("Customer", {"customer_name": "Missed Webhook"}))
		self.assertEqual(len(self.created_on(self.sai)), 1)

	def test_incremental_reads_only_changes_and_moves_the_watermark(self):
		self.enable(ASFSL)
		for i in range(5):
			self.asfsl.add_customer(f"OLD-{i}", f"Old {i}", mobile_no=f"98000000{i:02d}", modified=f"2026-11-0{i + 1} 00:00:00.000000")
		frappe.db.set_value(CONN, ASFSL, "customer_sync_watermark", "2026-12-18 09:00:00")
		self.asfsl.add_customer("NEW-1", "New One", mobile_no="9822222222")
		result = sync.reconcile_site(ASFSL, "incremental")
		self.assertEqual(result["imported"], 1)
		self.assertLess(result["scanned"], 6 + 4)  # the old ones are not read
		self.assertFalse(frappe.db.exists("Customer", {"customer_name": "Old 1"}))
		self.assertEqual(str(frappe.db.get_value(CONN, ASFSL, "customer_sync_watermark"))[:19], self.asfsl.customer("NEW-1")["modified"][:19])

	def test_full_check_pages_through_many_customers(self):
		frappe.db.set_single_value("Sanvidhi POS Settings", "sync_page_size", 20)
		for i in range(45):
			self.asfsl.add_customer(f"BULK-{i:03d}", f"Bulk Farmer {i}", mobile_no=f"97{i:08d}")
		result = self.import_(ASFSL)
		self.assertEqual(result["imported"], 45)
		pages = [c for c in self.asfsl.calls if c[0] == "frappe.client.get_list"]
		self.assertGreaterEqual(len(pages), 3)

	def test_historical_customers_are_not_pushed_automatically(self):
		self.enable(since="2026-12-18 12:00:00")  # after the fake's clock
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		sync.queue_event(self.conn(ASFSL), "CUST-A1", self.asfsl.customer("CUST-A1")["modified"])
		self.run_jobs()
		self.assertTrue(self.local_by_mobile())
		self.assertEqual(self.created_on(self.sai), [])


class TestPosToBusinesses(SyncTestCase):
	def test_customer_created_in_pos_reaches_both_businesses_once(self):
		self.enable()
		local = cs.create_local_customer("Neha Kulkarni", "9700000001")["name"]
		self.assertEqual({j[2]["site"] for j in self.jobs}, {ASFSL, SAI})
		self.run_jobs()
		for fake, site in ((self.asfsl, ASFSL), (self.sai, SAI)):
			created = self.created_on(fake)
			self.assertEqual(len(created), 1)
			self.assertEqual(created[0]["customer_pos_id"], cs.marker(local, site))
			self.assertEqual(self.mapping(local, site).status, "Linked")
		sync.process_due()
		self.run_jobs()
		self.assertEqual(len(self.created_on(self.asfsl)) + len(self.created_on(self.sai)), 2)

	def test_nothing_is_pushed_while_automatic_sync_is_off(self):
		cs.create_local_customer("Neha Kulkarni", "9700000001")
		self.assertEqual(self.jobs, [])
		self.enable(ASFSL)  # one business alone exchanges nothing with a business that is off
		cs.create_local_customer("Asha Patil", "9700000002")
		self.assertEqual({j[2]["site"] for j in self.jobs}, {ASFSL})

	def test_existing_business_customer_is_linked_not_duplicated(self):
		self.enable()
		self.sai.add_customer("CUST-S5", "Neha Kulkarni", mobile_no="+91 97000 00001")
		local = cs.create_local_customer("Neha Kulkarni", "9700000001")["name"]
		self.run_jobs()
		self.assertEqual(self.mapping(local, SAI).remote_customer, "CUST-S5")
		self.assertEqual(self.created_on(self.sai), [])

	def test_rename_in_pos_is_sent_and_only_the_name(self):
		self.enable()
		local = cs.create_local_customer("Neha K", "9700000001")["name"]
		self.run_jobs()
		doc = frappe.get_doc("Customer", local)
		doc.customer_name = "Neha Kulkarni"
		doc.save(ignore_permissions=True)
		self.run_jobs()
		for fake in (self.asfsl, self.sai):
			self.assertEqual([w["values"] for w in fake.customer_writes], [{"customer_name": "Neha Kulkarni"}])
			self.assertEqual(self.created_on(fake)[0]["customer_name"], "Neha Kulkarni")

	def test_both_sides_renamed_is_a_conflict_with_before_and_after(self):
		self.enable()
		local = cs.create_local_customer("Neha K", "9700000001")["name"]
		self.run_jobs()
		remote = self.mapping(local, SAI).remote_customer
		self.sai.change_customer(remote, customer_name="Neha Kulkarni (SAI)")
		frappe.db.set_value("Customer", local, "customer_name", "Neha Kulkarni")  # renamed in the POS meanwhile, not yet sent
		self.assertEqual(sync.reconcile_site(SAI, "incremental")["conflicts"], 1)
		self.assertEqual(frappe.db.get_value("Customer", local, "customer_name"), "Neha Kulkarni")  # nothing overwritten
		self.assertEqual(self.sai.customer(remote)["customer_name"], "Neha Kulkarni (SAI)")
		entry = json.loads(self.mapping(local, SAI).conflict)["fields"]["customer_name"]
		self.assertEqual((entry["last"], entry["pos"], entry["business"]), ("Neha K", "Neha Kulkarni", "Neha Kulkarni (SAI)"))
		sync.resolve_conflict(self.mapping(local, SAI).name, "customer_name", "pos", MANAGER)
		self.assertEqual(self.sai.customer(remote)["customer_name"], "Neha Kulkarni")
		self.assertIsNone(self.mapping(local, SAI).conflict)

	def test_conflict_settled_with_the_business_value(self):
		self.enable()
		local = cs.create_local_customer("Neha K", "9700000001")["name"]
		self.run_jobs()
		remote = self.mapping(local, SAI).remote_customer
		self.sai.change_customer(remote, customer_name="Neha Kulkarni")
		frappe.db.set_value("Customer", local, "customer_name", "N. Kulkarni")
		sync.reconcile_site(SAI, "incremental")
		sync.resolve_conflict(self.mapping(local, SAI).name, "customer_name", "business", MANAGER)
		self.assertEqual(frappe.db.get_value("Customer", local, "customer_name"), "Neha Kulkarni")
		self.run_jobs()
		self.assertEqual(self.created_on(self.asfsl)[0]["customer_name"], "Neha Kulkarni")


class TestReliability(SyncTestCase):
	def test_sai_unavailable_keeps_asfsl_and_retries_only_sai(self):
		self.enable()
		self.sai.down = True
		local = cs.create_local_customer("Neha Kulkarni", "9700000001")["name"]
		self.run_jobs()
		self.assertEqual(self.mapping(local, ASFSL).status, "Linked")
		m = self.mapping(local, SAI)
		self.assertEqual(m.status, "Unavailable")
		self.assertTrue(m.next_retry_on)
		self.sai.down = False
		asfsl_calls = len(self.asfsl.calls)
		frappe.db.set_value(MAPPING, m.name, "next_retry_on", "2026-01-01 00:00:00")
		sync.process_due()
		self.assertEqual([j[2]["site"] for j in self.jobs], [SAI])
		self.run_jobs()
		self.assertEqual(self.mapping(local, SAI).status, "Linked")
		self.assertEqual(len(self.asfsl.calls), asfsl_calls)  # ASFSL not asked again
		self.assertEqual(len(self.created_on(self.asfsl)), 1)

	def test_permission_denied_is_no_permission(self):
		self.enable()
		self.sai.denied_doctypes.add("Customer")
		local = cs.create_local_customer("Neha Kulkarni", "9700000001")["name"]
		self.run_jobs()
		self.assertEqual(self.mapping(local, SAI).status, "No Permission")
		self.assertEqual(self.mapping(local, ASFSL).status, "Linked")

	def test_timeout_after_create_is_resolved_by_the_marker_without_a_duplicate(self):
		self.enable(SAI)
		self.sai.fail("frappe.client.insert", "timeout_after")
		local = cs.create_local_customer("Neha Kulkarni", "9700000001")["name"]
		self.run_jobs()
		m = self.mapping(local, SAI)
		self.assertEqual(m.status, "Outcome Unknown")
		self.assertEqual(len(self.created_on(self.sai)), 1)  # it was created, the answer was lost
		frappe.db.set_value(MAPPING, m.name, "next_retry_on", "2026-01-01 00:00:00")
		sync.process_due()
		self.run_jobs()
		self.assertEqual(self.mapping(local, SAI).status, "Linked")
		self.assertEqual(len(self.created_on(self.sai)), 1)
		self.assertEqual(self.mapping(local, SAI).remote_customer, self.created_on(self.sai)[0]["name"])

	def test_timeout_before_create_retries_and_creates_once(self):
		self.enable(SAI)
		self.sai.fail("frappe.client.insert", "timeout")
		local = cs.create_local_customer("Neha Kulkarni", "9700000001")["name"]
		self.run_jobs()
		self.assertEqual(self.created_on(self.sai), [])
		frappe.db.set_value(MAPPING, self.mapping(local, SAI).name, "next_retry_on", "2026-01-01 00:00:00")
		sync.process_due()
		self.run_jobs()
		self.assertEqual(len(self.created_on(self.sai)), 1)

	def test_retries_are_bounded_then_wait_for_a_manager(self):
		self.enable(SAI)
		frappe.db.set_value(CONN, SAI, "max_retry_attempts", 2)
		self.sai.down = True
		local = cs.create_local_customer("Neha Kulkarni", "9700000001")["name"]
		for _ in range(3):
			frappe.db.set_value(MAPPING, self.mapping(local, SAI).name, "next_retry_on", "2026-01-01 00:00:00")
			sync.process_due()
			self.run_jobs()
		m = self.mapping(local, SAI)
		self.assertEqual(m.status, "Failed")
		self.assertIsNone(m.next_retry_on)
		sync.process_due()
		self.assertEqual(self.jobs, [])  # exhausted: nothing scheduled, ever (an empty retry time is not "due")
		self.sai.down = False
		self.assertGreaterEqual(sync.retry_failed(SAI), 1)
		self.run_jobs()
		self.assertEqual(self.mapping(local, SAI).status, "Linked")

	def test_concurrent_set_up_waits_for_the_other_counter(self):
		from sanvidhi_pos.utils.locks import transaction_guard

		self.enable(SAI)
		local = cs.create_local_customer("Neha Kulkarni", "9700000001")["name"]
		with transaction_guard(f"customer:{local}"):
			self.assertEqual(sync.push_customer(local, SAI), "busy")
		self.assertEqual(self.created_on(self.sai), [])
		self.run_jobs()
		self.assertEqual(sync.push_customer(local, SAI), "unchanged")
		self.assertEqual(len(self.created_on(self.sai)), 1)

	def test_event_failures_back_off_then_go_dead_and_can_be_retried(self):
		self.enable(ASFSL)
		frappe.db.set_value(CONN, ASFSL, "max_retry_attempts", 2)
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		event = sync.queue_event(self.conn(ASFSL), "CUST-A1", self.asfsl.customer("CUST-A1")["modified"])
		self.asfsl.down = True
		self.assertEqual(self.run_jobs()[0][2], "Failed")
		self.assertTrue(frappe.db.get_value(EVENT, event, "next_retry_on"))
		self.assertEqual(sync.process_event(event), "Dead")
		self.asfsl.down = False
		sync.retry_failed(ASFSL)
		self.run_jobs()
		self.assertEqual(frappe.db.get_value(EVENT, event, "status"), "Done")

	def test_the_same_change_is_processed_once(self):
		self.enable(ASFSL)
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		modified = self.asfsl.customer("CUST-A1")["modified"]
		self.assertTrue(sync.queue_event(self.conn(ASFSL), "CUST-A1", modified))
		self.assertIsNone(sync.queue_event(self.conn(ASFSL), "CUST-A1", modified))
		self.assertEqual(frappe.db.count(EVENT, {"remote_customer": "CUST-A1"}), 1)


class TestWebhook(SyncTestCase):
	SECRET = "whsec-test-0123456789"

	def setUp(self):
		super().setUp()
		self.enable()
		from frappe.utils.password import set_encrypted_password

		set_encrypted_password(CONN, ASFSL, self.SECRET, "webhook_secret")
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		frappe.set_user("Guest")

	def call(self, body: dict | bytes, secret=None, signature=None):
		raw = body if isinstance(body, bytes) else json.dumps(body).encode()
		sig = signature if signature is not None else webhook.sign(secret or self.SECRET, raw)
		frappe.local.request = Request(EnvironBuilder(method="POST", data=raw, headers={webhook.SIGNATURE_HEADER: sig,
			"Content-Type": "application/json"}).get_environ())
		frappe.local.response = frappe._dict()
		frappe.local.request_ip = "203.0.113.10"
		self.addCleanup(setattr, frappe.local, "request", None)
		self.addCleanup(setattr, frappe.local, "request_ip", None)
		result = sync_api.customer_webhook()
		return result, frappe.local.response.get("http_status_code", 200)

	def body(self, **kw):
		return {"site": ASFSL, "customer": "CUST-A1", "modified": self.asfsl.customer("CUST-A1")["modified"],
			"sent_at": str(frappe.utils.now_datetime()), "id": frappe.generate_hash(length=10), **kw}

	def test_a_signed_fresh_call_queues_the_customer(self):
		result, status = self.call(self.body())
		self.assertEqual((status, result["ok"], result["queued"]), (200, True, True))
		frappe.set_user("Administrator")
		self.run_jobs()
		self.assertTrue(self.local_by_mobile())

	def test_refusals(self):
		stale = str(frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-30))
		cases = {
			"wrong secret": (self.body(), {"secret": "not-the-secret"}),
			"no signature": (self.body(), {"signature": ""}),
			"unknown business": (self.body(site="NOPE"), {}),
			"stale": (self.body(sent_at=stale), {}),
			"future": (self.body(sent_at=str(frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=30))), {}),
			"not json": (b"{oops", {}),
			"too large": (self.body(pad="x" * 5000), {}),
		}
		before = set(frappe.get_all(EVENT, pluck="name"))  # the site may already hold events from real imports
		for label, (body, kw) in cases.items():
			with self.subTest(label):
				result, status = self.call(body, **kw)
				self.assertEqual((status, result), (403, {"ok": False}))
		self.assertEqual(set(frappe.get_all(EVENT, pluck="name")) - before, set())  # no refused call recorded an event
		self.assertEqual(self.jobs, [])  # nor queued anything

	def test_a_replayed_call_is_refused(self):
		body = self.body()
		self.assertEqual(self.call(body)[1], 200)
		self.assertEqual(self.call(body)[1], 403)

	def test_business_without_automatic_sync_is_refused(self):
		frappe.db.set_value(CONN, ASFSL, "auto_customer_sync", 0)
		self.assertEqual(self.call(self.body())[1], 403)


class TestPermissions(SyncTestCase):
	def test_manager_only_endpoints(self):
		calls = [
			(sync_api.get_overview, {}), (sync_api.get_customers, {}), (sync_api.get_reviews, {}), (sync_api.get_runs, {}),
			(sync_api.get_history, {"customer": self.customer}), (sync_api.sync_customers, {}), (sync_api.retry_failed, {}),
			(sync_api.bulk_push, {"site_connection": SAI, "confirm": SAI}), (sync_api.sync_selected, {"customers": [self.customer]}),
			(sync_api.verify_mapping, {"customer": self.customer, "site_connection": SAI}),
			(sync_api.resolve_review, {"event": "x", "choice": "__ignore__"}), (sync_api.resolve_conflict, {"mapping": "x", "field": "mobile", "choice": "acknowledge"}),
		]
		for user in (CASHIER, "Guest"):
			frappe.set_user(user)
			for fn, kwargs in calls:
				with self.subTest(user=user, fn=fn.__name__), self.assertRaises(frappe.PermissionError):
					fn(**kwargs)
		frappe.set_user(MANAGER)
		self.assertIn("customers", sync_api.get_overview())

	def test_cashier_cannot_read_mappings(self):
		frappe.set_user(CASHIER)
		self.assertFalse(frappe.has_permission(MAPPING, "read"))

	def test_cashier_responses_carry_no_business_ids_after_a_sync(self):
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		self.import_(ASFSL)
		local = self.local_by_mobile()[0].name
		frappe.set_user(CASHIER)
		text = json.dumps(customers_api.find_customers("Ravi", pos_profile=self.profile.name), default=str)
		self.assertNotIn("CUST-A1", text)
		self.assertNotIn("CUST-A1", json.dumps(customers_api.get_customer_sites(local, pos_profile=self.profile.name), default=str))

	def test_dashboard_lists_masked_mobiles(self):
		surname = unused_name_word()  # "Ravi" alone would also list the site's real customers
		cs.create_local_customer(f"Ravi {surname}", MOBILE)
		frappe.set_user(MANAGER)
		rows = sync_api.get_customers(query=surname)["rows"]
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["mobile"], "…3210")
		self.assertNotIn("98765", frappe.as_json(rows))  # serialised as the API response is, dates included

	def only_customers(self, *names):
		"""Bulk sync reads every customer of the site; the development site holds thousands of real ones. Let it see
		only this test's customers, so nothing real is queued. Everything else bulk sync does still runs."""
		real = frappe.get_all

		def scoped(doctype, *args, **kwargs):
			if doctype == "Customer":
				kwargs["filters"] = {**(kwargs.get("filters") or {}), "name": ["in", list(names)]}
			return real(doctype, *args, **kwargs)

		return patch.object(sync.frappe, "get_all", side_effect=scoped)

	def test_bulk_push_needs_the_typed_code_and_is_separate(self):
		ravi = cs.create_local_customer("Ravi Kumar", MOBILE)["name"]
		frappe.set_user(MANAGER)
		with self.assertRaises(frappe.ValidationError):
			sync_api.bulk_push(SAI, confirm="yes")
		self.assertEqual(self.jobs, [])  # refused: nothing queued
		code = frappe.db.get_value(CONN, SAI, "site_code")
		with self.only_customers(ravi, self.customer):
			result = sync_api.bulk_push(SAI, confirm=code)
		self.assertEqual((result["queued"], result["skipped"]), (1, 1))  # Ravi queued; the customer without a mobile skipped
		self.assertEqual([j[2]["customer"] for j in self.jobs], [ravi])
		self.assertEqual(frappe.db.get_value(RUN, result["run"], ["status", "mapped"]), ("Completed", 1))  # recorded for the audit
		frappe.set_user("Administrator")
		self.run_jobs()
		created = self.created_on(self.sai)
		self.assertEqual(len(created), result["queued"])  # every queued customer once, no more
		self.assertIn("Ravi Kumar", [c["customer_name"] for c in created])
		self.assertNotIn(self.customer, [c["customer_name"] for c in created])  # no mobile number: never pushed
		self.assertEqual(self.created_on(self.asfsl), [])


class TestCheckoutAndWalkIn(SyncTestCase):
	def test_synced_link_is_still_read_at_checkout(self):
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		self.import_(ASFSL)
		local = self.local_by_mobile()[0].name
		self.assertEqual(cs.ensure_everywhere(local, [ASFSL])[0]["state"], "linked")
		self.asfsl.down = True
		self.assertEqual(cs.ensure_everywhere(local, [ASFSL])[0]["state"], "unavailable")  # not treated as ready
		self.assertEqual(self.mapping(local, ASFSL).status, "Linked")  # history kept

	def test_pending_mapping_is_not_ready_for_an_invoice(self):
		local = cs.create_local_customer("Ravi Kumar", MOBILE)["name"]
		cs._save_mapping(local, SAI, status="Pending")
		from sanvidhi_pos.utils.exceptions import CustomerMappingRequired

		with self.assertRaises(CustomerMappingRequired):
			cs.resolve_remote_customer(local, frappe.get_doc(CONN, SAI))

	def test_sync_never_creates_a_walk_in_customer(self):
		self.enable()
		frappe.db.set_value(CONN, SAI, "walk_in_customer", "Walk-in Missing")
		cs.create_local_customer("Ravi Kumar", MOBILE)
		self.run_jobs()
		sync.reconcile_site(ASFSL, "full")
		self.assertFalse([c for c in self.sai.tables["Customer"] if c["name"].startswith("Walk-in") and c["name"] != "Walk-in SAI"])
		self.assertEqual(cs.check_walk_in(SAI)["state"], "not_configured")


class TestImportRuns(SyncTestCase):
	"""A run is never left "Running" without a job: a second Sync Customers while one runs reports the running one,
	and runs whose job was dropped or died are closed."""

	def setUp(self):
		super().setUp()
		self.active: set[str] = set()  # job ids the fake queue reports as queued or running
		p = patch.object(sync, "_job_active", side_effect=lambda job_id: job_id in self.active)
		p.start()
		self.addCleanup(p.stop)

	def running(self, site=ASFSL):
		return frappe.get_all(RUN, filters={"site_connection": site, "status": "Running"}, pluck="name")

	def age(self, run, minutes=10):
		frappe.db.set_value(RUN, run, "started_on", frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-minutes), update_modified=False)

	def call_api(self, **kwargs):
		frappe.set_user(MANAGER)
		frappe.local.request_ip = f"198.51.100.{random.randint(1, 254)}"
		self.addCleanup(setattr, frappe.local, "request_ip", None)
		try:
			return sync_api.sync_customers(**kwargs)
		finally:
			frappe.set_user("Administrator")

	def test_normal_run_completes(self):
		self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
		started = sync.start_import(ASFSL, "Administrator")
		self.assertTrue(started["started"])
		self.assertEqual([j[1] for j in self.jobs], ["spos-cust-reconcile::" + ASFSL])
		self.run_jobs()
		self.assertEqual(frappe.db.get_value(RUN, started["run"], ["status", "imported"]), ("Completed", 1))
		self.assertEqual(self.running(), [])

	def test_second_import_while_one_runs_reports_the_running_one(self):
		first = self.call_api(site_connection=ASFSL)
		self.assertEqual(len(first["runs"]), 1)
		self.active.add("spos-cust-reconcile::" + ASFSL)  # the job is queued
		second = self.call_api(site_connection=ASFSL)
		self.assertEqual((second["runs"], second["already_running"]), ([], [{"site": ASFSL, "run": first["runs"][0]}]))
		self.assertEqual(self.running(), first["runs"])  # no second "Running" run without a job
		self.assertEqual(len(self.jobs), 1)
		# The first finishes; the next click starts a new run.
		self.active.clear()
		self.run_jobs()
		self.assertEqual(frappe.db.get_value(RUN, first["runs"][0], "status"), "Completed")
		third = self.call_api(site_connection=ASFSL)
		self.assertEqual(len(third["runs"]), 1)
		self.assertNotEqual(third["runs"], first["runs"])

	def test_import_while_a_scheduled_reconcile_runs_is_not_started(self):
		self.active.add("spos-cust-reconcile::" + ASFSL)  # a scheduled reconcile, which makes its own run when it starts
		result = sync.start_import(ASFSL, "Administrator")
		self.assertEqual((result["started"], result["run"]), (False, None))
		self.assertEqual((self.running(), self.jobs), ([], []))

	def test_other_businesses_are_not_held_up(self):
		self.active.add("spos-cust-reconcile::" + ASFSL)
		# Only the two test businesses, not the development site's real connections.
		with patch.object(sync_api, "_sites", return_value=[frappe._dict(name=ASFSL), frappe._dict(name=SAI)]):
			result = self.call_api()
		self.assertEqual([a["site"] for a in result["already_running"]], [ASFSL])
		self.assertEqual(len(result["runs"]), 1)
		self.assertEqual(self.running(SAI), result["runs"])

	def test_failed_run_is_finished_and_the_next_starts(self):
		self.asfsl.down = True
		started = sync.start_import(ASFSL, "Administrator")
		self.run_jobs()
		self.assertEqual(frappe.db.get_value(RUN, started["run"], "status"), "Failed")
		self.asfsl.down = False
		self.assertTrue(sync.start_import(ASFSL, "Administrator")["started"])

	def test_unexpected_error_still_finishes_the_run(self):
		started = sync.start_import(ASFSL, "Administrator")
		with patch.object(sync, "process_remote", side_effect=ZeroDivisionError("boom")), patch.object(sync, "_flag_missing", side_effect=KeyError("x")):
			self.asfsl.add_customer("CUST-A1", "Ravi Kumar", mobile_no=MOBILE)
			with self.assertRaises(KeyError):
				self.run_jobs()
		status, message = frappe.db.get_value(RUN, started["run"], ["status", "message"])
		self.assertEqual(status, "Failed")
		self.assertIn("unexpected error", message)

	def test_interrupted_run_is_closed_after_the_grace_period(self):
		started = sync.start_import(ASFSL, "Administrator")
		self.jobs.clear()  # the worker died: the job is gone, the run still says Running
		# Scoped to the test business: the development site may hold runs of its own real businesses.
		self.assertEqual(sync.close_stale_runs(ASFSL), 0)  # too recent: its job may not have started yet
		self.age(started["run"])
		self.active.add("spos-cust-reconcile::" + ASFSL)
		self.assertEqual(sync.close_stale_runs(ASFSL), 0)  # a job for the business is still there: left alone
		self.active.clear()
		self.assertEqual(sync.close_stale_runs(ASFSL), 1)
		status, message, counts = frappe.db.get_value(RUN, started["run"], ["status", "message", "scanned"])
		self.assertEqual(status, "Failed")
		self.assertIn("Interrupted", message)
		self.assertTrue(frappe.db.exists("Sanvidhi Operation Log", {"site_connection": ASFSL, "message": ["like", f"{started['run']}: closed%"]}))

	def test_dropped_run_from_before_the_fix_is_cleaned_up_on_the_next_click(self):
		orphan = sync._start_run(ASFSL, "Import", "Administrator")  # as the old code left it: a run with no job
		self.age(orphan)
		result = sync.start_import(ASFSL, "Administrator")
		self.assertTrue(result["started"])
		self.assertEqual(frappe.db.get_value(RUN, orphan, "status"), "Failed")
		self.assertEqual(self.running(), [result["run"]])

	def test_process_due_closes_stale_runs(self):
		orphan = sync._start_run(SAI, "Import", "Administrator")
		self.age(orphan)
		sync.process_due()
		self.assertEqual(frappe.db.get_value(RUN, orphan, "status"), "Failed")

	def test_queue_unreachable_counts_as_busy(self):
		from frappe.utils import background_jobs

		with patch.object(background_jobs, "is_job_enqueued", side_effect=ConnectionError("redis down")):
			self.assertTrue(REAL_JOB_ACTIVE("spos-cust-reconcile::" + ASFSL))
		with patch.object(background_jobs, "is_job_enqueued", return_value=False):
			self.assertFalse(REAL_JOB_ACTIVE("spos-cust-reconcile::" + ASFSL))
