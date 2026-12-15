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
			frm.add_custom_button(__("Set Payment Accounts"), () => set_payment_accounts(frm), __("Actions"));
			frm.add_custom_button(__("Revoke Credentials"), () => {
				frappe.confirm(__("Delete the stored API key and secret and disable this connection? Also revoke the key on the business site itself."), () =>
					frm.call("revoke_credentials").then(() => frm.reload_doc())
				);
			}, __("Actions"));
		}
		frm.add_custom_button(__("Operation Log"), () => frappe.set_route("List", "Sanvidhi Operation Log", { site_connection: frm.doc.name }), __("Actions"));
	},
});

// Map each payment method to an account of this company, chosen from the business site (read-only call).
// Nothing is mapped until the administrator saves; the server checks every account again.
async function set_payment_accounts(frm) {
	if (frm.is_dirty()) return frappe.msgprint(__("Save the connection first."));
	const r = await frappe.call({ method: "sanvidhi_pos.api.connections.payment_account_options", type: "GET", args: { site_connection: frm.doc.name },
		freeze: true, freeze_message: __("Reading accounts from {0}…", [frappe.utils.escape_html(frm.doc.site_name)]) });
	const o = r.message;
	const pick = (list, type) => [""].concat(list.filter((x) => (x.type === "Cash" || x.account_type === "Cash") === type).map((x) => x.name)).join("\n");
	const fields = [{ fieldtype: "HTML", options: `<p class="text-muted">${__("Suggestions come from the Mode of Payment settings of the business site. Leave a method empty if it is not used.")}</p>` }];
	o.methods.forEach((x, i) => {
		const now = (frm.doc.payment_accounts || []).find((a) => a.mode_of_payment === x.mode_of_payment) || {};
		fields.push({ fieldtype: "Section Break", label: __(x.mode_of_payment) },
			{ fieldtype: "Select", fieldname: `mode_${i}`, label: __("Mode on Business Site"), options: pick(o.modes, x.is_cash), default: now.remote_mode_of_payment || x.suggested_mode || "" },
			{ fieldtype: "Column Break" },
			{ fieldtype: "Select", fieldname: `account_${i}`, label: x.is_cash ? __("Cash Account") : __("Bank Account"), options: pick(o.accounts, x.is_cash), default: now.remote_account || x.suggested_account || "" });
	});
	const d = new frappe.ui.Dialog({
		title: __("Payment Accounts · {0}", [frm.doc.company]), size: "large", fields, primary_action_label: __("Check and Save"),
		primary_action: async (v) => {
			const half = o.methods.filter((x, i) => !v[`mode_${i}`] !== !v[`account_${i}`]).map((x) => __(x.mode_of_payment));
			if (half.length) return frappe.msgprint(__("Choose both the mode and the account for: {0}", [half.join(", ")]));
			frm.clear_table("payment_accounts");
			o.methods.forEach((x, i) => v[`account_${i}`] && frm.add_child("payment_accounts", { mode_of_payment: x.mode_of_payment, remote_mode_of_payment: v[`mode_${i}`], remote_account: v[`account_${i}`] }));
			frm.refresh_field("payment_accounts");
			await frm.save();
			d.hide();
		},
	});
	d.show();
}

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
