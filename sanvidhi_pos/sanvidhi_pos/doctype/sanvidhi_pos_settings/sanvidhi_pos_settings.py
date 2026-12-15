# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt

from sanvidhi_pos.utils.validators import HOST_RE


class SanvidhiPOSSettings(Document):
	def validate(self):
		self.default_request_timeout = min(max(cint(self.default_request_timeout) or 20, 1), 120)
		self.default_max_retry_attempts = min(max(cint(self.default_max_retry_attempts), 0), 20)
		self.draft_expiry_minutes = min(max(cint(self.draft_expiry_minutes) or 30, 5), 24 * 60)
		self.product_cache_ttl_minutes = min(max(cint(self.product_cache_ttl_minutes) or 60, 5), 7 * 24 * 60)
		self.sync_page_size = min(max(cint(self.sync_page_size) or 200, 20), 1000)

		seen = set()
		for row in self.trusted_hosts:
			host = (row.host or "").strip().lower().rstrip(".")
			if any(ch in host for ch in "/:@ \\"):
				frappe.throw(_("Trusted host must be a hostname only, without scheme, port or path: {0}").format(row.host))
			if not HOST_RE.match(host):
				frappe.throw(_("Trusted host {0} is not a valid hostname.").format(row.host))
			if host in seen:
				frappe.throw(_("Trusted host {0} is listed twice.").format(host))
			seen.add(host)
			row.host = host

		seen_denominations = set()
		for row in self.cash_denominations:
			value = flt(row.denomination, 2)
			if value <= 0:
				frappe.throw(_("Row {0}: a cash denomination must be greater than zero.").format(row.idx))
			key = (row.currency_type, value)
			if key in seen_denominations:
				frappe.throw(_("Row {0}: {1} {2} is listed twice.").format(row.idx, value, _(row.currency_type)))
			seen_denominations.add(key)
			row.denomination = value
		if self.cash_denominations and not any(row.enabled for row in self.cash_denominations):
			frappe.throw(_("Enable at least one cash denomination."))

		seen_methods = set()
		for row in self.payment_methods:
			if row.mode_of_payment in seen_methods:
				frappe.throw(_("Row {0}: payment method {1} is listed twice.").format(row.idx, row.mode_of_payment))
			seen_methods.add(row.mode_of_payment)
			if row.enabled and not frappe.db.get_value("Mode of Payment", row.mode_of_payment, "enabled"):
				frappe.throw(_("Row {0}: Mode of Payment {1} is disabled in ERPNext.").format(row.idx, row.mode_of_payment))
		if self.payment_methods and not any(row.enabled for row in self.payment_methods):
			frappe.throw(_("Enable at least one payment method."))

		if self.allow_insecure_http_for_trusted_hosts and not frappe.conf.developer_mode:
			frappe.msgprint(_("Plain HTTP is ignored on this site because developer mode is off."), indicator="orange")
