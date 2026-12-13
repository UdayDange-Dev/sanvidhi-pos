// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Transactions are changed only through the POS services. This form is a read-only record view.

frappe.ui.form.on("Sanvidhi POS Transaction", {
	refresh(frm) {
		frm.disable_save();
		frm.add_custom_button(__("Open in POS"), () => frappe.set_route("spos-transactions", frm.doc.name));
		if (["Completed", "Partially Completed"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Receipt"), () =>
				frappe.require(["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"], () => window.spos.show_receipt(frm.doc.name))
			);
		}
		if (["Partially Completed", "Failed"].includes(frm.doc.status) && frappe.user.has_role(["System Manager", "Sanvidhi POS Administrator", "Sanvidhi POS Manager"])) {
			frm.add_custom_button(__("Retry failed businesses"), () =>
				frappe.call({ method: "sanvidhi_pos.api.transactions.retry_failed", args: { transaction: frm.doc.name }, freeze: true }).then(() => frm.reload_doc())
			);
		}
	},
});
