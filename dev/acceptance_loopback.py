"""Development-only end-to-end acceptance run against a REAL ERPNext v16 over HTTP.

Usage (from the bench's sites/ folder, on a DEVELOPMENT site only):

    ../env/bin/python ../apps/sanvidhi_pos/dev/acceptance_loopback.py <site> <base_url>
    e.g. ../env/bin/python ../apps/sanvidhi_pos/dev/acceptance_loopback.py sanvidhi.localhost http://sanvidhi.localhost:8005

The site plays both roles: it hosts Sanvidhi POS and, as two "business sites", is reached over HTTP by its own
REST API (loopback). Two Site Connections are bound to two different companies on it, each with its own
warehouse and price list, through a dedicated least-privilege integration user (a second company, demo items,
stock, customers and that user are created if missing). ERPNext does all pricing, tax, stock, submission and
credit notes. The 15 steps follow the acceptance criteria, including a simulated failure, retry and returns.
The integration secret is generated here and stored only encrypted; it is never printed.
"""

import sys
import traceback

import frappe
from frappe.utils import flt, nowdate
from frappe.utils.password import set_encrypted_password

if len(sys.argv) != 3:
	sys.exit(__doc__)
SITE, BASE_URL = sys.argv[1], sys.argv[2].rstrip("/")
frappe.init(site=SITE, sites_path=".")
frappe.connect()
frappe.set_user("Administrator")
if not frappe.conf.developer_mode:
	frappe.destroy()
	sys.exit("Refusing to run: this script creates demo companies, items, stock and invoices. Use a development site with developer_mode on.")
INTEGRATION_USER = "spos-integration@example.test"
HOST = BASE_URL.split("://", 1)[-1].split(":")[0].split("/")[0]
RESULTS = []


def step(n, title, ok, detail=""):
	RESULTS.append((n, title, bool(ok), detail))
	print(f"STEP {n:>2} {'PASS' if ok else 'FAIL'}  {title}  {detail}")
	sys.stdout.flush()


# ------------------------------------------------------------------------------- demo data


def company_setup():
	first = frappe.db.get_value("Company", {}, ["name", "abbr", "default_currency", "country"], as_dict=True, order_by="creation asc")
	second_name = "SAI Demo Traders"
	if not frappe.db.exists("Company", second_name):
		frappe.get_doc({"doctype": "Company", "company_name": second_name, "abbr": "SAID", "country": first.country or "India",
			"default_currency": first.default_currency or "INR", "chart_of_accounts": "Standard"}).insert()
		frappe.db.commit()
	return first.name, second_name


def stores(company):
	return frappe.db.get_value("Warehouse", {"company": company, "is_group": 0, "warehouse_name": "Stores"}) or \
		frappe.db.get_value("Warehouse", {"company": company, "is_group": 0})


def price_list(name, currency):
	if not frappe.db.exists("Price List", name):
		frappe.get_doc({"doctype": "Price List", "price_list_name": name, "selling": 1, "buying": 0, "currency": currency, "enabled": 1}).insert()
	return name


def item(code, name, is_stock=1):
	if not frappe.db.exists("Item", code):
		frappe.get_doc({"doctype": "Item", "item_code": code, "item_name": name, "item_group": "SPOS Demo", "stock_uom": "Nos",
			"is_stock_item": is_stock, "is_sales_item": 1, "include_item_in_manufacturing": 0}).insert()


def price(code, plist, rate):
	if not frappe.db.exists("Item Price", {"item_code": code, "price_list": plist}):
		frappe.get_doc({"doctype": "Item Price", "item_code": code, "price_list": plist, "price_list_rate": rate}).insert()


def stock(company, warehouse, qty_by_item):
	need = {c: q for c, q in qty_by_item.items() if flt(frappe.db.get_value("Bin", {"item_code": c, "warehouse": warehouse}, "actual_qty")) < q}
	if not need:
		return
	se = frappe.get_doc({"doctype": "Stock Entry", "stock_entry_type": "Material Receipt", "company": company, "posting_date": nowdate(),
		"items": [{"item_code": c, "qty": q, "t_warehouse": warehouse, "basic_rate": 10, "conversion_factor": 1} for c, q in need.items()]})
	se.insert()
	se.submit()


