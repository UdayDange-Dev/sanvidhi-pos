# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Two business sites as two separate HTTP servers, each with its own port, credentials, company, customers, payment
modes, accounts, currency balances and invoice numbers. The POS talks to them over real sockets with its normal client.

The servers are simulations (`fake_site`), not ERPNext: this proves that nothing is shared or mixed up between two
installations and that real connection failures are handled. It does not prove that ERPNext accepts the documents."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import frappe
import requests

from sanvidhi_pos.api import dues as dues_api
from sanvidhi_pos.integrations import erpnext_site_client
from sanvidhi_pos.integrations.connection_service import test_connection as run_connection_test
from sanvidhi_pos.services import posting_service
from sanvidhi_pos.services.customer_service import MAPPING
from sanvidhi_pos.tests.test_dues import DUE, cash
from sanvidhi_pos.tests.test_posting import CONN, PAYMENT, TXN, PostingTestCase
from sanvidhi_pos.tests.utils import ASFSL, CARD, CASH, CASHIER, MANAGER, SAI, UPI
from sanvidhi_pos.utils import validators


class Server:
	"""One fake site behind its own HTTP server."""

	def __init__(self, site):
		self.site, self.hosts, self.slow = site, set(), 0
		server = self

		class Handler(BaseHTTPRequestHandler):
			def answer(self):
				body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
				server.hosts.add(self.headers.get("Host"))
				time.sleep(server.slow)
				try:
					r = server.site.handle(self.command, "http://x" + self.path, None, body, dict(self.headers))
				except requests.exceptions.RequestException:
					self.close_connection = True  # the connection breaks without an answer
					self.connection.close()
					return
				data = json.dumps(r.json()).encode()
				try:
					self.send_response(r.status_code)
					self.send_header("Content-Type", "application/json")
					self.send_header("Content-Length", str(len(data)))
					self.end_headers()
					self.wfile.write(data)
				except OSError:
					pass  # the POS stopped waiting

			do_GET = do_POST = answer

			def log_message(self, *args):
				pass

		self.start(Handler, 0)
		self.handler = Handler

	def start(self, handler, port):
		self.http = ThreadingHTTPServer(("127.0.0.1", port), handler)
		self.http.daemon_threads = True
		self.port = self.http.server_address[1]
		threading.Thread(target=self.http.serve_forever, daemon=True).start()

	def stop(self):
		self.http.shutdown()
		self.http.server_close()

	def restart(self):
		self.start(self.handler, self.port)


