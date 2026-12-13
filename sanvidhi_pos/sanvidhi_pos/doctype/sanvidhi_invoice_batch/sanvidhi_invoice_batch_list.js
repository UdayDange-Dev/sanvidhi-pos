// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt

frappe.listview_settings["Sanvidhi Invoice Batch"] = {
	add_fields: ["status"],
	get_indicator(doc) {
		const colors = { Pending: "orange", "Draft Created": "blue", Submitting: "blue", Submitted: "green", Failed: "red", Discarded: "gray" };
		return [__(doc.status), colors[doc.status] || "gray", "status,=," + doc.status];
	},
};
