# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

"""Fill the new normalised-mobile field of existing customers. Only that new field is written; nothing else changes."""

import frappe

from sanvidhi_pos.setup.install import ensure_custom_fields
from sanvidhi_pos.utils.phone import normalize_mobile


def execute():
	ensure_custom_fields()
	for row in frappe.get_all("Customer", filters={"mobile_no": ["is", "set"]}, fields=["name", "mobile_no", "spos_mobile_normalized"]):
		normalized = normalize_mobile(row.mobile_no)
		if normalized != row.spos_mobile_normalized:
			frappe.db.set_value("Customer", row.name, "spos_mobile_normalized", normalized, update_modified=False)