class TestTwoInstallations(PostingTestCase):
	def setUp(self):
		super().setUp()
		# The second business is organised differently: other modes, accounts and numbers.
		self.sai.tables["Mode of Payment"] = [{"name": n, "type": t, "enabled": 1, "accounts": []} for n, t in (("Till", "Cash"), ("PhonePe", "Bank"), ("Swipe", "Bank"))]
		self.sai.tables["Account"] = [self.sai._account(n, t) for n, t in (("Till - SAI", "Cash"), ("PhonePe - SAI", "Bank"), ("Swipe - SAI", "Bank"))]
		self.sai.payment_seq = 700
		self.servers = {ASFSL: Server(self.asfsl), SAI: Server(self.sai)}
		for s in self.servers.values():
			self.addCleanup(s.stop)
		settings = frappe.get_single("Sanvidhi POS Settings")
		settings.append("trusted_hosts", {"host": "127.0.0.1"})
		settings.allow_insecure_http_for_trusted_hosts = 1
		settings.save(ignore_permissions=True)
		for ctx in (patch.dict(frappe.conf, {"developer_mode": 1}), erpnext_site_client.session_factory(requests.Session), patch.object(validators, "_resolver", None)):
			ctx.__enter__()
			self.addCleanup(ctx.__exit__, None, None, None)
		for site, server in self.servers.items():
			frappe.db.set_value(CONN, site, "base_url", f"http://127.0.0.1:{server.port}")
			result = run_connection_test(site)
			self.assertTrue(result["ok"], result)
		self.net.requests.clear()

	def tearDown(self):
		self.assertFalse(self.net.requests)  # everything went over the sockets
		super().tearDown()

	def post_both(self):
		self.switch_on(ASFSL)
		self.switch_on(SAI, accounts=((CASH, "Till", "Till - SAI"), ("Cash", "Till", "Till - SAI"), (UPI, "PhonePe", "PhonePe - SAI"), (CARD, "Swipe", "Swipe - SAI")))

	def test_sale_due_collection_and_posting_stay_apart(self):
		self.open(cash=0)
		self.post_both()
		name = self.sold([*cash(300), {"mode_of_payment": UPI, "amount": 200, "reference_no": "U-1"}], 500)
		doc = self.collect(cash(500))
		self.assertEqual((self.states(name), self.states(doc.name, DUE)), (["Posted"] * 4, ["Posted"] * 2))
		for site, amounts, accounts, first in ((self.asfsl, [297, 198, 495], ["Cash - AST", "UPI Clearing - AST", "Cash - AST"], "ACC-PAY-00001"),
			(self.sai, [3, 2, 5], ["Till - SAI", "PhonePe - SAI", "Till - SAI"], "ACC-PAY-00701")):
			entries = site.entries()
			self.assertEqual(([e["paid_amount"] for e in entries], [e["paid_to"] for e in entries], entries[0]["name"]), (amounts, accounts, first))
			self.assertEqual(({e["company"] for e in entries}, {e["party"] for e in entries}), ({site.company}, {site.invoices(docstatus=1)[0]["customer"]}))
			self.assertEqual(site.invoices(docstatus=1)[0]["outstanding_amount"], 0)
		keys = [{e["remarks"].split("[SPOS:")[1] for e in s.entries()} for s in (self.asfsl, self.sai)]
		self.assertEqual((len(keys[0]), len(keys[1]), keys[0] & keys[1]), (3, 3, set()))
		self.assertEqual([len(s.hosts) for s in self.servers.values()], [1, 1])
		self.assertEqual((self.txn(name).due_amount, self.balances()["total_due"]), (0, 0))

	def test_the_credentials_of_one_site_do_not_open_the_other(self):
		for a, b in ((self.asfsl, SAI), (self.sai, ASFSL)):
			r = requests.get(f"http://127.0.0.1:{self.servers[b].port}/api/method/frappe.auth.get_logged_user", headers={"Authorization": f"token {a.api_key}:{a.api_secret}"}, timeout=5)
			self.assertEqual(r.status_code, 401)

	def test_one_server_is_switched_off_and_comes_back(self):
		self.old_dues()
		self.open(cash=0)
		self.post_both()
		with patch.object(posting_service, "enqueue"):
			doc = self.collect(cash(500))
		self.servers[SAI].stop()
		posting_service.post_all(DUE, doc.name)
		self.assertEqual(self.states(doc.name, DUE), ["Posted", "Not Posted"])
		b = self.balances()
		self.assertEqual([(x["site_connection"], x["kind"]) for x in b["blockers"]], [(SAI, "unavailable")])
		self.servers[SAI].restart()
		self.age(doc.name)
		frappe.db.set_value(CONN, SAI, "enable_automatic_retry", 1)
		posting_service.auto_post()
		self.assertEqual((self.states(doc.name, DUE), len(self.asfsl.entries(None)), len(self.sai.entries(None))), (["Posted"] * 2, 1, 1))
		self.assertEqual(self.due_by_site(), {ASFSL: 300, SAI: 200})

	def test_answer_lost_on_a_broken_connection(self):
		"""The site submits the entry, then the connection breaks before the answer."""
		self.old_dues()
		self.open(cash=0)
		self.post_both()
		self.sai.fail("frappe.client.submit", "timeout_after")
		doc = self.collect(cash(500))
		self.assertEqual(self.states(doc.name, DUE)[0], "Posted")
		self.assertIn(self.states(doc.name, DUE)[1], ("Outcome Unknown", "Not Posted"))  # never Posted without proof
		self.assertEqual([(x["site_connection"], x["kind"]) for x in self.balances()["blockers"]], [(SAI, "reconcile")])
		self.age(doc.name)
		frappe.set_user(MANAGER)
		dues_api.retry_posting(DUE, doc.name, doc.payments[1].name)
		frappe.set_user(CASHIER)
		self.assertEqual((self.states(doc.name, DUE), len(self.sai.entries(None)), self.due_by_site()), (["Posted"] * 2, 1, {ASFSL: 300, SAI: 200}))

	def test_slow_site_times_out(self):
		self.old_dues()
		self.open(cash=0)
		frappe.db.set_value(CONN, SAI, "request_timeout", 1)
		self.servers[SAI].slow = 1.5
		self.assertEqual([(x["site_connection"], x["kind"]) for x in self.balances()["blockers"]], [(SAI, "unavailable")])
		self.servers[SAI].slow = 0
		self.assertEqual(self.balances()["blockers"], [])

	def test_same_numbers_on_both_sites_are_different_documents(self):
		"""Both businesses have an invoice and a Payment Entry with the same number."""
		self.asfsl.add_invoice("SINV-1", "CUST-ASF-01", 600)
		self.sai.add_invoice("SINV-1", "CUST-SAI-01", 400)
		self.open(cash=0)
		doc = self.collect(cash(500))
		self.asfsl.add_entry("SINV-1", 300, "PE-1")
		self.sai.add_entry("SINV-1", 200, "PE-1")
		frappe.set_user(MANAGER)
		dues_api.link_payment_entry(DUE, doc.name, doc.payments[0].name, "PE-1", "Receipt")
		self.assertEqual([(x["site_connection"], x["invoice"]) for x in self.balances()["blockers"]], [(SAI, "SINV-1")])
		dues_api.confirm_independent(SAI, "SINV-1", "Payment Entry", "PE-1", "Paid at the shop")
		self.assertEqual(self.due_by_site(), {ASFSL: 300, SAI: 0})
		self.assertEqual(frappe.get_all(PAYMENT, filters={"parent": doc.name, "parenttype": ["!=", TXN]}, pluck="posting_status", order_by="idx asc"), ["Posted", "Not Posted"])
		self.assertEqual(frappe.db.count(MAPPING, {"customer": self.customer}), 2)
