# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Sharing a payment between businesses: exact expected results, no database records."""

import random
from decimal import Decimal as D

import frappe
from frappe.tests import IntegrationTestCase

from sanvidhi_pos.services.allocation_service import allocate, digits_of, oldest_first, split_tenders
from sanvidhi_pos.services.balance_service import allocation_status
from sanvidhi_pos.utils.exceptions import SanvidhiPOSError

A, S = "ASFSL", "SAI"


def got(result):
	return {r["key"]: str(r["allocated"]) for r in result["rows"]}


class TestAllocation(IntegrationTestCase):
	def test_approved_examples(self):
		for outstanding, paid, expected in (
			({A: 990, S: 10}, 500, {A: "495.00", S: "5.00"}),
			({A: 990, S: 10}, 1000, {A: "990.00", S: "10.00"}),
			({A: 990, S: 10}, 999, {A: "989.01", S: "9.99"}),
			({A: 3000, S: 2200}, 4000, {A: "2307.69", S: "1692.31"}),
			({A: 3000, S: 2200}, 2800, {A: "1615.38", S: "1184.62"}),
			({A: 3000, S: 2200}, 4800, {A: "2769.23", S: "2030.77"}),
			({A: 600, S: 400}, 500, {A: "300.00", S: "200.00"}),
			({A: 300, S: 200}, 200, {A: "120.00", S: "80.00"}),
			({A: 600, S: 400}, 0, {A: "0.00", S: "0.00"}),
		):
			with self.subTest(outstanding=outstanding, paid=paid):
				r = allocate(paid, outstanding)
				self.assertEqual(got(r), expected)
				self.assertEqual(r["remaining_due"], sum(outstanding.values()) - paid)
				self.assertEqual(r["unallocated"], 0)

	def test_one_paisa_left_over(self):
		self.assertEqual(got(allocate("0.01", {A: 600, S: 400})), {A: "0.01", S: "0.00"})
		# Equal claims: decided by code, whatever the order of the input.
		self.assertEqual(got(allocate(100, {"C": 1000, "B": 1000, "A": 1000})), {"C": "33.33", "B": "33.33", "A": "33.34"})

	def test_zero_outstanding_gets_nothing(self):
		self.assertEqual(got(allocate(50, {A: 0, S: 80})), {A: "0.00", S: "50.00"})
		self.assertEqual(got(allocate(0, {A: 0, S: 0})), {A: "0.00", S: "0.00"})

	def test_cap_and_redistribution(self):
		"""Equal weights would give 100 each; the first can take only 40, the rest goes to the others."""
		weights = {"A": 1, "B": 1, "C": 1}
		self.assertEqual(got(allocate(300, {"A": 40, "B": 200, "C": 200}, weights=weights)), {"A": "40.00", "B": "130.00", "C": "130.00"})
		# A second business fills up in turn.
		self.assertEqual(got(allocate(300, {"A": 40, "B": 110, "C": 400}, weights=weights)), {"A": "40.00", "B": "110.00", "C": "150.00"})

	def test_more_than_everything_outstanding(self):
		r = allocate(1200, {A: 600, S: 400})
		self.assertEqual((got(r), r["unallocated"], r["allocated"]), ({A: "600.00", S: "400.00"}, D("200.00"), D("1000.00")))

	def test_currency_precision(self):
		self.assertEqual((digits_of("INR"), digits_of("JPY"), digits_of("KWD"), digits_of(None)), (2, 0, 3, 2))
		self.assertEqual(got(allocate(100, {A: 200, S: 100}, 0)), {A: "67", S: "33"})
		self.assertEqual(got(allocate("1", {A: 200, S: 100}, 3)), {A: "0.667", S: "0.333"})

	def test_bad_input_refused(self):
		for amount, outstanding in ((-1, {A: 5}), (1, {A: -5}), ("abc", {A: 5}), ("NaN", {A: 5}), ("Infinity", {A: 5})):
			with self.subTest(amount=amount, outstanding=outstanding), self.assertRaises(SanvidhiPOSError):
				allocate(amount, outstanding)

	def test_tenders_and_businesses_both_add_up(self):
		share = allocate(500, {A: 990, S: 10})
		parts = split_tenders([300, 200], {r["key"]: r["allocated"] for r in share["rows"]})
		self.assertEqual(parts, [{A: D("297.00"), S: D("3.00")}, {A: D("198.00"), S: D("2.00")}])
		with self.assertRaises(SanvidhiPOSError):
			split_tenders([300, 201], {A: 495, S: 5})

	def test_oldest_invoice_first(self):
		self.assertEqual(oldest_first(150, [("I1", 100), ("I2", 0), ("I3", 80)]), [("I1", D("100.00")), ("I3", D("50.00"))])
		with self.assertRaises(SanvidhiPOSError):
			oldest_first(181, [("I1", 100), ("I3", 80)])

	def test_invariants_on_many_random_cases(self):
		rng = random.Random(20261215)
		for _case in range(2000):
			digits = rng.choice((0, 2, 2, 2, 3))
			unit = D(1).scaleb(-digits)
			names = [f"B{i}" for i in range(rng.randint(1, 6))]
			due = {n: rng.choice((0, 1, rng.randint(1, 10**7))) * unit for n in names}
			paid, total = rng.randint(0, 2 * 10**7) * unit, sum(due.values())
			weights = {n: rng.randint(0, 1000) * unit for n in names} if rng.random() < 0.3 else None
			r = allocate(paid, due, digits, weights)
			alloc = {x["key"]: x["allocated"] for x in r["rows"]}
			applied = sum(alloc.values())
			self.assertEqual((applied, applied + r["unallocated"]), (min(paid, total), paid))
			for n in names:
				self.assertTrue(0 <= alloc[n] <= due[n], (paid, due, alloc))
				if not weights and paid < total:  # less than one unit from the exact share
					self.assertLess(abs(alloc[n] - paid * due[n] / total), unit)
			again = allocate(paid, dict(reversed(due.items())), digits, weights)
			self.assertEqual(alloc, {x["key"]: x["allocated"] for x in again["rows"]})
			cuts = sorted(rng.randint(0, int(applied / unit)) * unit for _i in range(3))
			tenders = [b - a for a, b in zip([D(0), *cuts], [*cuts, applied], strict=True)]
			parts = split_tenders(tenders, alloc, digits)
			self.assertEqual([sum(p.values()) for p in parts], tenders)
			self.assertEqual({n: sum(p.get(n, 0) for p in parts) for n in names}, alloc)

	def test_allocation_status(self):
		def row(posting="Not Posted", due=1, status="Recorded"):
			return frappe._dict(status=status, posting_due=due, posting_status=posting)

		for batch, rows, expected in (
			("Submitted", [], None),
			("Submitted", [row(status="Reversed")], None),
			("Processing", [row()], "Pending"),
			("Failed", [row()], "Recovery Required"),
			("Submitted", [row(due=0)], "Confirmed"),
			("Submitted", [row()], "Pending"),
			("Submitted", [row("Posted"), row()], "Partially Completed"),
			("Submitted", [row("Posted"), row("Posted")], "Confirmed"),
			("Submitted", [row("Posted"), row("Failed")], "Recovery Required"),
			("Submitted", [row("Outcome Unknown")], "Recovery Required"),
			("Submitted", [row("Posted", status="Settled")], "Reconciled"),
		):
			self.assertEqual(allocation_status(batch, rows), expected, (batch, rows))
