// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// The API key and secret are Password fields: the browser only ever sees a mask, never the values.

frappe.ui.form.on("Sanvidhi Site Connection", {
	refresh(frm) {
		frm.set_intro("");
		if (frm.is_new()) {
			frm.set_intro(__("Use a dedicated integration user on the business site with only the permissions Sanvidhi POS needs (read Items, Prices, Bins, Customers; create and submit Sales Invoices). Save, then Test Connection."), "blue");
			return;
		}
		const color = { Connected: "green", Failed: "red" }[frm.doc.connection_status] || "gray";
		frm.dashboard.set_headline_alert(
			`<span class="indicator ${color}">${frappe.utils.escape_html(__(frm.doc.connection_status || "Not Tested"))}</span>` +
			(frm.doc.last_connection_test ? ` <span class="text-muted">${__("tested")} ${comment_when(frm.doc.last_connection_test)}</span>` : "")
		);
		const is_admin = frappe.user.has_role(["System Manager", "Sanvidhi POS Administrator"]);
		const can_manage = is_admin || frappe.user.has_role("Sanvidhi POS Manager");
		if (can_manage) {
			frm.add_custom_button(__("Test Connection"), () => {
				if (frm.is_dirty()) return frappe.msgprint(__("Save the connection before testing it."));
				frappe.call({
					method: "sanvidhi_pos.api.connections.test_connection",
					args: { site_connection: frm.doc.name },
					freeze: true,
					freeze_message: __("Testing {0}…", [frappe.utils.escape_html(frm.doc.site_name)]),
				}).then((r) => {
					show_report(r.message);
					frm.reload_doc();
				});
			}).addClass("btn-primary");
			frm.add_custom_button(__("Synchronise Products"), () => {
				frappe.call({ method: "sanvidhi_pos.api.connections.sync_products", args: { site_connection: frm.doc.name, background: 1 } }).then(() =>
					frappe.show_alert({ message: __("Product synchronisation started in the background."), indicator: "blue" })
				);
			}, __("Actions"));
		}
		if (is_admin) {
			frm.add_custom_button(__("Revoke Credentials"), () => {
				frappe.confirm(__("Delete the stored API key and secret and disable this connection? Also revoke the key on the business site itself."), () =>
					frm.call("revoke_credentials").then(() => frm.reload_doc())
				);
			}, __("Actions"));
		}
		frm.add_custom_button(__("Operation Log"), () => frappe.set_route("List", "Sanvidhi Operation Log", { site_connection: frm.doc.name }), __("Actions"));
	},
});

function show_report(result) {
	const esc = frappe.utils.escape_html;
	const rows = (result.checks || []).map((c) => {
		const icon = !c.ok ? "❌" : c.warning ? "⚠️" : "✅";
		return `<tr><td style="width:28px">${icon}</td><td><b>${esc(c.label)}</b></td><td class="text-muted">${esc(c.message || "")}</td></tr>`;
	}).join("");
	frappe.msgprint({
		title: result.ok ? __("Connection OK") : __("Connection failed"),
		indicator: result.ok ? "green" : "red",
		message: `<table class="table table-sm">${rows}</table><p class="text-muted small">${__("The test only reads from the business site. It creates no documents.")}</p>`,
		wide: true,
	});
}
