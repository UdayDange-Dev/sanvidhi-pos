# Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class SanvidhiProductCache(Document):
	"""Read-only copy of one business site's item. Written only by product_service."""


def on_doctype_update():
	# A product is (site, item code): the same code on two sites is two products.
	frappe.db.add_unique("Sanvidhi Product Cache", ["site_connection", "item_code"], constraint_name="unique_site_item")
