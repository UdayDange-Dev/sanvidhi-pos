// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt

frappe.listview_settings["Sanvidhi Site Connection"] = {
	add_fields: ["connection_status", "enabled"],
	get_indicator(doc) {
		if (!doc.enabled) return [__("Disabled"), "gray", "enabled,=,0"];
		const colors = { Connected: "green", Failed: "red", "Not Tested": "orange" };
		return [__(doc.connection_status), colors[doc.connection_status] || "gray", "connection_status,=," + doc.connection_status];
	},
};
