# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""An in-memory stand-in for remote ERPNext sites, used by the automated tests.

It answers the same REST calls Sanvidhi POS makes (`/api/method/...`, `/api/resource/...`) with the
same response shapes and status codes, including token authentication, permission errors, and the
Sales Invoice lifecycle (draft -> submit, delete draft, `make_sales_return`) and Payment Entries, which
change the outstanding amount of their invoice when submitted, as ERPNext does. Prices and an 18% tax
are calculated *here*, on the "site", so the tests can check that the POS only reads them back.

Failures can be injected per method: an error before the call takes effect, or a timeout *after*
it took effect (the outcome-unknown case that idempotency has to survive).

No network access happens: the client's session factory and the DNS resolver are both replaced.
"""

import copy
import json
import re
from contextlib import contextmanager
from datetime import datetime, timedelta
from urllib.parse import unquote, urlsplit

import requests

from sanvidhi_pos.integrations import erpnext_site_client
from sanvidhi_pos.utils import validators

PUBLIC_TEST_IP = "93.184.216.34"
TAX_RATE = 18.0


class FakeResponse:
	def __init__(self, status_code: int, body=None, reason: str = ""):
		self.status_code = status_code
		self._body = body
		self.reason = reason or {200: "OK", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
			417: "Expectation Failed", 500: "Internal Server Error"}.get(status_code, "")

	def json(self):
		if self._body is None:
			raise ValueError("no JSON")
		return self._body


class RemoteError(Exception):
	def __init__(self, status: int, message: str, exc_type: str = "frappe.exceptions.ValidationError"):
		super().__init__(message)
		self.status = status
		self.message = message
		self.exc_type = exc_type

	def response(self):
		return FakeResponse(self.status, {
			"exception": f"{self.exc_type}: {self.message}",
			"_server_messages": json.dumps([json.dumps({"message": self.message})]),
		})


def _match(row: dict, field: str, op: str, value) -> bool:
	actual = row.get(field)
	op = (op or "=").lower()
	if op == "=":
		return actual == value or (actual is not None and value is not None and str(actual) == str(value))
	if op == "!=":
		return actual != value
	if op == "in":
		return actual in (value or [])
	if op == "not in":
		return actual not in (value or [])
	if op == "like":
		# SQL LIKE: only % and _ are wildcards; brackets and everything else are literal.
		regex = "".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in str(value))
		return re.fullmatch(regex, str(actual or ""), flags=re.IGNORECASE | re.DOTALL) is not None
	if op == "is":
		return bool(actual) if value == "set" else not actual
	if op in (">", "<", ">=", "<="):
		if actual is None:
			return False
		return {">": actual > value, "<": actual < value, ">=": actual >= value, "<=": actual <= value}[op]
	raise RemoteError(417, f"Unsupported operator {op}")


def _conditions(filters) -> list[tuple]:
	if not filters:
		return []
	if isinstance(filters, str):
		filters = json.loads(filters)
	out = []
	if isinstance(filters, dict):
		for field, value in filters.items():
			if isinstance(value, (list, tuple)):
				out.append((field, value[0], value[1]))
			else:
				out.append((field, "=", value))
	else:
		for f in filters:
			if len(f) == 4:
				f = f[1:]
			out.append((f[0], f[1], f[2]))
	return out


class FakeSite:
	"""One remote ERPNext site."""

	def __init__(self, host: str, *, company: str, currency: str = "INR", api_key: str = "test-key",
		api_secret: str = "test-secret", user: str = "pos-integration@example.test"):
		self.host = host
		self.company = company
		self.invoice_permissions = {"read": 1, "create": 1, "write": 1, "submit": 1, "delete": 1}
		# Taxes as the site's templates would book them. "single": one 18% row (older tests); "intra": CGST + SGST;
		# "inter": IGST. item_tax_rates: {item_code: rate} like an Item Tax Template (0 = exempt / nil rated).
		self.gst_mode = "single"
		self.item_tax_rates: dict[str, float] = {}
		self.pricing_rules: dict[str, float] = {}  # {item_code: discount %} applied when the POS sends no discount
		self.currency = currency
		self.api_key = api_key
		self.api_secret = api_secret
		self.user = user
		self.warehouse = f"Stores - {company.split()[0][:5].upper()}"
		self.price_list = "Standard Selling"
		self.down = False
		self.denied_doctypes: set[str] = set()
		self.failures: dict[str, list[str]] = {}  # method -> queue of failure modes
		self.calls: list[tuple[str, str]] = []
		self.invoice_seq = 0
		self.payment_seq = 0
		self.on_payment_submit = None
		self.today = "2026-12-15"  # posting date of the next invoice
		self.customer_seq = 0
		# Customers carry ERPNext's `modified` from this clock (one second per change), so incremental reads can be tested.
		self.clock = datetime(2026, 12, 18, 10, 0, 0)
		self.has_gstin = True  # India Compliance's Customer.gstin; False: the field does not exist and asking for it fails
		self.customer_writes: list[dict] = []  # every set_value on a Customer, to check only allowed fields are sent
		self.tables: dict[str, list[dict]] = {
			"Company": [{"name": company, "default_currency": currency}],
			"Warehouse": [{"name": self.warehouse, "company": company, "is_group": 0, "disabled": 0}],
			"Price List": [{"name": self.price_list, "currency": currency, "selling": 1, "enabled": 1}],
			"Item": [],
			"Item Price": [],
			"Bin": [],
			"Item Barcode": [],
			"UOM Conversion Detail": [],
			"Customer": [],
			"Sales Invoice": [],
			"Payment Entry": [],
			"Journal Entry": [],
			"Mode of Payment": [
				{"name": "Cash", "type": "Cash", "enabled": 1, "accounts": [{"company": company, "default_account": "Cash - AST"}]},
				{"name": "Bank", "type": "Bank", "enabled": 1, "accounts": []},
				{"name": "UPI", "type": "Bank", "enabled": 1, "accounts": [{"company": "Other Company", "default_account": "Bank - OTHER"}]},
			],
			"Account": [self._account(*a) for a in (
				("Cash - AST", "Cash"), ("UPI Clearing - AST", "Bank"), ("HDFC - AST", "Bank"), ("USD Bank - AST", "Bank", {"account_currency": "USD"}),
				("Bank Accounts - AST", "Bank", {"is_group": 1}), ("Old Bank - AST", "Bank", {"disabled": 1}),
				("Bank - OTHER", "Bank", {"company": "Other Company"}), ("Sales - AST", "Income Account"))],
			# Promotional schemes (see the pricing rule section below)
			"Pricing Rule": [],
			"Pricing Rule Item Code": [],
			"Pricing Rule Item Group": [],
			"Pricing Rule Brand": [],
			"Item Group": [{"name": "All Item Groups", "parent_item_group": None}, {"name": "Products", "parent_item_group": "All Item Groups"}],
		}
		# The warehouse ERPNext gives a free row when the invoice names none (the item's default), and an override that
		# puts free rows elsewhere whatever the invoice says, to test that the POS notices.
		self.item_default_warehouse = "Stores - DEFAULT"
		self.free_row_warehouse: str | None = None
		self.stock_moves: list[tuple[str, str, float]] = []  # (item, warehouse, signed stock qty), as the stock ledger
		self.pricing_api_calls: list[dict] = []

	def _account(self, name: str, account_type: str, extra: dict | None = None) -> dict:
		return {"name": name, "account_type": account_type, "company": self.company, "is_group": 0, "disabled": 0,
			"account_currency": self.currency, **(extra or {})}

	# ------------------------------------------------------------------ test data helpers

	def add_item(self, code: str, rate: float | None, stock: float = 0, *, name: str | None = None, group: str = "Products",
		uom: str = "Nos", barcode: str | None = None, is_stock_item: int = 1, extra_uoms: dict | None = None, disabled: int = 0,
		brand: str | None = None):
		self.tables["Item"].append({"name": code, "item_name": name or code.title(), "item_group": group, "stock_uom": uom,
			"description": f"<p>{name or code}</p>", "image": f"/files/{code}.png", "is_stock_item": is_stock_item,
			"disabled": disabled, "is_sales_item": 1, "has_variants": 0, "brand": brand})
		if not any(g["name"] == group for g in self.tables["Item Group"]):
			self.tables["Item Group"].append({"name": group, "parent_item_group": "All Item Groups"})
		if rate is not None:
			self.set_price(code, rate)
		self.tables["Bin"].append({"item_code": code, "warehouse": self.warehouse, "actual_qty": float(stock)})
		if barcode:
			self.tables["Item Barcode"].append({"parent": code, "barcode": barcode})
		for extra_uom, factor in (extra_uoms or {}).items():
			self.tables["UOM Conversion Detail"].append({"parent": code, "uom": extra_uom, "conversion_factor": factor})

	def set_price(self, code: str, rate: float):
		self.tables["Item Price"] = [p for p in self.tables["Item Price"] if p["item_code"] != code]
		self.tables["Item Price"].append({"item_code": code, "price_list": self.price_list, "selling": 1, "customer": None,
			"price_list_rate": float(rate), "currency": self.currency, "uom": None, "valid_from": None, "valid_upto": None})

	def set_stock(self, code: str, qty: float, warehouse: str | None = None):
		warehouse = warehouse or self.warehouse
		for b in self.tables["Bin"]:
			if b["item_code"] == code and b["warehouse"] == warehouse:
				b["actual_qty"] = float(qty)
				return
		self.tables["Bin"].append({"item_code": code, "warehouse": warehouse, "actual_qty": float(qty)})

	def stock(self, code: str, warehouse: str | None = None) -> float:
		warehouse = warehouse or self.warehouse
		return next((b["actual_qty"] for b in self.tables["Bin"] if b["item_code"] == code and b["warehouse"] == warehouse), 0.0)

	def add_rule(self, name: str, *, items=(), groups=(), brands=(), **fields) -> dict:
		"""A Pricing Rule as a Promotional Scheme generates it. items/groups/brands: codes, or (code, uom) pairs."""
		apply_on = fields.pop("apply_on", None) or ("Item Code" if items else "Item Group" if groups else "Brand" if brands else "Transaction")
		rule = {"name": name, "title": fields.pop("title", name), "apply_on": apply_on, "selling": 1, "disable": 0,
			"price_or_product_discount": "Price", "rate_or_discount": "Discount Percentage", "priority": None, "company": self.company,
			"min_qty": 0, "max_qty": 0, "min_amt": 0, "max_amt": 0, "discount_percentage": 0, "discount_amount": 0, "rate": 0,
			"same_item": 0, "free_item": None, "free_qty": 0, "free_item_rate": 0, "is_recursive": 0, "recurse_for": 0,
			"round_free_qty": 0, "apply_recursion_over": 0, "valid_from": None, "valid_upto": None, "warehouse": None,
			"applicable_for": None, "customer": None, "apply_discount_on": "Net Total", "coupon_code_based": 0, "mixed_conditions": 0,
			"apply_rule_on_other": None, "for_price_list": None, "promotional_scheme": None, "rule_description": None, **fields}
		self.tables["Pricing Rule"].append(rule)
		for table, field, values in (("Pricing Rule Item Code", "item_code", items), ("Pricing Rule Item Group", "item_group", groups),
				("Pricing Rule Brand", "brand", brands)):
			for v in values:
				code, uom = (v if isinstance(v, (tuple, list)) else (v, None))
				self.tables[table].append({"parent": name, "parenttype": "Pricing Rule", field: code, "uom": uom})
		return rule

	def add_group(self, name: str, parent: str = "All Item Groups"):
		self.tables["Item Group"].append({"name": name, "parent_item_group": parent})

	def tick(self) -> str:
		self.clock += timedelta(seconds=1)
		return self.clock.strftime("%Y-%m-%d %H:%M:%S.%f")

	def add_customer(self, name: str, customer_name: str | None = None, **extra):
		row = {"name": name, "customer_name": customer_name or name, "disabled": extra.get("disabled", 0),
			"mobile_no": extra.get("mobile_no"), "email_id": extra.get("email_id"), "customer_type": extra.get("customer_type", "Individual"),
			"customer_group": extra.get("customer_group", "Commercial"), "territory": extra.get("territory", "Maharashtra"),
			"gstin": extra.get("gstin"), "tax_id": extra.get("tax_id"), "tax_category": extra.get("tax_category"),
			"credit_limit": extra.get("credit_limit", 0), "default_price_list": extra.get("default_price_list"),
			"customer_pos_id": extra.get("customer_pos_id"), "modified": extra.get("modified") or self.tick()}
		self.tables["Customer"].append(row)
		return row

	def customer(self, name: str) -> dict:
		return next(c for c in self.tables["Customer"] if c["name"] == name)

	def change_customer(self, name: str, **changes) -> dict:
		"""A person edits the customer in this ERPNext: its modified time moves on."""
		row = self.customer(name)
		row.update(changes)
		row["modified"] = self.tick()
		return row

	def created_customers(self) -> list[dict]:
		"""Customers the POS created on this site (seeded ones are not counted)."""
		return [c for c in self.tables["Customer"] if c["name"].startswith("CUST-") and c["name"][5:].isdigit()]

	def fail(self, method: str, *modes: str):
		"""Queue failures for a method: 'error500', 'error417', 'timeout' (before effect),
		'timeout_after' (after effect: outcome unknown), 'down' (connection refused)."""
		self.failures.setdefault(method, []).extend(modes)

	def invoices(self, docstatus: int | None = None, is_return: int | None = None) -> list[dict]:
		rows = self.tables["Sales Invoice"]
		if docstatus is not None:
			rows = [r for r in rows if r["docstatus"] == docstatus]
		if is_return is not None:
			rows = [r for r in rows if int(r.get("is_return") or 0) == is_return]
		return rows

	def entries(self, docstatus: int | None = 1) -> list[dict]:
		return [e for e in self.tables["Payment Entry"] if docstatus is None or e["docstatus"] == docstatus]

	def add_invoice(self, name: str, customer: str, total: float, date: str = "2026-12-01", outstanding: float | None = None, **extra) -> dict:
		"""A submitted invoice that was made in ERPNext, not by the POS."""
		row = {"doctype": "Sales Invoice", "name": name, "docstatus": 1, "company": self.company, "customer": customer, "currency": self.currency,
			"party_account_currency": self.currency, "debit_to": "Debtors - AST", "posting_date": date, "is_return": 0, "grand_total": total, "rounded_total": total,
			"outstanding_amount": total if outstanding is None else outstanding, "remarks": "", "items": [], **extra}
		self.tables["Sales Invoice"].append(row)
		return row

	def add_entry(self, invoice: str, amount: float, name: str | None = None, pays: bool = True, **extra) -> str:
		"""A submitted Payment Entry that someone made in ERPNext by hand. Lowers the outstanding amount, as ERPNext does."""
		inv = self._find_invoice(invoice)
		name = name or f"PE-HAND-{len(self.tables['Payment Entry']) + 1}"
		sign = -1 if inv.get("is_return") else 1
		self.tables["Payment Entry"].append({"name": name, "docstatus": 1, "company": self.company, "payment_type": "Pay" if sign < 0 else "Receive",
			"party": inv["customer"], "posting_date": self.today, "mode_of_payment": "Cash", "reference_no": None, "remarks": "",
			"references": [{"reference_doctype": "Sales Invoice", "reference_name": invoice, "allocated_amount": sign * amount}], **extra})
		if pays:
			inv["outstanding_amount"] = round(inv["outstanding_amount"] - sign * amount, 2)
		return name

	def cancel_entry(self, name: str):
		row = next(e for e in self.tables["Payment Entry"] if e["name"] == name)
		row["docstatus"] = 2
		for ref in row["references"]:
			inv = self._find_invoice(ref["reference_name"])
			inv["outstanding_amount"] = round(inv["outstanding_amount"] + ref["allocated_amount"], 2)

	def add_journal(self, invoice: str, amount: float, name: str) -> str:
		inv = self._find_invoice(invoice)
		self.tables["Journal Entry"].append({"name": name, "docstatus": 1, "company": self.company, "accounts": [
			{"reference_type": "Sales Invoice", "reference_name": invoice, "party": inv["customer"], "credit_in_account_currency": amount},
			{"account": "Cash - AST", "debit_in_account_currency": amount}]})
		inv["outstanding_amount"] = round(inv["outstanding_amount"] - amount, 2)
		return name

	# ------------------------------------------------------------------ transport

	def handle(self, method: str, url: str, params, data, headers):
		if self.down:
			raise requests.exceptions.ConnectionError("connection refused")
		if headers.get("Authorization") != f"token {self.api_key}:{self.api_secret}":
			return FakeResponse(401, {"exc_type": "AuthenticationError", "message": "Invalid credentials"})

		path = urlsplit(url).path
		body = json.loads(data) if data else {}
		if path.startswith("/api/method/"):
			name = path[len("/api/method/"):]
		elif path.startswith("/api/resource/"):
			name = "resource:" + method
		else:
			return FakeResponse(404, {"message": "Not found"})
		self.calls.append((name, method))

		mode = self.failures.get(name, []).pop(0) if self.failures.get(name) else None
		if mode == "down":
			raise requests.exceptions.ConnectionError("connection refused")
		if mode == "timeout":
			raise requests.exceptions.ReadTimeout("read timed out")
		if mode == "error500":
			return FakeResponse(500, {"exception": "Internal error"})
		if mode == "error417":
			return RemoteError(417, "Injected validation failure").response()

		try:
			if name.startswith("resource:"):
				parts = path[len("/api/resource/"):].split("/", 1)
				result = self._get_doc(unquote(parts[0]), unquote(parts[1]))
				response = FakeResponse(200, {"data": result})
			else:
				result = self._method(name, body)
				response = FakeResponse(200, {"message": result})
		except RemoteError as e:
			return e.response()

		if mode == "timeout_after":
			raise requests.exceptions.ReadTimeout("read timed out after the change was applied")
		return response

	# ------------------------------------------------------------------ API

	def _method(self, name: str, body: dict):
		if name == "frappe.auth.get_logged_user":
			return self.user
		if name == "frappe.utils.change_log.get_versions":
			return {"frappe": {"version": "16.65.0"}, "erpnext": {"version": "16.63.0"}}
		if name == "frappe.client.get_list":
			return self._get_list(body)
		if name == "frappe.client.get_doc_permissions":
			return {"permissions": dict(self.invoice_permissions)}
		if name == "frappe.client.insert":
			return self._insert(body["doc"])
		if name == "frappe.client.submit":
			return self._submit(body["doc"])
		if name == "frappe.client.delete":
			return self._delete(body["doctype"], body["name"])
		if name == "frappe.client.set_value":
			return self._set_value(body)
		if name == "erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return":
			return self._make_sales_return(body["source_name"])
		if name == "erpnext.accounts.doctype.pricing_rule.pricing_rule.apply_pricing_rule":
			return self._apply_pricing_rule_api(body)
		raise RemoteError(404, f"Method {name} not found", "frappe.exceptions.DoesNotExistError")

	# ------------------------------------------------------------------ pricing rules (promotional schemes)
	# As ERPNext v16.63 behaves (checked against a real bench, see docs/promotional-schemes.md):
	# - item rules are looked for by Item Code, then Item Group (with its parents), then Brand; the first kind that has
	#   any candidate is used, before quantities are compared;
	# - among the qualifying rules the highest priority wins; two equal ones raise MultiplePricingRuleConflict;
	# - an applied item rule replaces a manual discount on the row; a product rule adds a separate free row;
	# - a Transaction rule looks at the whole invoice and sets its bill discount (or adds a free row).

	def _ancestors(self, group):
		parents = {g["name"]: g.get("parent_item_group") for g in self.tables["Item Group"]}
		out = []
		while group and group not in out:
			out.append(group)
			group = parents.get(group)
		return out

	def _rule_children(self, rule, table, field):
		return [(c[field], c.get("uom")) for c in self.tables[table] if c["parent"] == rule["name"]]

	def _rule_valid(self, rule, customer, warehouse) -> bool:
		if rule.get("disable") or not rule.get("selling"):
			return False
		if rule.get("company") and rule["company"] != self.company:
			return False
		if rule.get("valid_from") and rule["valid_from"] > self.today or rule.get("valid_upto") and rule["valid_upto"] < self.today:
			return False
		if rule.get("warehouse") and rule["warehouse"] != warehouse:
			return False
		if rule.get("applicable_for") == "Customer" and rule.get("customer") != customer:
			return False
		return True

	def _pick(self, rules: list[dict]) -> dict | None:
		if not rules:
			return None
		top = max(int(r.get("priority") or 0) for r in rules)
		best = [r for r in rules if int(r.get("priority") or 0) == top]
		if len(best) > 1:
			raise RemoteError(417, "Multiple Price Rules exists with same criteria, please resolve conflict by assigning priority. "
				f"Price Rules: {', '.join(r['name'] for r in best)}", "erpnext.accounts.doctype.pricing_rule.utils.MultiplePricingRuleConflict")
		return best[0]

	def _item_rule(self, item: dict, uom: str | None, stock_qty: float, customer, warehouse) -> dict | None:
		groups = set(self._ancestors(item.get("item_group")))
		for apply_on, table, field, match in (("Item Code", "Pricing Rule Item Code", "item_code", lambda v: v == item["name"]),
				("Item Group", "Pricing Rule Item Group", "item_group", lambda v: v in groups),
				("Brand", "Pricing Rule Brand", "brand", lambda v: bool(item.get("brand")) and v == item.get("brand"))):
			found = [r for r in self.tables["Pricing Rule"] if r["apply_on"] == apply_on and self._rule_valid(r, customer, warehouse)
				and any(match(v) and (not u or u == uom) for v, u in self._rule_children(r, table, field))]
			if found:
				return self._pick([r for r in found if stock_qty >= float(r.get("min_qty") or 0)
					and (not r.get("max_qty") or stock_qty <= float(r["max_qty"]))])
		return None

	def _free_qty(self, rule: dict, stock_qty: float) -> float:
		qty = float(rule.get("free_qty") or 0) or 1.0
		if rule.get("is_recursive"):
			step = float(rule.get("recurse_for") or 0) or 1.0
			ratio = (stock_qty - float(rule.get("apply_recursion_over") or 0)) / step
			qty = qty * (int(ratio) if rule.get("round_free_qty") else ratio)
		return round(qty, 6)

	def _free_row(self, rule: dict, paid_code: str, qty: float, doc_warehouse) -> dict | None:
		if qty <= 0:
			return None
		code = paid_code if rule.get("same_item") or not rule.get("free_item") else rule["free_item"]
		item = next(i for i in self.tables["Item"] if i["name"] == code)
		rate = float(rule.get("free_item_rate") or 0)
		return {"item_code": code, "item_name": item["item_name"], "qty": qty, "uom": item["stock_uom"], "conversion_factor": 1.0,
			"is_free_item": 1, "rate": rate, "price_list_rate": rate, "discount_percentage": 0, "discount_amount": 0,
			"pricing_rules": rule["name"], "warehouse": self.free_row_warehouse or doc_warehouse or self.item_default_warehouse}

	def _transaction_rule(self, customer, paid: list[dict], warehouse) -> dict | None:
		qty = sum(abs(float(i["qty"])) * float(i.get("conversion_factor") or 1) for i in paid)
		amount = sum(float(i["rate"]) * float(i["qty"]) for i in paid)
		return self._pick([r for r in self.tables["Pricing Rule"] if r["apply_on"] == "Transaction" and self._rule_valid(r, customer, warehouse)
			and qty >= float(r.get("min_qty") or 0) and amount >= float(r.get("min_amt") or 0)])

	def _apply_transaction_rule(self, row: dict) -> None:
		"""At validate: a Transaction rule sets the bill discount (over any manual one) or adds its free row."""
		if row.get("is_return") or row.get("ignore_pricing_rule"):
			return
		paid = [i for i in row["items"] if not i.get("is_free_item")]
		rule = self._transaction_rule(row.get("customer"), paid, row.get("set_warehouse"))
		row["pricing_rules"] = [p for p in row.get("pricing_rules") or [] if p.get("item_code")]
		row["items"] = [i for i in row["items"] if not (i.get("is_free_item") and i.get("_transaction"))]
		if not rule:
			return
		row["pricing_rules"].append({"pricing_rule": rule["name"], "item_code": None, "child_docname": None, "rule_applied": 1})
		if rule["price_or_product_discount"] == "Product":
			free = self._free_row(rule, None, float(rule.get("free_qty") or 1), row.get("set_warehouse"))
			free["_transaction"] = 1
			self._add_rows(row, [free])
			return
		total = round(sum(float(i["rate"]) * float(i["qty"]) for i in row["items"]), 2)
		row["apply_discount_on"] = rule.get("apply_discount_on") or "Net Total"
		row["additional_discount_percentage"] = 0
		if rule["rate_or_discount"] == "Discount Percentage":
			row["discount_amount"] = round(total * float(rule["discount_percentage"]) / 100, 2)
		else:
			row["discount_amount"] = float(rule.get("discount_amount") or 0)

	def _add_rows(self, row: dict, rows: list[dict]) -> None:
		for extra in rows:
			idx = len(row["items"]) + 1
			row["items"].append({**extra, "name": f"{row['name']}-row{idx}", "idx": idx})

	def _apply_pricing_rule_api(self, body: dict) -> list[dict]:
		"""ERPNext's read-only apply_pricing_rule: what each row would get. Nothing is saved."""
		if "Sales Invoice" in self.denied_doctypes or "Customer" in self.denied_doctypes:
			raise RemoteError(403, "Insufficient Permission for Sales Invoice", "frappe.exceptions.PermissionError")
		args = json.loads(body["args"]) if isinstance(body.get("args"), str) else body.get("args") or {}
		doc = json.loads(body["doc"]) if isinstance(body.get("doc"), str) else body.get("doc")
		self.pricing_api_calls.append({"args": args, "doc": doc})
		out = []
		for line in args.get("items") or []:
			item = next((i for i in self.tables["Item"] if i["name"] == line["item_code"]), None)
			if not item:
				raise RemoteError(417, f"Item {line['item_code']} not found")
			stock_qty = float(line.get("stock_qty") or line.get("qty") or 0)
			rule = self._item_rule(item, line.get("uom"), stock_qty, args.get("customer"), line.get("warehouse"))
			if not rule:
				out.append({"pricing_rules": "", "has_pricing_rule": 0, "free_item_data": []})
				continue
			if rule.get("is_recursive") and not doc:
				raise RemoteError(500, "'NoneType' object has no attribute 'items'", "AttributeError")
			answer = {"pricing_rules": json.dumps([rule["name"]]), "has_pricing_rule": 1,
				"price_or_product_discount": rule["price_or_product_discount"], "free_item_data": []}
			if rule["price_or_product_discount"] == "Product":
				free = self._free_row(rule, item["name"], self._free_qty(rule, stock_qty), line.get("warehouse"))
				if free:
					answer["free_item_data"] = [{k: free[k] for k in ("item_code", "item_name", "qty", "uom", "conversion_factor", "rate", "is_free_item", "pricing_rules")}]
			elif rule["rate_or_discount"] == "Discount Percentage":
				answer["discount_percentage"] = float(rule["discount_percentage"])
			elif rule["rate_or_discount"] == "Discount Amount":
				answer["discount_amount"] = float(rule["discount_amount"])
			else:
				answer["price_list_rate"] = float(rule["rate"])
			out.append(answer)
		return out

	def _check_read(self, doctype):
		if doctype in self.denied_doctypes:
			raise RemoteError(403, f"No permission for {doctype}", "frappe.exceptions.PermissionError")
		if doctype not in self.tables:
			raise RemoteError(404, f"DocType {doctype} not found", "frappe.exceptions.DoesNotExistError")

	def _get_list(self, body: dict) -> list[dict]:
		doctype = body["doctype"]
		self._check_read(doctype)
		if doctype == "Customer" and not self.has_gstin and "gstin" in json.dumps(body.get("fields") or []):
			raise RemoteError(417, "Field not permitted in query: gstin", "frappe.exceptions.DataError")
		rows = self.tables[doctype]
		if doctype == "Payment Entry" and "Reference" in json.dumps([body.get("fields"), body.get("filters")]):
			# as the join of ERPNext: one row per reference, a child field is returned under its own name
			rows = [{**e, "reference_doctype": "Sales Invoice", **ref} for e in rows for ref in e.get("references") or []]
		for cond in _conditions(body.get("filters")):
			rows = [r for r in rows if _match(r, *cond)]
		ors = _conditions(body.get("or_filters"))
		if ors:
			rows = [r for r in rows if any(_match(r, *c) for c in ors)]
		for part in reversed([p.split() for p in re.sub(r"`tab[^`]+`\.", "", body.get("order_by") or "").split(",") if p.strip()]):
			if rows and part[0] in rows[0]:
				rows = sorted(rows, key=lambda r: str(r.get(part[0])), reverse=part[-1] == "desc")
		start = int(body.get("limit_start") or 0)
		length = int(body.get("limit_page_length") or 20)
		fields = body.get("fields") or ["name"]
		if isinstance(fields, str):
			fields = json.loads(fields)
		return [{f.split(".")[-1]: copy.deepcopy(r.get(f.split(".")[-1])) for f in fields} for r in rows[start:start + length]]

	def _get_doc(self, doctype: str, name: str) -> dict:
		self._check_read(doctype)
		for r in self.tables[doctype]:
			if r.get("name") == name:
				return copy.deepcopy(r)
		raise RemoteError(404, f"{doctype} {name} not found", "frappe.exceptions.DoesNotExistError")

	def _insert(self, doc: dict) -> dict:
		doctype = doc.get("doctype")
		if doctype in self.denied_doctypes:
			raise RemoteError(403, f"No permission to create {doctype}", "frappe.exceptions.PermissionError")
		if doctype == "Customer":
			self.customer_seq += 1
			if not doc.get("customer_name") or not doc.get("customer_type"):
				raise RemoteError(417, "Customer Name and Customer Type are required")
			row = {"name": f"CUST-{self.customer_seq:04d}", "customer_name": doc["customer_name"], "disabled": 0,
				"mobile_no": doc.get("mobile_no"), "email_id": doc.get("email_id"), "customer_type": doc.get("customer_type"),
				"customer_group": doc.get("customer_group"), "territory": doc.get("territory"),
				"address": doc.get("address") or doc.get("customer_primary_address"), "customer_pos_id": doc.get("customer_pos_id"),
				"gstin": doc.get("gstin"), "tax_id": doc.get("tax_id"), "tax_category": doc.get("tax_category"), "credit_limit": doc.get("credit_limit", 0),
				"customer_details": doc.get("customer_details"), "modified": self.tick(), "inserted": copy.deepcopy(doc)}
			self.tables["Customer"].append(row)
			return copy.deepcopy(row)
		if doctype == "Sales Invoice":
			return copy.deepcopy(self._insert_invoice(doc))
		if doctype == "Payment Entry":
			return copy.deepcopy(self._insert_payment(doc))
		raise RemoteError(417, f"Insert of {doctype} not supported by the fake")

	def _insert_payment(self, doc: dict) -> dict:
		self._check_payment(doc)
		self.payment_seq += 1
		refund = doc["payment_type"] == "Pay"
		bank = next(a for a in self.tables["Account"] if a["name"] == (doc["paid_from"] if refund else doc["paid_to"]))
		# as ERPNext: the party side is the receivable in the company currency, the other side the account's own
		currencies = {"paid_from_account_currency": bank["account_currency"] if refund else self.currency,
			"paid_to_account_currency": self.currency if refund else bank["account_currency"]}
		row = {**copy.deepcopy(doc), **currencies, "name": f"ACC-PAY-{self.payment_seq:05d}", "docstatus": 0}
		self.tables["Payment Entry"].append(row)
		return row

	def _check_payment(self, doc: dict):
		refund = doc["payment_type"] == "Pay"
		bank = doc["paid_from"] if refund else doc["paid_to"]
		account = next((a for a in self.tables["Account"] if a["name"] == bank), None)
		if doc.get("company") != self.company or not account or account["company"] != self.company:
			raise RemoteError(417, "Account does not belong to the company")
		if account["account_type"] == "Bank" and not (doc.get("reference_no") and doc.get("reference_date")):
			raise RemoteError(417, "Reference No and Reference Date is mandatory for Bank transaction")
		for ref in doc["references"]:
			inv = self._find_invoice(ref["reference_name"])
			if inv["docstatus"] != 1 or inv["customer"] != doc["party"]:
				raise RemoteError(417, f"{inv['name']} is not submitted or belongs to another customer")
			amount, left = ref["allocated_amount"], inv["outstanding_amount"]
			if (amount < 0) != refund or abs(amount) > abs(left) + 0.001 or amount * left <= 0:
				raise RemoteError(417, "Allocated Amount cannot be greater than outstanding amount.")

	def _submit_payment(self, name: str) -> dict:
		row = next(e for e in self.tables["Payment Entry"] if e["name"] == name)
		if row["docstatus"] != 0:
			raise RemoteError(417, "Cannot edit a submitted document", "frappe.exceptions.DocstatusTransitionError")
		self._check_payment(row)
		for ref in row["references"]:
			inv = self._find_invoice(ref["reference_name"])
			inv["outstanding_amount"] = round(inv["outstanding_amount"] - ref["allocated_amount"], 2)
		row["docstatus"] = 1
		if self.on_payment_submit:  # a test changes what the site keeps (another app, a server script, a concurrent entry)
			self.on_payment_submit(row)
		return copy.deepcopy(row)

	def set_mode_account(self, mode: str, account: str | None, company: str | None = None):
		"""The default account of a Mode of Payment for a company, as set on the business site (None removes it)."""
		company = company or self.company
		row = next(m for m in self.tables["Mode of Payment"] if m["name"] == mode)
		row["accounts"] = [a for a in row["accounts"] if a["company"] != company] + ([{"company": company, "default_account": account}] if account else [])

	def _insert_invoice(self, doc: dict) -> dict:
		if doc.get("company") != self.company:
			raise RemoteError(417, f"Company {doc.get('company')} not found")
		if not any(c["name"] == doc.get("customer") and not c["disabled"] for c in self.tables["Customer"]):
			raise RemoteError(417, f"Could not find Customer: {doc.get('customer')}")
		if not doc.get("is_return") and any(key in line for line in doc.get("items", []) for key in ("rate", "price_list_rate", "amount")):
			raise AssertionError("The POS must never send rates or amounts to a business site.")

		self.invoice_seq += 1
		prefix = "ACC-SINV-RET" if doc.get("is_return") else "ACC-SINV"
		name = f"{prefix}-{self.invoice_seq:05d}"
		items, free_rows, detail = [], [], []
		use_rules = not doc.get("is_return") and not doc.get("ignore_pricing_rule")
		for idx, line in enumerate(doc.get("items") or [], start=1):
			item = next((i for i in self.tables["Item"] if i["name"] == line["item_code"] and not i["disabled"]), None)
			if not item:
				raise RemoteError(417, f"Item {line['item_code']} not found")
			extra = {}
			factor = self._factor(item, line.get("uom"))
			warehouse = line.get("warehouse") or doc.get("set_warehouse") or self.item_default_warehouse
			if doc.get("is_return"):
				rate = float(line["rate"]) if "rate" in line else 0.0
			else:
				price = next((p for p in self.tables["Item Price"] if p["item_code"] == line["item_code"]), None)
				if not price:
					raise RemoteError(417, f"Item Price not found for {line['item_code']}")
				plr = round(price["price_list_rate"] * factor, 2)
				rule = self._item_rule(item, line.get("uom"), float(line["qty"]) * factor, doc.get("customer"), warehouse) if use_rules else None
				pct = line.get("discount_percentage")
				per_unit = None
				rules_text = ""
				if rule:
					rules_text = json.dumps([rule["name"]])
					detail.append({"pricing_rule": rule["name"], "item_code": item["name"], "child_docname": f"{name}-row{idx}", "rule_applied": 1})
					if rule["price_or_product_discount"] == "Product":
						free_rows.append(self._free_row(rule, item["name"], self._free_qty(rule, float(line["qty"]) * factor), doc.get("set_warehouse")))
					elif rule["rate_or_discount"] == "Discount Percentage":  # replaces whatever the POS asked for
						pct, per_unit = float(rule["discount_percentage"]), None
					elif rule["rate_or_discount"] == "Discount Amount":
						pct, per_unit = 0.0, float(rule["discount_amount"]) * factor
					else:
						plr, pct, per_unit = round(float(rule["rate"]) * factor, 2), 0.0, 0.0
				elif line["item_code"] in self.pricing_rules:
					# The older, simpler stand-in some tests use: marked as ruled, applied only without a POS discount.
					rules_text = '["PRLE-0001"]'
					if pct is None and line.get("discount_amount") is None:
						pct = self.pricing_rules[line["item_code"]]
				pct = float(pct or 0)
				if per_unit is None:
					per_unit = round(plr * pct / 100, 2) if pct else float(line.get("discount_amount") or 0)
				rate = round(plr - per_unit, 2)
				extra = {"price_list_rate": plr, "discount_percentage": pct, "discount_amount": per_unit, "pricing_rules": rules_text}
			items.append({**line, **extra, "name": f"{name}-row{idx}", "idx": idx, "item_name": item["item_name"], "rate": rate,
				"warehouse": warehouse, "conversion_factor": factor})
		row = {"is_return": 0, **doc, "name": name, "docstatus": 0, "currency": self.currency, "items": items, "party_account_currency": self.currency,
			"debit_to": "Debtors - AST", "posting_date": self.today}
		if not doc.get("is_return"):
			row["pricing_rules"] = detail
		self._add_rows(row, [f for f in free_rows if f])
		self._apply_transaction_rule(row)
		self._calculate(row)
		self.tables["Sales Invoice"].append(row)
		return row

	def _calculate(self, row: dict) -> None:
		"""ERPNext's order: item discount -> amount -> bill discount on the net total -> taxes per item rate -> totals."""
		items = row["items"]
		for i in items:
			i["amount"] = round(float(i["rate"]) * float(i["qty"]), 2)
			i["net_amount"] = i["amount"]
			i["distributed_discount_amount"] = 0.0
		total = round(sum(i["amount"] for i in items), 2)
		discount = float(row.get("discount_amount") or 0)
		if row.get("additional_discount_percentage"):
			discount = round(total * float(row["additional_discount_percentage"]) / 100, 2)
		if discount:
			if row.get("apply_discount_on") != "Net Total":
				raise RemoteError(417, "This fake site only applies a bill discount on the Net Total")
			if (total >= 0 and discount > total) or (total < 0 and discount < total):
				raise RemoteError(417, f"Additional Discount Amount ({discount}) cannot exceed the total before such discount ({total})")
			given = 0.0
			last = max((n for n, i in enumerate(items) if i["amount"]), default=len(items) - 1)
			for n, i in enumerate(items):
				part = round(discount - given, 2) if n == last else round(discount * i["amount"] / total, 2) if n < last else 0.0
				given = round(given + part, 2)
				i["distributed_discount_amount"] = part
				i["net_amount"] = round(i["amount"] - part, 2)
		net = round(sum(i["net_amount"] for i in items), 2)
		rate_of = lambda i: float(self.item_tax_rates.get(i["item_code"], TAX_RATE))  # noqa: E731
		taxes = []
		if self.gst_mode == "single":
			tax = round(sum(i["net_amount"] * rate_of(i) / 100 for i in items), 2)
			taxes.append({"description": f"GST {TAX_RATE:g}%", "rate": TAX_RATE, "tax_amount": tax})
		else:
			heads = (("CGST", "cgst", 2), ("SGST", "sgst", 2)) if self.gst_mode == "intra" else (("IGST", "igst", 1),)
			for head, kind, split in heads:
				tax = round(sum(i["net_amount"] * rate_of(i) / split / 100 for i in items), 2)
				taxes.append({"description": head, "account_head": f"Output Tax {head} - AST", "gst_tax_type": kind,
					"rate": 0, "tax_amount": tax, "tax_amount_after_discount_amount": tax})
		tax = round(sum(t["tax_amount"] for t in taxes), 2)
		grand = round(net + tax, 2)
		row.update({"total": total, "discount_amount": discount, "net_total": net, "total_taxes_and_charges": tax, "grand_total": grand,
			"rounded_total": round(grand), "outstanding_amount": round(grand), "taxes": taxes})

	def _set_value(self, body: dict) -> dict:
		if body.get("doctype") == "Customer":
			if "Customer" in self.denied_doctypes:
				raise RemoteError(403, "No permission to write Customer", "frappe.exceptions.PermissionError")
			values = body["fieldname"]
			if isinstance(values, str):
				values = json.loads(values)
			self.customer_writes.append({"name": body["name"], "values": copy.deepcopy(values)})
			try:
				row = self.customer(body["name"])
			except StopIteration:
				raise RemoteError(404, f"Customer {body['name']} not found", "frappe.exceptions.DoesNotExistError") from None
			row.update(values)
			row["modified"] = self.tick()
			return copy.deepcopy(row)
		if body.get("doctype") != "Sales Invoice":
			raise RemoteError(417, "Only Sales Invoice is supported by the fake site")
		if not self.invoice_permissions.get("write"):
			raise RemoteError(403, "No permission to write Sales Invoice", "frappe.exceptions.PermissionError")
		row = self._find_invoice(body["name"])
		if row["docstatus"] != 0:
			raise RemoteError(417, "Cannot edit a submitted document", "frappe.exceptions.UpdateAfterSubmitError")
		values = body["fieldname"]
		if isinstance(values, str):
			values = json.loads(values)
		row.update(values)
		self._apply_transaction_rule(row)  # ERPNext re-validates: a bill-level scheme puts its own discount back
		self._calculate(row)
		return copy.deepcopy(row)

	def _factor(self, item: dict, uom: str | None) -> float:
		if not uom or uom == item["stock_uom"]:
			return 1.0
		for u in self.tables["UOM Conversion Detail"]:
			if u["parent"] == item["name"] and u["uom"] == uom:
				return float(u["conversion_factor"])
		raise RemoteError(417, f"UOM {uom} not allowed for {item['name']}")

	def _find_invoice(self, name: str) -> dict:
		for r in self.tables["Sales Invoice"]:
			if r["name"] == name:
				return r
		raise RemoteError(404, f"Sales Invoice {name} not found", "frappe.exceptions.DoesNotExistError")

	def _submit(self, doc: dict) -> dict:
		if doc.get("doctype") == "Payment Entry":
			return self._submit_payment(doc["name"])
		row = self._find_invoice(doc["name"])
		if row["docstatus"] != 0:
			raise RemoteError(417, "Cannot edit a submitted document", "frappe.exceptions.DocstatusTransitionError")
		if row.get("update_stock"):
			sign = 1 if row.get("is_return") else -1
			stock_codes = {i["name"] for i in self.tables["Item"] if i.get("is_stock_item")}
			stock_lines = [line for line in row["items"] if line["item_code"] in stock_codes]
			needed: dict[tuple, float] = {}
			for line in stock_lines:
				key = (line["item_code"], line.get("warehouse") or self.warehouse)
				needed[key] = needed.get(key, 0) + abs(float(line["qty"])) * float(line.get("conversion_factor") or 1)
			for (code, warehouse), qty in needed.items():
				if sign < 0 and self.stock(code, warehouse) < qty - 1e-9:
					raise RemoteError(417, f"{qty} units of {code} needed in Warehouse {warehouse}",
						"erpnext.stock.stock_ledger.NegativeStockError")
			for (code, warehouse), qty in needed.items():
				self.set_stock(code, self.stock(code, warehouse) + sign * qty, warehouse)
				self.stock_moves.append((code, warehouse, sign * qty))
		row["docstatus"] = 1
		if row.get("is_return") and row.get("update_outstanding_for_self", 1) == 0:
			original = self._find_invoice(row["return_against"])
			if abs(row["outstanding_amount"]) <= original["outstanding_amount"]:  # else ERPNext keeps it on the credit note
				original["outstanding_amount"] = round(original["outstanding_amount"] + row["outstanding_amount"], 2)
				row["outstanding_amount"] = 0.0
		return copy.deepcopy(row)

	def _delete(self, doctype: str, name: str):
		row = self._find_invoice(name)
		if row["docstatus"] != 0:
			raise RemoteError(417, "Submitted documents cannot be deleted", "frappe.exceptions.LinkExistsError")
		self.tables["Sales Invoice"].remove(row)
		return None

	def _make_sales_return(self, source_name: str) -> dict:
		src = self._find_invoice(source_name)
		if src["docstatus"] != 1:
			raise RemoteError(417, "Only a submitted invoice can be returned")
		ret = {k: copy.deepcopy(v) for k, v in src.items() if k not in ("name", "docstatus", "items", "taxes")}
		ret.update({"doctype": "Sales Invoice", "is_return": 1, "return_against": source_name, "docstatus": 0, "ignore_pricing_rule": 1})
		ret["items"] = [{"item_code": i["item_code"], "qty": -abs(i["qty"]), "stock_qty": -abs(i["qty"]), "uom": i.get("uom"),
			"warehouse": i.get("warehouse"), "rate": i["rate"], "price_list_rate": i.get("price_list_rate"),
			"discount_percentage": i.get("discount_percentage"), "discount_amount": i.get("discount_amount"),
			"is_free_item": i.get("is_free_item") or 0, "pricing_rules": i.get("pricing_rules") or "",
			"conversion_factor": i.get("conversion_factor"), "sales_invoice_item": i["name"]} for i in src["items"]]
		# As ERPNext v16 does: the whole bill discount is copied, even onto a partial return.
		ret["discount_amount"] = -float(src.get("discount_amount") or 0)
		return ret