def customer(name):
	if not frappe.db.exists("Customer", name):
		frappe.get_doc({"doctype": "Customer", "customer_name": name, "customer_type": "Individual",
			"customer_group": frappe.db.get_value("Customer Group", {"is_group": 0}),
			"territory": frappe.db.get_value("Territory", {"is_group": 0})}).insert()
	return frappe.db.get_value("Customer", {"customer_name": name})


INTEGRATION_ROLE = "Sanvidhi POS Integration"


def integration_role():
	"""Least privilege: ERPNext v16 grants Item Price read only to the *Master Manager roles (which can also
	write masters), and Sales Invoice delete only to Accounts Manager, so the remote admin adds a narrow role
	via Role Permission Manager instead: read Item Price; read + delete Sales Invoice."""
	from frappe.permissions import add_permission, update_permission_property

	if not frappe.db.exists("Role", INTEGRATION_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": INTEGRATION_ROLE, "desk_access": 1}).insert()
	if not frappe.db.exists("Custom DocPerm", {"parent": "Item Price", "role": INTEGRATION_ROLE}):
		add_permission("Item Price", INTEGRATION_ROLE, 0)
	for prop in ("write", "create", "delete"):
		update_permission_property("Item Price", INTEGRATION_ROLE, 0, prop, 0)
	update_permission_property("Item Price", INTEGRATION_ROLE, 0, "read", 1)
	# Accounts User cannot delete invoices; Sanvidhi POS deletes only its own unconfirmed drafts
	# (ERPNext never lets a submitted invoice be deleted).
	if not frappe.db.exists("Custom DocPerm", {"parent": "Sales Invoice", "role": INTEGRATION_ROLE}):
		add_permission("Sales Invoice", INTEGRATION_ROLE, 0)
	for prop in ("write", "create", "submit", "cancel"):
		update_permission_property("Sales Invoice", INTEGRATION_ROLE, 0, prop, 0)
	update_permission_property("Sales Invoice", INTEGRATION_ROLE, 0, "read", 1)
	update_permission_property("Sales Invoice", INTEGRATION_ROLE, 0, "delete", 1)


def integration_user():
	integration_role()
	if not frappe.db.exists("User", INTEGRATION_USER):
		u = frappe.get_doc({"doctype": "User", "email": INTEGRATION_USER, "first_name": "Sanvidhi POS Integration", "send_welcome_email": 0,
			"user_type": "System User", "roles": [{"role": r} for r in ("Accounts User", "Sales User", "Stock User")]})
		u.flags.no_welcome_mail = True
		u.insert()
	u = frappe.get_doc("User", INTEGRATION_USER)
	if INTEGRATION_ROLE not in {r.role for r in u.roles}:
		u.append("roles", {"role": INTEGRATION_ROLE})
	key =u.api_key or frappe.generate_hash(length=15)
	secret = frappe.generate_hash(length=15)
	u.api_key = key
	u.api_secret = secret
	u.save()
	return key, secret


def tax_template(company):
	return frappe.db.get_value("Sales Taxes and Charges Template", {"company": company, "disabled": 0})


def connection(code, name, company, plist, walk_in, key, secret):
	values = {"site_name": name, "base_url": BASE_URL, "company": company, "default_warehouse": stores(company),
		"selling_price_list": plist, "walk_in_customer": walk_in, "customer_group": frappe.db.get_value("Customer Group", {"is_group": 0}),
		"territory": frappe.db.get_value("Territory", {"is_group": 0}), "taxes_and_charges": tax_template(company) or None,
		"enabled": 1, "update_stock": 1, "product_sync_enabled": 1, "customer_sync_enabled": 1, "invoice_creation_enabled": 1,
		"allow_customer_creation": 1, "request_timeout": 30, "max_retry_attempts": 3, "enable_automatic_retry": 0}
	if frappe.db.exists("Sanvidhi Site Connection", code):
		doc = frappe.get_doc("Sanvidhi Site Connection", code)
		doc.update(values)
	else:
		doc = frappe.get_doc({"doctype": "Sanvidhi Site Connection", "site_code": code, **values})
	doc.api_key = key
	doc.api_secret = secret
	doc.save() if not doc.is_new() else doc.insert()
	return doc


def setup():
	c1, c2 = company_setup()
	if not frappe.db.exists("Item Group", "SPOS Demo"):
		frappe.get_doc({"doctype": "Item Group", "item_group_name": "SPOS Demo", "parent_item_group": "All Item Groups"}).insert()
	cur1 = frappe.db.get_value("Company", c1, "default_currency")
	cur2 = frappe.db.get_value("Company", c2, "default_currency")
	pl1, pl2 = price_list("SPOS Demo ASFSL Selling", cur1), price_list("SPOS Demo SAI Selling", cur2)
	for code, nm, st in (("DEMO-SEED", "Tomato Seed Pack", 1), ("DEMO-FERT", "Organic Fertiliser 5kg", 1),
		("DEMO-SPRAY", "Hand Sprayer", 1), ("DEMO-SOIL", "Soil Testing Service", 0)):
		item(code, nm, st)
	for code, rate in (("DEMO-SEED", 100), ("DEMO-FERT", 450), ("DEMO-SOIL", 300)):
		price(code, pl1, rate)
	for code, rate in (("DEMO-SEED", 90), ("DEMO-SPRAY", 1200)):
		price(code, pl2, rate)
	stock(c1, stores(c1), {"DEMO-SEED": 100, "DEMO-FERT": 40})
	stock(c2, stores(c2), {"DEMO-SEED": 100, "DEMO-SPRAY": 20})
	walk_in = customer("SPOS Demo Walk-in")
	cust = customer("SPOS Demo Customer")

	settings = frappe.get_single("Sanvidhi POS Settings")
	if HOST not in {r.host for r in settings.trusted_hosts}:
		settings.append("trusted_hosts", {"host": HOST, "note": "Development loopback for acceptance tests"})
	settings.allow_insecure_http_for_trusted_hosts = 1
	settings.save()

	key, secret = integration_user()
	connection("ASFSL-DEMO", "ASFSL (demo)", c1, pl1, walk_in, key, secret)
	connection("SAI-DEMO", "SAI (demo)", c2, pl2, walk_in, key, secret)
	if not frappe.db.exists("Sanvidhi POS Profile", "Demo Counter"):
		frappe.get_doc({"doctype": "Sanvidhi POS Profile", "profile_name": "Demo Counter", "enabled": 1, "allow_discount": 1,
			"max_discount_percentage": 10, "allow_returns": 1, "sites": [{"site_connection": "ASFSL-DEMO"}, {"site_connection": "SAI-DEMO"}]}).insert()
	frappe.db.commit()
	return {"c1": c1, "c2": c2, "customer": cust, "secret": secret}


# ------------------------------------------------------------------------------- acceptance


def invoices_with_marker(batch_name):
	key = frappe.db.get_value("Sanvidhi Invoice Batch", batch_name, "idempotency_key")
	return frappe.get_all("Sales Invoice", filters=[["remarks", "like", f"%[SPOS:{key}]%"]], fields=["name", "docstatus", "company", "grand_total", "is_return", "return_against"])


def run():
	from sanvidhi_pos.integrations.connection_service import test_connection
	from sanvidhi_pos.services import cart_service, checkout_service, customer_service, invoice_service, product_service, retry_service, return_service
	from sanvidhi_pos.services.receipt_service import get_receipt

	frappe.flags.sanvidhi_pos_sync = True
	ctx = setup()
	step(1, "Administrator configured two ERPNext site connections",
		frappe.db.count("Sanvidhi Site Connection", {"name": ["in", ["ASFSL-DEMO", "SAI-DEMO"]], "enabled": 1}) == 2,
		f"companies: {ctx['c1']} / {ctx['c2']}")

	results = {s: test_connection(s) for s in ("ASFSL-DEMO", "SAI-DEMO")}
	step(2, "Both connections test successfully", all(r["ok"] for r in results.values()),
		"; ".join(f"{s}: " + ", ".join(f"{c['key']}={'ok' if c['ok'] else 'FAIL'}{'(warn)' if c['warning'] else ''}" for c in r["checks"]) for s, r in results.items()))
	if not all(r["ok"] for r in results.values()):
		for s, r in results.items():
			for c in r["checks"]:
				if not c["ok"]:
					print("   ", s, c["label"], "->", c["message"])
		return

	stats = [product_service.sync_site_products(s) for s in ("ASFSL-DEMO", "SAI-DEMO")]
	found = product_service.search_products(["ASFSL-DEMO", "SAI-DEMO"], query="demo", page_length=50)["items"]
	sites_seen = {p.site_connection for p in found}
	seed = {p.site_connection: p.selling_rate for p in found if p.item_code == "DEMO-SEED"}
	step(3, "POS fetches products from both sites", sites_seen == {"ASFSL-DEMO", "SAI-DEMO"},
		f"sync={[(s['site'], s['items']) for s in stats]}; DEMO-SEED price per site={seed}")

	step(4, "Cashier searches and selects products from both businesses", len(seed) == 2 and seed["ASFSL-DEMO"] != seed["SAI-DEMO"],
		"same item code, two products with their own prices")

	customer_service.map_customer(ctx["customer"], "ASFSL-DEMO", ctx["customer"])
	customer_service.map_customer(ctx["customer"], "SAI-DEMO", ctx["customer"])
	txn = cart_service.save_cart("Demo Counter", [
		{"site_connection": "ASFSL-DEMO", "item_code": "DEMO-SEED", "qty": 2},
		{"site_connection": "ASFSL-DEMO", "item_code": "DEMO-FERT", "qty": 1},
		{"site_connection": "ASFSL-DEMO", "item_code": "DEMO-SOIL", "qty": 1},
		{"site_connection": "SAI-DEMO", "item_code": "DEMO-SEED", "qty": 3},
		{"site_connection": "SAI-DEMO", "item_code": "DEMO-SPRAY", "qty": 1},
	], customer=ctx["customer"])
	frappe.db.commit()
	step(5, "Products from both sites in one cart", txn.sites_involved == "ASFSL-DEMO, SAI-DEMO", f"{txn.name}: {len(txn.items)} lines")
	step(6, "Cashier selects a customer (mapped on both businesses)", txn.customer == ctx["customer"], txn.customer_name)

	preview = checkout_service.prepare(txn.name)
	step(7, "POS validates prices, stock and business rules (each site drafts and prices its invoice)", preview["ready"],
		"; ".join(f"{s['site_connection']}: draft {s['remote_invoice']} net {s['net_total']} tax {s['total_taxes']} total {s['grand_total']}" + (f" ERROR {s['error']}" if s["error"] else "") for s in preview["sites"]))
	if not preview["ready"]:
		return

	status = checkout_service.confirm(txn.name, preview["preview_hash"], request_id=frappe.generate_hash(length=12))
	frappe.db.commit()
	step(8, "Cashier confirms checkout", status["status"] == "Completed", status["status"])

	si = {b["site_connection"]: invoices_with_marker(b["batch"]) for b in status["batches"]}
	ok9 = all(len(v) == 1 and v[0]["docstatus"] == 1 for v in si.values()) and si["ASFSL-DEMO"][0]["company"] == ctx["c1"] and si["SAI-DEMO"][0]["company"] == ctx["c2"]
	step(9, "A separate submitted Sales Invoice on each site (its own company)", ok9,
		"; ".join(f"{k}: {v[0]['name']} ({v[0]['company']}, {v[0]['grand_total']})" for k, v in si.items() if v))

	doc = frappe.get_doc("Sanvidhi POS Transaction", txn.name)
	step(10, "POS stores both invoice references", all(v[0]["name"] in (doc.invoice_references or "") for v in si.values()), doc.invoice_references)

	receipt = get_receipt(doc)
	step(11, "One consolidated customer-facing receipt", len(receipt["businesses"]) == 2 and receipt["notes"],
		f"businesses={[b['invoice'] for b in receipt['businesses']]}, payable={receipt['totals_by_currency']}")

	listed = frappe.get_all("Sanvidhi POS Transaction", filters={"name": txn.name, "status": "Completed"}, pluck="name")
	step(12, "Transaction history shows the completed transaction", listed == [txn.name], txn.name)

	# 13. one remote failure -> partial completion
	txn2 = cart_service.save_cart("Demo Counter", [
		{"site_connection": "ASFSL-DEMO", "item_code": "DEMO-SEED", "qty": 1},
		{"site_connection": "SAI-DEMO", "item_code": "DEMO-SPRAY", "qty": 1},
	], customer=ctx["customer"])
	frappe.db.commit()
	p2 = checkout_service.prepare(txn2.name)
	set_encrypted_password("Sanvidhi Site Connection", "SAI-DEMO", "wrong-secret-for-failure-test", "api_secret")
	frappe.db.commit()
	st2 = checkout_service.confirm(txn2.name, p2["preview_hash"], request_id=frappe.generate_hash(length=12))
	frappe.db.commit()
	b2 = {b["site_connection"]: b for b in st2["batches"]}
	step(13, "Simulated SAI failure gives Partially Completed", st2["status"] == "Partially Completed"
		and b2["ASFSL-DEMO"]["status"] == "Submitted" and b2["SAI-DEMO"]["status"] == "Failed",
		f"ASFSL={b2['ASFSL-DEMO']['remote_invoice']} submitted; SAI error: {b2['SAI-DEMO']['last_error']}")

	asfsl_before = invoices_with_marker(b2["ASFSL-DEMO"]["batch"])
	set_encrypted_password("Sanvidhi Site Connection", "SAI-DEMO", ctx["secret"], "api_secret")
	frappe.db.commit()
	st3 = retry_service.retry_transaction(txn2.name)
	frappe.db.commit()
	asfsl_after = invoices_with_marker(b2["ASFSL-DEMO"]["batch"])
	sai_after = invoices_with_marker(b2["SAI-DEMO"]["batch"])
	step(14, "Retry only the failed site, no duplicates", st3["status"] == "Completed" and len(asfsl_after) == 1
		and [i["name"] for i in asfsl_after] == [i["name"] for i in asfsl_before] and len(sai_after) == 1 and sai_after[0]["docstatus"] == 1,
		f"ASFSL invoices for batch: {[i['name'] for i in asfsl_after]}; SAI invoices for batch: {[(i['name'], i['docstatus']) for i in sai_after]}")

	# 15. returns route to the original invoices
	lines = {(l["site_connection"], l["item_code"]): l for l in return_service.returnable_lines(txn.name)}
	ret = return_service.create_return(txn.name, [
		{"original_item": lines[("ASFSL-DEMO", "DEMO-SEED")]["original_item"], "qty": 1},
		{"original_item": lines[("SAI-DEMO", "DEMO-SPRAY")]["original_item"], "qty": 1},
	])
	frappe.db.commit()
	rp = checkout_service.prepare(ret.name)
	rs = checkout_service.confirm(ret.name, rp["preview_hash"], request_id=frappe.generate_hash(length=12)) if rp["ready"] else {"status": "not ready", "batches": []}
	frappe.db.commit()
	credit = {b["site_connection"]: invoices_with_marker(b["batch"]) for b in rs["batches"]}
	original = {k: v[0]["name"] for k, v in si.items()}
	ok15 = rs["status"] == "Completed" and all(
		len(v) == 1 and v[0]["is_return"] and v[0]["return_against"] == original[k] and v[0]["docstatus"] == 1 for k, v in credit.items())
	step(15, "Returns route to their original remote invoices", ok15,
		"; ".join(f"{k}: {v[0]['name']} against {v[0]['return_against']}" for k, v in credit.items() if v) or str(rp.get("sites")))
	frappe.db.commit()


try:
	run()
except Exception:
	frappe.db.rollback()
	traceback.print_exc()
finally:
	passed = sum(1 for r in RESULTS if r[2])
	print(f"\nRESULT {passed}/{len(RESULTS)} steps passed")
	frappe.destroy()
