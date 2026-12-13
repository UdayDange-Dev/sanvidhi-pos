# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, now_datetime
from frappe.utils.password import remove_encrypted_password

from sanvidhi_pos.utils.audit import log_operation
from sanvidhi_pos.utils.exceptions import SanvidhiPOSError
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

	def on_update(self):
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
