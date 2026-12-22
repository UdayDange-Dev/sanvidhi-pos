# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Smart customer management: one customer selected once, found or created on each business in the cart.

Every remote site is a fake (tests/fake_site.py); nothing here reaches a real ERPNext site."""

import json
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from sanvidhi_pos.api import customers as customers_api
from sanvidhi_pos.services import checkout_service, customer_service
from sanvidhi_pos.services.customer_service import CustomerBusyError, _claim, _save_mapping
from sanvidhi_pos.tests.utils import (ASFSL, CASHIER, MANAGER, OTHER_CASHIER, PROFILE, SAI, SanvidhiTestCase, make_profile,
	unused_mobile, unused_name_word)
from sanvidhi_pos.utils.exceptions import CustomerMappingRequired, MappingExistsError, SanvidhiPOSError
from sanvidhi_pos.utils import selection_token
from sanvidhi_pos.utils.locks import transaction_guard
from sanvidhi_pos.utils.selection_token import InvalidSelectionError
from sanvidhi_pos.utils.phone import digits_query, mask, names_compatible, normalize_mobile, search_pattern

MAPPING = "Sanvidhi Customer Mapping"
MOBILE = "9876543210"
NORM = "919876543210"


class TestPhone(UnitTestCase):
	def test_indian_numbers_normalise_the_same(self):
		for value in ("9876543210", "+91 98765 43210", "+919876543210", "919876543210", "09876543210", "098765-43210",
				"(+91) 98765.43210", "0091 98765 43210", " 98765 43210 "):
			with self.subTest(value=value):
				self.assertEqual(normalize_mobile(value), NORM)

	def test_international_needs_its_code(self):
		self.assertEqual(normalize_mobile("+44 7700 900123"), "447700900123")
		self.assertEqual(normalize_mobile("0044 7700 900123"), "447700900123")
		self.assertIsNone(normalize_mobile("20 7946 0958"))  # no code, and not an Indian mobile

	def test_invalid_numbers_never_match(self):
		for value in (None, "", "12345", "5876543210", "98765432101234567", "+91 12345 67890", "98765abc10", "022 2345 6789"):
			with self.subTest(value=value):
				self.assertIsNone(normalize_mobile(value))

	def test_search_helpers(self):
		self.assertEqual(search_pattern(NORM), "%9%8%7%6%5%4%3%2%1%0%")
		self.assertEqual(digits_query("98765"), "98765")
		self.assertIsNone(digits_query("987"))
		self.assertIsNone(digits_query("Ravi 98765"))
		self.assertEqual(mask(NORM), "…3210")
		self.assertNotIn("98765", mask(NORM))

	def test_names(self):
		self.assertTrue(names_compatible("Ravi Kumar", "ravi  kumar"))
		self.assertTrue(names_compatible("Ravi", "Ravi Kumar"))
		self.assertTrue(names_compatible("R. Kumar", "R Kumar"))
		self.assertFalse(names_compatible("Ravi Kumar", "Suresh Kumar"))
		self.assertFalse(names_compatible("Kumar", "Ravi Kumar"))  # another first name
		self.assertFalse(names_compatible("", "Ravi"))


class CustomerTestCase(SanvidhiTestCase):
	def local(self, name="Ravi Kumar", mobile=MOBILE, address=None):
		return customer_service.create_local_customer(name, mobile, address=address)["name"]

	def ensure(self, customer, sites=(ASFSL, SAI)):
		return {r["site_connection"]: r for r in customer_service.ensure_everywhere(customer, list(sites))}

	def states(self, customer, sites=(ASFSL, SAI)):
		rows = self.ensure(customer, sites)
		return tuple(rows[s]["state"] for s in sites)

	def mapping(self, customer, site):
		return frappe.db.get_value(MAPPING, {"customer": customer, "site_connection": site},
			["status", "remote_customer", "attempts", "mapping_source", "last_error"], as_dict=True)

	def find(self, query, sites=(ASFSL, SAI)):
		return customer_service.find_customers(query, list(sites))

	def site_states(self, result):
		return {s["site_connection"]: s["state"] for s in result["sites"]}


class TestLocalCustomer(CustomerTestCase):
	def test_mobile_required_and_validated(self):
		with self.assertRaises(SanvidhiPOSError):
			customer_service.create_local_customer("No Number", None)
		with self.assertRaises(SanvidhiPOSError):
			customer_service.create_local_customer("Bad Number", "12345")
		with self.assertRaises(SanvidhiPOSError):
			customer_service.create_local_customer("", MOBILE)

	def test_address_is_kept_locally(self):
		name = self.local(address="12 Market Road\nPune")
		self.assertEqual(frappe.db.get_value("Customer", name, "spos_address"), "12 Market Road\nPune")

	def test_same_mobile_reuses_or_refuses(self):
		first = self.local()
		again = customer_service.create_local_customer("ravi kumar", "+91 98765-43210")
		self.assertTrue(again["existing"])
		self.assertEqual(again["name"], first)
		with self.assertRaises(SanvidhiPOSError):
			customer_service.create_local_customer("Suresh Patil", "09876543210")
		self.assertFalse(frappe.db.exists("Customer", {"customer_name": "Suresh Patil"}))


class TestSearch(CustomerTestCase):
	def test_found_on_one_business_only(self):
		self.asfsl.add_customer("A-RAVI", "Ravi Kumar", mobile_no="98765 43210")
		r = self.find(MOBILE)
		self.assertEqual(len(r["results"]), 1)
		hit = r["results"][0]
		self.assertIsNone(hit["customer"])
		self.assertEqual(self.site_states(hit), {ASFSL: "found", SAI: "missing"})
		self.assertEqual(hit["sources"], [{"site_connection": ASFSL, "remote_customer": "A-RAVI"}])

		self.asfsl.tables["Customer"] = [c for c in self.asfsl.tables["Customer"] if c["name"] != "A-RAVI"]
		self.sai.add_customer("S-RAVI", "Ravi Kumar", mobile_no="+919876543210")
		hit = self.find(MOBILE)["results"][0]
		self.assertEqual(self.site_states(hit), {ASFSL: "missing", SAI: "found"})

	def test_both_businesses_one_result(self):
		self.asfsl.add_customer("A-RAVI", "Ravi Kumar", mobile_no="098765-43210")
		self.sai.add_customer("S-RAVI", "RAVI KUMAR", mobile_no="+91 98765 43210")
		r = self.find("+91 98765 43210")
		self.assertEqual(len(r["results"]), 1)
		self.assertEqual(self.site_states(r["results"][0]), {ASFSL: "found", SAI: "found"})
		self.assertEqual(len(r["results"][0]["sources"]), 2)

	def test_formats_and_partial_digits(self):
		mobile = unused_mobile()  # real customers on this site may share any fixed number's digits
		self.asfsl.add_customer("A-RAVI", "Ravi Kumar", mobile_no=f"(+91) {mobile[:5]}.{mobile[5:]}")
		for q in (mobile, f"+91 {mobile[:5]} {mobile[5:]}", f"0{mobile}", f"91{mobile}", mobile[:5]):
			with self.subTest(q=q):
				self.assertEqual([x["customer_name"] for x in self.find(q)["results"]], ["Ravi Kumar"])

	def test_local_and_linked_customer_is_one_result(self):
		surname = unused_name_word()
		customer = self.local(name=f"Ravi {surname}")
		self.ensure(customer)
		for q in (surname, MOBILE):
			with self.subTest(q=q):
				r = self.find(q)
				self.assertEqual(len(r["results"]), 1, r)
				self.assertEqual(r["results"][0]["customer"], customer)
				self.assertEqual(self.site_states(r["results"][0]), {ASFSL: "linked", SAI: "linked"})

	def test_local_customer_owns_a_matching_number(self):
		customer = self.local()
		self.sai.add_customer("S-RAVI", "Ravi Kumar", mobile_no="+919876543210")
		hit = self.find(MOBILE)["results"]
		self.assertEqual(len(hit), 1)
		self.assertEqual(hit[0]["customer"], customer)
		self.assertEqual(self.site_states(hit[0]), {ASFSL: "missing", SAI: "found"})

	def test_not_found(self):
		r = self.find("9123456789")
		self.assertEqual(r["results"], [])
		self.assertEqual({s["status"] for s in r["sites"]}, {"ok"})
		self.assertEqual(self.find("R")["results"], [])  # too short: nothing is asked

	def test_by_name(self):
		surname = unused_name_word()
		self.asfsl.add_customer("A-SUNITA", f"Sunita {surname}", mobile_no="9988776655")
		self.assertEqual([x["customer_name"] for x in self.find(surname.lower())["results"]], [f"Sunita {surname}"])  # any case

	def test_same_name_without_mobile_is_never_grouped(self):
		self.asfsl.add_customer("A-ANIL", "Anil Joshi")
		self.sai.add_customer("S-ANIL", "Anil Joshi")
		r = self.find("Anil Joshi")
		self.assertEqual(len(r["results"]), 2)

	def test_same_number_different_names_stay_apart(self):
		self.asfsl.add_customer("A-1", "Ravi Kumar", mobile_no=MOBILE)
		self.asfsl.add_customer("A-2", "Suresh Patil", mobile_no=MOBILE)
		names = sorted(x["customer_name"] for x in self.find(MOBILE)["results"])
		self.assertEqual(names, ["Ravi Kumar", "Suresh Patil"])

	def test_unavailable_business_is_reported(self):
		self.asfsl.add_customer("A-RAVI", "Ravi Kumar", mobile_no=MOBILE)
		self.sai.down = True
		r = self.find(MOBILE)
		self.assertEqual(len(r["results"]), 1)
		status = {s["site_connection"]: s["status"] for s in r["sites"]}
		self.assertEqual(status, {ASFSL: "ok", SAI: "unavailable"})
		self.assertEqual(self.site_states(r["results"][0])[SAI], "unknown")

	def test_select_a_customer_found_only_on_a_business(self):
		self.asfsl.add_customer("A-RAVI", "Ravi Kumar", mobile_no="+91 98765 43210")
		hit = self.find(MOBILE)["results"][0]
		local = customer_service.select_remote(hit["sources"], {ASFSL, SAI})
		self.assertEqual(normalize_mobile(frappe.db.get_value("Customer", local["name"], "mobile_no")), NORM)
		self.assertEqual(self.mapping(local["name"], ASFSL).remote_customer, "A-RAVI")
		self.assertIsNone(self.mapping(local["name"], SAI))  # set up only when a cart needs it
		# Selecting it again reuses the same local customer.
		self.assertEqual(customer_service.select_remote(hit["sources"], {ASFSL, SAI})["name"], local["name"])
		with self.assertRaises(frappe.PermissionError):
			customer_service.select_remote(hit["sources"], {SAI})


class TestCreation(CustomerTestCase):
	def test_created_on_both_with_the_connection_defaults(self):
		customer = self.local(address="Not for the businesses")
		self.assertEqual(self.states(customer), ("created", "created"))
		for site, conn in ((self.asfsl, self.conn_asfsl), (self.sai, self.conn_sai)):
			made = site.created_customers()
			self.assertEqual(len(made), 1)
			self.assertEqual((made[0]["customer_name"], made[0]["customer_type"], made[0]["customer_group"], made[0]["territory"]),
				("Ravi Kumar", "Individual", conn.customer_group, conn.territory))
			self.assertEqual(normalize_mobile(made[0]["mobile_no"]), NORM)
			self.assertIsNone(made[0]["address"])  # the address stays on this site
		m = self.mapping(customer, SAI)
		self.assertEqual((m.status, m.mapping_source), ("Linked", "Created by POS"))

	def test_existing_on_one_reused_and_created_on_the_other(self):
		self.asfsl.add_customer("A-RAVI", "Ravi Kumar", mobile_no="+91 98765 43210")
		customer = self.local()
		self.assertEqual(self.states(customer), ("linked", "created"))
		self.assertEqual(self.mapping(customer, ASFSL).remote_customer, "A-RAVI")
		self.assertEqual(self.asfsl.created_customers(), [])

		self.sai.add_customer("S-SUNITA", "Sunita Deshmukh", mobile_no="9988776655")
		other = self.local("Sunita Deshmukh", "9988776655")
		self.assertEqual(self.states(other), ("created", "linked"))

	def test_repeating_does_nothing_new(self):
		customer = self.local()
		self.states(customer)
		self.assertEqual(self.states(customer), ("linked", "linked"))
		self.assertEqual((len(self.asfsl.created_customers()), len(self.sai.created_customers())), (1, 1))

	def test_missing_group_or_territory_is_not_configured(self):
		frappe.db.set_value("Sanvidhi Site Connection", SAI, "customer_group", None)
		customer = self.local()
		row = self.ensure(customer)[SAI]
		self.assertEqual(row["state"], "not_configured")
		self.assertIn("customer group and territory", row["message"])
		self.assertEqual(self.sai.created_customers(), [])
		self.assertIsNone(self.mapping(customer, SAI))
		frappe.db.set_value("Sanvidhi Site Connection", SAI, {"customer_group": "Individual", "territory": None})
		self.assertEqual(self.ensure(customer)[SAI]["state"], "not_configured")

	def test_permission_refused(self):
		self.sai.denied_doctypes.add("Customer")
		customer = self.local()
		row = self.ensure(customer)[SAI]
		self.assertEqual((self.ensure(customer)[ASFSL]["state"], row["state"]), ("linked", "denied"))
		self.assertIn("read access to Customer", row["message"])
		self.assertEqual(self.sai.created_customers(), [])

	def test_rejected_create_fails_and_is_retried(self):
		customer = self.local()
		self.sai.fail("frappe.client.insert", "error417")
		self.assertEqual(self.states(customer), ("created", "failed"))
		self.assertEqual(self.mapping(customer, SAI).status, "Failed")
		self.assertEqual(self.states(customer), ("linked", "created"))
		self.assertEqual(len(self.sai.created_customers()), 1)

	def test_timeout_before_the_change(self):
		customer = self.local()
		self.sai.fail("frappe.client.insert", "timeout")
		self.assertEqual(self.states(customer)[1], "unknown")
		self.assertEqual(self.mapping(customer, SAI).status, "Outcome Unknown")
		self.assertEqual(self.states(customer)[1], "created")  # searched, nothing there, created once
		self.assertEqual(len(self.sai.created_customers()), 1)

	def test_timeout_after_the_change_is_found_not_duplicated(self):
		customer = self.local()
		self.sai.fail("frappe.client.insert", "timeout_after")
		self.assertEqual(self.states(customer)[1], "unknown")
		self.assertEqual(len(self.sai.created_customers()), 1)
		self.assertEqual(self.states(customer)[1], "linked")
		self.assertEqual(len(self.sai.created_customers()), 1)
		self.assertEqual(self.mapping(customer, SAI).mapping_source, "Created by POS")

	def test_unknown_while_the_business_is_down(self):
		customer = self.local()
		self.sai.fail("frappe.client.insert", "error500")
		self.assertEqual(self.states(customer)[1], "unknown")
		self.sai.down = True
		self.assertEqual(self.states(customer)[1], "unknown")  # still unknown, nothing created blindly
		self.sai.down = False
		self.assertEqual(self.states(customer)[1], "created")

	def test_attempts_are_limited(self):
		customer = self.local()
		_save_mapping(customer, SAI, status="Outcome Unknown", attempts=customer_service.MAX_CREATE_ATTEMPTS)
		self.assertEqual(self.ensure(customer)[SAI]["state"], "failed")
		self.assertEqual(self.mapping(customer, SAI).status, "Failed")
		self.assertEqual(self.sai.created_customers(), [])

	def test_one_setup_at_a_time(self):
		customer = self.local()
		with transaction_guard(f"customer:{customer}", wait=0):
			with self.assertRaises(CustomerBusyError):
				customer_service.ensure_everywhere(customer, [SAI])
		self.assertEqual(self.sai.created_customers(), [])

	def test_the_database_allows_one_mapping(self):
		customer = self.local()
		self.assertTrue(_claim(customer, SAI, NORM))
		self.assertFalse(_claim(customer, SAI, NORM))
		with self.assertRaises(MappingExistsError):
			frappe.get_doc({"doctype": MAPPING, "customer": customer, "site_connection": SAI, "status": "Creating"}).insert(ignore_permissions=True)
		self.assertEqual(frappe.db.count(MAPPING, {"customer": customer, "site_connection": SAI}), 1)

	def test_a_claim_left_by_another_request_searches_first(self):
		customer = self.local()
		_claim(customer, SAI, NORM)  # another request claimed it, created the customer, then stopped
		self.sai.add_customer("CUST-0099", "Ravi Kumar", mobile_no=MOBILE)
		self.assertEqual(self.ensure(customer, [SAI])[SAI]["state"], "linked")
		self.assertEqual(self.mapping(customer, SAI).remote_customer, "CUST-0099")
		self.assertEqual(len(self.sai.created_customers()), 1)  # only the one the other request made


class TestVerification(CustomerTestCase):
	def test_mobile_under_another_name(self):
		self.sai.add_customer("S-X", "Suresh Patil", mobile_no=MOBILE)
		customer = self.local()
		row = self.ensure(customer)[SAI]
		self.assertEqual(row["state"], "choose")
		self.assertEqual([c["name"] for c in row["candidates"]], ["S-X"])
		self.assertEqual(self.mapping(customer, SAI).status, "Needs Verification")
		self.assertEqual(self.sai.created_customers(), [])

	def test_several_with_the_mobile(self):
		self.sai.add_customer("S-1", "Ravi Kumar", mobile_no=MOBILE)
		self.sai.add_customer("S-2", "Ravi Kumar", mobile_no="+91 98765 43210")
		customer = self.local()
		row = self.ensure(customer)[SAI]
		self.assertEqual((row["state"], len(row["candidates"])), ("choose", 2))

	def test_person_chooses_or_creates(self):
		self.sai.add_customer("S-X", "Ravi Kumar")  # same name, no number
		customer = self.local()
		self.assertEqual(self.ensure(customer)[SAI]["state"], "choose")
		# Still a decision for a person on the next attempt, even though it looks likely.
		self.assertEqual(self.ensure(customer)[SAI]["state"], "choose")
		row = customer_service.decide(customer, SAI, "S-X")
		self.assertEqual(row["state"], "linked")
		self.assertEqual(self.mapping(customer, SAI).remote_customer, "S-X")

		other = self.local("Ravi Kumar", "9123456780")
		self.assertEqual(self.ensure(other)[SAI]["state"], "choose")
		row = customer_service.decide(other, SAI, customer_service.NEW)
		self.assertEqual(row["state"], "created")
		self.assertEqual(len(self.sai.created_customers()), 1)  # the first customer was linked to S-X, not created

	def test_linked_customer_gone_needs_verification(self):
		customer = self.local()
		self.ensure(customer)
		remote = self.mapping(customer, SAI).remote_customer
		next(c for c in self.sai.tables["Customer"] if c["name"] == remote)["disabled"] = 1
		self.assertEqual(self.ensure(customer)[SAI]["state"], "choose")
		self.assertEqual(self.mapping(customer, SAI).status, "Needs Verification")

	def test_cashier_cannot_replace_a_link(self):
		customer = self.local()
		self.ensure(customer)
		self.sai.add_customer("S-OTHER", "Ravi Kumar")
		frappe.set_user(CASHIER)
		with self.assertRaises(SanvidhiPOSError):
			customer_service.decide(customer, SAI, "S-OTHER")
		frappe.set_user(MANAGER)
		self.assertEqual(customer_service.decide(customer, SAI, "S-OTHER")["state"], "linked")


class TestCheckoutUsesOnlyLinked(CustomerTestCase):
	def test_every_unfinished_state_blocks(self):
		customer = self.local()
		conn = frappe.get_doc("Sanvidhi Site Connection", SAI)
		for status in ("Creating", "Outcome Unknown", "Failed", "Needs Verification"):
			with self.subTest(status=status):
				_save_mapping(customer, SAI, status=status, remote_customer=None)
				with self.assertRaises(CustomerMappingRequired):
					customer_service.resolve_remote_customer(customer, conn)
		_save_mapping(customer, SAI, status="Linked", remote_customer="CUST-SAI-01")
		self.assertEqual(customer_service.resolve_remote_customer(customer, conn), "CUST-SAI-01")
		frappe.db.set_value(MAPPING, {"customer": customer, "site_connection": SAI}, "enabled", 0)
		with self.assertRaises(CustomerMappingRequired):
			customer_service.resolve_remote_customer(customer, conn)

	def test_linked_needs_a_customer_id(self):
		customer = self.local()
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc({"doctype": MAPPING, "customer": customer, "site_connection": SAI, "status": "Linked"}).insert(ignore_permissions=True)


class TestCartScope(CustomerTestCase):
	def cart_for(self, customer, sites):
		lines = {ASFSL: {"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}, SAI: {"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}}
		return self.cart([lines[s] for s in sites], customer=customer)

	def prepare(self, txn):
		return customers_api.prepare_customer(txn.name)

	def test_only_the_businesses_in_the_cart(self):
		customer = self.local()
		before = len(self.sai.calls)
		r = self.prepare(self.cart_for(customer, [ASFSL]))
		self.assertTrue(r["ready"])
		self.assertEqual([x["site_connection"] for x in r["rows"]], [ASFSL])
		self.assertEqual(self.sai.created_customers(), [])
		self.assertIsNone(self.mapping(customer, SAI))
		self.assertEqual(len(self.sai.calls), before)  # SAI was not even asked

	def test_sai_only_and_both(self):
		customer = self.local()
		r = self.prepare(self.cart_for(customer, [SAI]))
		self.assertEqual([x["site_connection"] for x in r["rows"]], [SAI])
		self.assertEqual(self.asfsl.created_customers(), [])
		r = self.prepare(self.cart_for(customer, [ASFSL, SAI]))
		self.assertEqual({x["site_connection"]: x["state"] for x in r["rows"]}, {ASFSL: "created", SAI: "linked"})

	def test_partial_failure_keeps_what_worked(self):
		customer = self.local()
		txn = self.cart_for(customer, [ASFSL, SAI])
		self.sai.fail("frappe.client.insert", "timeout")
		r = self.prepare(txn)
		self.assertFalse(r["ready"])
		self.assertEqual({x["site_connection"]: x["state"] for x in r["rows"]}, {ASFSL: "created", SAI: "unknown"})
		r = self.prepare(txn)
		self.assertTrue(r["ready"])
		self.assertEqual({x["site_connection"]: x["state"] for x in r["rows"]}, {ASFSL: "linked", SAI: "created"})
		self.assertEqual((len(self.asfsl.created_customers()), len(self.sai.created_customers())), (1, 1))

	def test_cashier_sees_no_business_references(self):
		customer = self.local()
		frappe.set_user(CASHIER)
		txn = self.cart_for(customer, [ASFSL])
		r = self.prepare(txn)
		self.assertTrue(r["ready"])
		self.assertNotIn("remote_customer", r["rows"][0])
		self.assertNotIn("detail", r["rows"][0])
		rows = customers_api.get_customer_sites(customer, PROFILE)
		self.assertTrue(all(x["remote_customer"] is None for x in rows))

	def test_ensure_customer_with_a_cart(self):
		customer = self.local()
		txn = self.cart_for(customer, [SAI])
		rows = customers_api.ensure_customer(customer, PROFILE, transaction=txn.name)
		self.assertEqual([x["site_connection"] for x in rows], [SAI])
		other = self.local("Sunita Deshmukh", "9988776655")
		with self.assertRaises(frappe.ValidationError):
			customers_api.ensure_customer(other, PROFILE, transaction=txn.name)
		# Without a cart: every business of the profile, as before.
		self.assertEqual({x["site_connection"] for x in customers_api.ensure_customer(other, PROFILE)}, {ASFSL, SAI})

	def test_resolve_match_only_for_a_business_in_the_cart(self):
		txn = self.cart_for(self.customer, [ASFSL])  # fixture customer: same name, no number on both businesses
		r = self.prepare(txn)
		self.assertEqual(r["rows"][0]["state"], "choose")
		with self.assertRaises(frappe.PermissionError):
			customers_api.resolve_customer_match(txn.name, SAI, r["rows"][0]["candidates"][0]["token"])
		self.assertEqual(customers_api.resolve_customer_match(txn.name, ASFSL, r["rows"][0]["candidates"][0]["token"])["state"], "linked")
		self.assertEqual(self.mapping(self.customer, ASFSL).remote_customer, "CUST-ASF-01")
		self.assertTrue(self.prepare(txn)["ready"])


class TestWalkIn(CustomerTestCase):
	def walk_in_cart(self):
		return self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}, {"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}])

	def test_each_business_uses_its_own_walk_in(self):
		txn = self.walk_in_cart()
		r = customers_api.prepare_customer(txn.name)
		self.assertEqual(({x["state"] for x in r["rows"]}, r["ready"]), ({"walk_in"}, True))
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		self.assertEqual(self.asfsl.invoices()[-1]["customer"], "Walk-in ASFSL")
		self.assertEqual(self.sai.invoices()[-1]["customer"], "Walk-in SAI")
		self.assertEqual(self.sai.created_customers() + self.asfsl.created_customers(), [])

	def test_missing_walk_in_blocks_that_business_only(self):
		frappe.db.set_value("Sanvidhi Site Connection", SAI, "walk_in_customer", None)
		txn = self.walk_in_cart()
		r = customers_api.prepare_customer(txn.name)
		self.assertFalse(r["ready"])
		self.assertEqual({x["site_connection"]: x["state"] for x in r["rows"]}, {ASFSL: "walk_in", SAI: "not_configured"})
		preview = checkout_service.prepare(txn.name)
		self.assertFalse(preview["ready"])
		sites = {s["site_connection"]: s for s in preview["sites"]}
		self.assertIsNone(sites[ASFSL]["error"])
		self.assertEqual(sites[SAI]["error_type"], "Customer")
		self.assertIn("walk-in", sites[SAI]["error"])
		self.assertEqual(self.sai.invoices(), [])

	def test_walk_in_that_is_not_usable(self):
		next(c for c in self.sai.tables["Customer"] if c["name"] == "Walk-in SAI")["disabled"] = 1
		preview = checkout_service.prepare(self.walk_in_cart().name)
		sites = {s["site_connection"]: s for s in preview["sites"]}
		self.assertEqual(sites[SAI]["error_type"], "Customer")
		self.assertEqual(self.sai.invoices(), [])
		self.assertIsNone(sites[ASFSL]["error"])


class TestCheckout(CustomerTestCase):
	def test_new_customer_is_set_up_and_each_invoice_has_its_own_id(self):
		customer = self.local()
		self.asfsl.add_customer("A-RAVI", "Ravi Kumar", mobile_no=MOBILE)
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}, {"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}],
			customer=customer)
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		self.assertEqual(self.asfsl.invoices()[-1]["customer"], "A-RAVI")
		sai_id = self.mapping(customer, SAI).remote_customer
		self.assertEqual(self.sai.invoices()[-1]["customer"], sai_id)
		self.assertNotEqual(sai_id, "A-RAVI")

	def test_one_business_only(self):
		customer = self.local()
		txn = self.cart([{"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}], customer=customer)
		self.assertTrue(checkout_service.prepare(txn.name)["ready"])
		self.assertEqual(self.asfsl.created_customers(), [])
		self.assertEqual(self.asfsl.invoices(), [])

	def test_unresolved_business_gets_no_invoice(self):
		customer = self.local()
		self.sai.add_customer("S-X", "Suresh Patil", mobile_no=MOBILE)
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}, {"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}],
			customer=customer)
		preview = checkout_service.prepare(txn.name)
		self.assertFalse(preview["ready"])
		sites = {s["site_connection"]: s for s in preview["sites"]}
		self.assertIsNone(sites[ASFSL]["error"])
		self.assertEqual(sites[SAI]["error_type"], "Customer")
		self.assertNotIn("S-X", sites[SAI]["error"])  # no business reference in what the cashier reads
		self.assertEqual(self.sai.invoices(), [])

		# A person confirms who it is; the review then succeeds.
		customer_service.decide(customer, SAI, customer_service.NEW)
		checkout_service.back_to_cart(txn.name)
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		self.assertEqual(self.sai.invoices()[-1]["customer"], self.mapping(customer, SAI).remote_customer)

	def test_business_down_during_setup(self):
		customer = self.local()
		self.sai.fail("frappe.client.insert", "error500")
		txn = self.cart([{"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}], customer=customer)
		preview = checkout_service.prepare(txn.name)
		self.assertFalse(preview["ready"])
		self.assertIn("pending", preview["sites"][0]["error"])
		self.assertEqual(self.sai.invoices(), [])


class TestSelectionTokens(CustomerTestCase):
	"""The counter never receives a business's customer ID; it chooses with tokens only the server can read."""

	def setUp(self):
		super().setUp()
		self.surname = unused_name_word()  # searching by name must find this business customer, not a real one
		self.asfsl.add_customer("A-RAVI", f"Ravi {self.surname}", mobile_no="+91 98765 43210")
		frappe.set_user(CASHIER)

	def search(self, q=MOBILE, profile=PROFILE):
		return customers_api.find_customers(q, profile)

	def test_search_response_has_no_business_id(self):
		r = self.search()
		self.assertEqual(len(r["results"]), 1)
		self.assertNotIn("A-RAVI", json.dumps(r, default=str))
		self.assertEqual(r["results"][0]["mobile_no"], "+91 98765 43210")  # the number the cashier typed
		by_name = self.search(self.surname.lower())["results"]
		self.assertEqual(len(by_name), 1)
		self.assertEqual(by_name[0]["mobile_no"], "••••••3210")  # found by name: masked

	def test_selection_with_a_token(self):
		hit = self.search()["results"][0]
		local = customers_api.select_customer(json.dumps(hit["sources"]), PROFILE)
		self.assertEqual(self.mapping(local["name"], ASFSL).remote_customer, "A-RAVI")

	def test_expired_token(self):
		hit = self.search()["results"][0]
		later = selection_token._now() + selection_token.TTL_SECONDS + 5
		with patch("sanvidhi_pos.utils.selection_token._now", return_value=later), self.assertRaises(InvalidSelectionError):
			customers_api.select_customer(json.dumps(hit["sources"]), PROFILE)

	def test_token_of_another_user(self):
		hit = self.search()["results"][0]
		frappe.set_user(OTHER_CASHIER)
		with self.assertRaises(InvalidSelectionError):
			customers_api.select_customer(json.dumps(hit["sources"]), PROFILE)

	def test_token_with_another_profile(self):
		frappe.set_user("Administrator")
		make_profile("SPOS Second Counter", [ASFSL, SAI], [CASHIER])
		frappe.set_user(CASHIER)
		hit = self.search()["results"][0]
		with self.assertRaises(InvalidSelectionError):
			customers_api.select_customer(json.dumps(hit["sources"]), "SPOS Second Counter")

	def test_tampered_token(self):
		token = self.search()["results"][0]["sources"][0]["token"]
		for bad in (token[:-2] + ("AA" if token[-2:] != "AA" else "BB"), token[::-1], "x" * 100, "", None):
			with self.subTest(bad=str(bad)[:12]), self.assertRaises(InvalidSelectionError):
				customers_api.select_customer(json.dumps([{"site_connection": ASFSL, "token": bad}]), PROFILE)

	def test_a_bare_business_id_is_refused(self):
		with self.assertRaises(InvalidSelectionError):
			customers_api.select_customer(json.dumps([{"site_connection": ASFSL, "remote_customer": "A-RAVI"}]), PROFILE)
		with self.assertRaises(InvalidSelectionError):
			customers_api.select_customer(json.dumps(["A-RAVI"]), PROFILE)
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], customer=self.customer)
		with self.assertRaises(InvalidSelectionError):
			customers_api.resolve_customer_match(txn.name, ASFSL, "CUST-ASF-01")
		for call in (lambda: customers_api.link_remote_customer(self.customer, ASFSL, "CUST-ASF-01", PROFILE),
				lambda: customers_api.search_remote_customers(ASFSL, "SPOS", PROFILE),
				lambda: customers_api.create_remote_customer(self.customer, ASFSL, PROFILE)):
			with self.assertRaises(frappe.PermissionError):
				call()
		self.assertIsNone(self.mapping(self.customer, ASFSL))

	def test_candidates_and_their_tokens(self):
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], customer=self.customer)
		r = customers_api.prepare_customer(txn.name)
		self.assertNotIn("CUST-ASF-01", json.dumps(r, default=str))
		token = r["rows"][0]["candidates"][0]["token"]
		# Bound to this cart and its customer: another cart of the same cashier cannot use it.
		other = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], customer=self.customer)
		with self.assertRaises(InvalidSelectionError):
			customers_api.resolve_customer_match(other.name, ASFSL, token)
		row = customers_api.resolve_customer_match(txn.name, ASFSL, token)
		self.assertEqual(row["state"], "linked")
		self.assertNotIn("CUST-ASF-01", json.dumps(row, default=str))

	def test_errors_name_no_business_id(self):
		txn = self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}], customer=self.customer)
		token = customers_api.prepare_customer(txn.name)["rows"][0]["candidates"][0]["token"]
		next(c for c in self.asfsl.tables["Customer"] if c["name"] == "CUST-ASF-01")["disabled"] = 1
		with self.assertRaises(SanvidhiPOSError) as caught:
			customers_api.resolve_customer_match(txn.name, ASFSL, token)
		self.assertNotIn("CUST-ASF-01", str(caught.exception))
		# A linked customer that vanished: the cashier's rows carry no reference either.
		frappe.set_user("Administrator")
		customer_service.map_customer(self.customer, SAI, "CUST-SAI-01")
		next(c for c in self.sai.tables["Customer"] if c["name"] == "CUST-SAI-01")["disabled"] = 1
		frappe.set_user(CASHIER)
		txn2 = self.cart([{"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}], customer=self.customer)
		self.assertNotIn("CUST-SAI-01", json.dumps(customers_api.prepare_customer(txn2.name), default=str))

	def test_manager_links_by_hand(self):
		frappe.set_user(MANAGER)
		rows = customers_api.search_remote_customers(SAI, "SPOS")
		row = next(r for r in rows if r["name"] == "CUST-SAI-01")  # managers see the business's references
		customers_api.link_remote_customer(self.customer, SAI, token=row["token"])
		self.assertEqual(self.mapping(self.customer, SAI).remote_customer, "CUST-SAI-01")
		frappe.set_user(CASHIER)
		with self.assertRaises(frappe.PermissionError):  # the tool stays a manager's
			customers_api.link_remote_customer(self.customer, SAI, token=row["token"])
		with self.assertRaises(InvalidSelectionError):  # and a manager's token is the manager's
			selection_token.redeem(row["token"], selection_token.LINK, site=SAI)


class TestCheckoutVerifiesEachBusiness(CustomerTestCase):
	"""A Linked mapping counts only after the business confirmed the customer in this checkout."""

	def two_business_cart(self, customer=None):
		return self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}, {"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}],
			customer=customer or self.customer)

	def sites(self, preview):
		return {s["site_connection"]: s for s in preview["sites"]}

	def test_lookup_timeout_blocks_that_business_only_then_recovers(self):
		self.map_customer()
		txn = self.two_business_cart()
		self.sai.fail("frappe.client.get_list", "timeout")  # SAI's check of the linked customer
		preview = checkout_service.prepare(txn.name)
		sites = self.sites(preview)
		self.assertFalse(preview["ready"])
		self.assertIsNone(sites[ASFSL]["error"])
		self.assertEqual(sites[SAI]["error_type"], "Customer")
		self.assertIn("could not be reached", sites[SAI]["error"])
		self.assertEqual(len(self.asfsl.invoices()), 1)
		self.assertEqual(self.sai.invoices(), [])
		m = self.mapping(self.customer, SAI)
		self.assertEqual((m.status, m.remote_customer), ("Linked", "CUST-SAI-01"))  # history kept
		# SAI answers again: the same customer is used, nothing is created.
		checkout_service.back_to_cart(txn.name)
		preview = checkout_service.prepare(txn.name)
		self.assertTrue(preview["ready"], preview)
		self.assertEqual(self.sai.invoices()[-1]["customer"], "CUST-SAI-01")
		self.assertEqual(self.sai.created_customers() + self.asfsl.created_customers(), [])

	def test_permission_refused_is_not_proof(self):
		self.map_customer()
		self.sai.denied_doctypes.add("Customer")
		preview = checkout_service.prepare(self.two_business_cart().name)
		sites = self.sites(preview)
		self.assertEqual(sites[SAI]["error_type"], "Customer")
		self.assertIn("read access to Customer", sites[SAI]["error"])
		self.assertEqual(self.sai.invoices(), [])
		self.assertIsNone(sites[ASFSL]["error"])
		self.assertEqual(self.mapping(self.customer, SAI).status, "Linked")

	def test_verified_link_is_used(self):
		self.map_customer()
		frappe.db.set_value(MAPPING, {"customer": self.customer}, "verified_on", None)
		preview = checkout_service.prepare(self.two_business_cart().name)
		self.assertTrue(preview["ready"], preview)
		self.assertTrue(all(frappe.db.get_all(MAPPING, filters={"customer": self.customer}, pluck="verified_on")))
		self.assertEqual((self.asfsl.invoices()[-1]["customer"], self.sai.invoices()[-1]["customer"]), ("CUST-ASF-01", "CUST-SAI-01"))

	def test_a_busy_customer_blocks_with_a_clear_message(self):
		self.map_customer()
		with transaction_guard(f"customer:{self.customer}", wait=0):
			preview = checkout_service.prepare(self.two_business_cart().name)
		self.assertFalse(preview["ready"])
		for s in preview["sites"]:
			self.assertEqual(s["error_type"], "Customer")
			self.assertIn("another counter", s["error"])
		self.assertEqual(self.asfsl.invoices() + self.sai.invoices(), [])

	def test_counter_retry_asks_only_the_business_that_is_not_ready(self):
		customer = self.local()
		txn = self.two_business_cart(customer)
		self.sai.down = True
		r = customers_api.prepare_customer(txn.name)
		self.assertEqual({x["site_connection"]: x["state"] for x in r["rows"]}, {ASFSL: "created", SAI: "unavailable"})
		self.sai.down = False
		asked = len(self.asfsl.calls)
		r = customers_api.prepare_customer(txn.name)
		self.assertTrue(r["ready"])
		self.assertEqual(len(self.asfsl.calls), asked)  # ASFSL confirmed moments ago: not asked again
		self.assertEqual((len(self.asfsl.created_customers()), len(self.sai.created_customers())), (1, 1))


class TestWalkInVerified(CustomerTestCase):
	def walk_in_cart(self):
		return self.cart([{"site_connection": ASFSL, "item_code": "SEED-001", "qty": 1}, {"site_connection": SAI, "item_code": "TOOL-001", "qty": 1}])

	def test_ready_only_after_the_business_confirms(self):
		txn = self.walk_in_cart()
		self.sai.fail("frappe.client.get_list", "timeout")
		r = customers_api.prepare_customer(txn.name)
		self.assertFalse(r["ready"])
		self.assertEqual({x["site_connection"]: x["state"] for x in r["rows"]}, {ASFSL: "walk_in", SAI: "unavailable"})
		self.assertTrue(customers_api.prepare_customer(txn.name)["ready"])

	def test_walk_in_that_does_not_exist_is_not_ready(self):
		frappe.db.set_value("Sanvidhi Site Connection", SAI, "walk_in_customer", "Nobody There")
		r = customers_api.prepare_customer(self.walk_in_cart().name)
		self.assertEqual({x["site_connection"]: x["state"] for x in r["rows"]}, {ASFSL: "walk_in", SAI: "not_configured"})

	def test_lookup_failure_at_checkout_blocks_only_that_business(self):
		txn = self.walk_in_cart()
		self.sai.fail("frappe.client.get_list", "timeout")
		preview = checkout_service.prepare(txn.name)
		sites = {s["site_connection"]: s for s in preview["sites"]}
		self.assertFalse(preview["ready"])
		self.assertIsNone(sites[ASFSL]["error"])
		self.assertTrue(sites[SAI]["error"])
		self.assertEqual(self.sai.invoices(), [])
		self.assertEqual(self.asfsl.invoices()[-1]["customer"], "Walk-in ASFSL")
		self.assertEqual(self.sai.created_customers() + self.asfsl.created_customers(), [])
