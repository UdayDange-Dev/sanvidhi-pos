// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt

frappe.listview_settings["Sanvidhi POS Transaction"] = {
	add_fields: ["status", "is_return"],
	get_indicator(doc) {
		const colors = { Draft: "gray", Pending: "orange", Processing: "blue", Completed: "green", "Partially Completed": "orange",
			Failed: "red", Cancelled: "gray", "Return Pending": "purple" };
		return [__(doc.status), colors[doc.status] || "gray", "status,=," + doc.status];
	},
};
