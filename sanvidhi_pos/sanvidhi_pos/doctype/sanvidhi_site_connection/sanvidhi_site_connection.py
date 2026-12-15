# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, now_datetime
from frappe.utils.password import remove_encrypted_password

from sanvidhi_pos.integrations import payment_accounts
from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.exceptions import RemoteSiteError, SanvidhiPOSError
from sanvidhi_pos.utils.payment_methods import active as active_methods
from sanvidhi_pos.utils.permissions import ADMIN_ROLES, require_roles
from sanvidhi_pos.utils.validators import check_destination, validate_site_code

# Changing any of these means the last connection test no longer vouches for the configuration.
RETEST_FIELDS = ("base_url", "company", "default_warehouse", "selling_price_list", "walk_in_customer", "taxes_and_charges")


class SanvidhiSiteConnection(Document):
	def autoname(self):
		self.site_code = self._clean_code()
		self.name = self.site_code

	def validate(self):
		self.site_code = self._clean_code()
		try:
			self.base_url = check_destination(self.base_url)
		except SanvidhiPOSError as e:
			frappe.throw(str(e), title=_("Base URL not allowed"))

		self.request_timeout = min(max(cint(self.request_timeout) or 20, 1), 120)
		self.max_retry_attempts = min(max(cint(self.max_retry_attempts), 0), 20)
		self.retry_backoff_minutes = min(max(cint(self.retry_backoff_minutes) or 5, 1), 1440)
		for field in ("company", "default_warehouse", "selling_price_list", "walk_in_customer", "customer_group", "territory", "taxes_and_charges"):
			if self.get(field):
				self.set(field, self.get(field).strip())

		rotated = self._password_changed("api_key") or self._password_changed("api_secret")
		if rotated:
			self.credentials_rotated_on = now_datetime()
		if self.is_new() or rotated or any(self.has_value_changed(f) for f in RETEST_FIELDS):
			self.connection_status = "Not Tested"
			self.verified_host = None
			self.last_test_message = _("Configuration changed. Run Test Connection.") if not self.is_new() else None

		self._check_payment_accounts()
		self._check_posting()

	def _check_posting(self):
		"""Payments are posted only to a tested site on which every POS payment method has a valid account."""
		turned_on = self.post_payments and (self.is_new() or self.has_value_changed("post_payments"))
		if self.is_new() or self.has_value_changed("post_payments"):
			if self.post_payments or not self.is_new():
				require_roles(ADMIN_ROLES)
			self.flags.posting_changed = not self.is_new() or bool(self.post_payments)
		if not self.post_payments:
			return
		if turned_on and self.connection_status != "Connected":
			frappe.throw(_("Run Test Connection before switching on Post Payments to ERPNext."))
		valid = {r.mode_of_payment for r in self.payment_accounts if r.check_status == "Valid"}
		missing = [m["name"] for m in active_methods() if m["name"] not in valid]
		if missing and turned_on:
			frappe.throw(_("Post Payments to ERPNext needs a valid account for every payment method. Missing: {0}").format(", ".join(missing)))

	def _check_payment_accounts(self):
		"""Changed accounts are checked on the business site before they are saved. Without a tested
		connection they stay "Not Checked" until Test Connection. The result columns are never client input."""
		previous = self.get_doc_before_save()
		before = {r.mode_of_payment: r for r in (previous.payment_accounts if previous else [])}
		seen, changed = set(), []
		for row in self.payment_accounts:
			row.remote_mode_of_payment = (row.remote_mode_of_payment or "").strip()
			row.remote_account = (row.remote_account or "").strip()
			if row.mode_of_payment in seen:
				frappe.throw(_("Row {0}: payment method {1} is listed twice.").format(row.idx, row.mode_of_payment))
			seen.add(row.mode_of_payment)
			old = before.get(row.mode_of_payment)
			if old and not self.has_value_changed("company") and (old.remote_mode_of_payment, old.remote_account) == (
				row.remote_mode_of_payment, row.remote_account):
				row.update({f: old.get(f) for f in ("check_status", "check_message", "checked_on")})
			else:
				row.update({"check_status": "Not Checked", "check_message": None, "checked_on": None})
				changed.append(row)
		if not changed or self.connection_status != "Connected":
			return
		try:
			problems = payment_accounts.check_rows(self, changed)
		except RemoteSiteError as e:
			frappe.msgprint(_("The payment accounts could not be checked: {0} Run Test Connection later.").format(e), indicator="orange")
			return
		wrong = [f"{mode}: {problem}" for mode, problem in problems.items() if problem]
		if wrong:
			frappe.throw("<br>".join(frappe.utils.escape_html(w) for w in wrong), title=_("Payment account not valid"))
		for row in changed:
			row.update({"check_status": "Valid", "checked_on": now_datetime()})

	def on_update(self):
		if self.flags.posting_changed:
			log_operation("Payment Posting Switched", "Info", site=self.name, message="on" if self.post_payments else "off")
		if self._password_changed_on_save:
			log_operation("Credentials Rotated", "Info", site=self.name)

	def _clean_code(self) -> str:
		try:
			return validate_site_code(self.site_code)
		except SanvidhiPOSError as e:
			frappe.throw(str(e))

	def _password_changed(self, fieldname: str) -> bool:
		value = self.get(fieldname)
		changed = bool(value) and not self.is_dummy_password(value)
		self._password_changed_on_save = getattr(self, "_password_changed_on_save", False) or changed
		return changed

	@frappe.whitelist()
	def revoke_credentials(self):
		"""Delete the stored API key and secret and disable the connection."""
		require_roles(ADMIN_ROLES)
		for field in ("api_key", "api_secret"):
			remove_encrypted_password(self.doctype, self.name, field)
		self.db_set({"enabled": 0, "connection_status": "Not Tested", "verified_host": None,
			"last_test_message": _("Credentials revoked on {0}.").format(now_datetime())})
		log_operation("Credentials Revoked", "Info", site=self.name)
		return {"revoked": True}