class FakeNetwork:
	"""Routes requests by host to fake sites. Installed as the client's session factory."""

	def __init__(self):
		self.sites: dict[str, FakeSite] = {}
		self.requests: list[dict] = []

	def add(self, site: FakeSite) -> FakeSite:
		self.sites[site.host] = site
		return site

	def session(self):
		return _FakeSession(self)


class _FakeSession:
	def __init__(self, network: FakeNetwork):
		self.network = network

	def request(self, method, url, params=None, data=None, headers=None, timeout=None, allow_redirects=True, verify=True):
		assert allow_redirects is False, "redirects must never be followed"
		assert verify is True, "TLS verification must stay on"
		assert timeout, "a timeout is required"
		host = urlsplit(url).hostname
		self.network.requests.append({"method": method, "url": url, "headers": dict(headers or {}), "data": data})
		site = self.network.sites.get(host)
		if site is None:
			raise requests.exceptions.ConnectionError(f"unknown host {host}")
		return site.handle(method, url, params, data, headers or {})


def fake_resolver(addresses: dict[str, str] | None = None, default: str = PUBLIC_TEST_IP):
	"""A getaddrinfo replacement: hosts resolve to `default` unless mapped in `addresses`."""
	addresses = addresses or {}

	def resolve(host, port, *args, **kwargs):
		ip = addresses.get(host, default)
		family = 10 if ":" in ip else 2
		return [(family, 1, 6, "", (ip, port))]

	return resolve


@contextmanager
def fake_network(addresses: dict[str, str] | None = None):
	network = FakeNetwork()
	previous_resolver = validators._resolver
	validators._resolver = fake_resolver(addresses)
	try:
		with erpnext_site_client.session_factory(network.session):
			yield network
	finally:
		validators._resolver = previous_resolver
