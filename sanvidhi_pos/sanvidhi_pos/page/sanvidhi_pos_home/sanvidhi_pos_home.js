// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Sanvidhi POS Home: today's POS activity and the health of each connected business.
// Counts are local POS figures. Money figures are invoice totals reported by each business, shown
// per business and per currency, never added up into one "company" figure.

frappe.pages["sanvidhi-pos-home"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Sanvidhi POS"), single_column: true });
	$(wrapper).find(".layout-main-section").addClass("spos-page");
	frappe.breadcrumbs.add("Sanvidhi POS");
	frappe.require(["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"], () => {
		wrapper.home = new SposHome(page);
	});
};

frappe.pages["sanvidhi-pos-home"].on_page_show = function (wrapper) {
	wrapper.home && wrapper.home.load();
};

class SposHome {
	constructor(page) {
		this.page = page;
		this.S = window.spos;
		this.S.nav_buttons(page, "sanvidhi-pos-home");
		if (frappe.user.has_role(["Sanvidhi POS Cashier", "Sanvidhi POS Manager", "Sanvidhi POS Administrator", "System Manager"])) {
			page.set_primary_action(__("Open POS Terminal"), () => frappe.set_route("spos-terminal"), "monitor");
		}
		page.set_secondary_action(__("Refresh"), () => this.load());
		this.$body = $(`<div>
			<div class="spos-hero">
				<img src="/assets/sanvidhi_pos/images/sanvidhi-pos-logo.svg" alt="">
				<div><h2>${__("Sanvidhi POS")}</h2><p>${__("One Checkout. Multiple Businesses. One Experience.")}</p></div>
			</div>
			<div class="spos-dash"></div>
		</div>`).appendTo(page.main);
		this.load();
	}

	async load() {
		const S = this.S;
		let d;
		try {
			d = await S.get("pos.get_dashboard");
		} catch (e) {
			this.$body.find(".spos-dash").html(S.empty_state(__("You do not have access to Sanvidhi POS. Ask an administrator for a POS role."), "lock"));
			return;
		}
		const L = d.local;
		const kpi = (value, label, cls = "") => `<div class="spos-card spos-kpi ${cls}"><div class="spos-kpi-value">${S.esc(value)}</div><div class="spos-kpi-label">${S.esc(label)}</div></div>`;
		const site_totals = (d.site_totals || []).length
			? `<table class="spos-table"><thead><tr><th>${__("Business")}</th><th>${__("Currency")}</th><th class="text-right">${__("Invoices")}</th>
				<th class="text-right">${__("Sales (as invoiced)")}</th><th class="text-right">${__("Returns")}</th></tr></thead><tbody>
				${d.site_totals.map((s) => `<tr><td>${S.site_badge(s.site_name, s.site_connection)}</td><td>${S.esc(s.currency || "")}</td>
					<td class="text-right">${S.esc(s.invoices)}</td><td class="text-right">${S.money(s.sales, s.currency)}</td>
					<td class="text-right">${s.returns ? S.money(-Math.abs(s.returns), s.currency) : "—"}</td></tr>`).join("")}</tbody></table>`
			: S.empty_state(__("No invoices yet today."));
		const sites = (d.sites || []).length
			? `<table class="spos-table"><thead><tr><th>${__("Business")}</th><th>${__("Company")}</th><th>${__("Connection")}</th><th>${__("Last test")}</th><th>${__("Products synced")}</th><th>${__("Invoicing")}</th></tr></thead><tbody>
				${d.sites.map((s) => `<tr class="spos-click" data-site="${S.esc(s.name)}"><td>${S.site_badge(s.site_name, s.name)}</td><td>${S.esc(s.company)}</td>
					<td>${S.indicator(s.connection_status)}</td><td class="spos-muted">${S.esc(s.last_connection_test ? comment_when(s.last_connection_test) : __("never"))}</td>
					<td class="spos-muted">${S.esc(s.last_successful_sync ? comment_when(s.last_successful_sync) : __("never"))}</td>
					<td>${s.invoice_creation_enabled ? __("On") : `<span class="spos-muted">${__("Off")}</span>`}</td></tr>`).join("")}</tbody></table>`
			: S.empty_state(__("No business site is configured yet."), "link");
		const recent = (d.recent_transactions || []).length
			? `<table class="spos-table">${d.recent_transactions.map((t) => `<tr class="spos-click" data-txn="${S.esc(t.name)}"><td><b>${S.esc(t.name)}</b>
				<div class="spos-muted">${S.esc(t.customer_name || __("Walk-in"))} · ${S.datetime(t.posting_datetime)}</div></td>
				<td class="text-right">${t.invoice_references ? S.money(t.invoice_total, t.currency) : ""}</td><td class="text-right">${S.indicator(t.status)}</td></tr>`).join("")}</table>`
			: S.empty_state(__("No transactions yet."));
		const invoices = (d.recent_invoices || []).length
			? `<table class="spos-table">${d.recent_invoices.map((b) => `<tr class="spos-click" data-txn="${S.esc(b.transaction)}"><td><b>${S.esc(b.remote_invoice)}</b>
				<div class="spos-muted">${S.esc(b.site_connection)} · ${S.esc(b.transaction)}${b.batch_type === "Return" ? " · " + __("credit note") : ""}</div></td>
				<td class="text-right">${S.money(b.grand_total, b.currency)}</td></tr>`).join("")}</table>`
			: S.empty_state(__("No invoices yet."));

		this.$body.find(".spos-dash").html(`
			<div class="spos-muted" style="margin-bottom:8px">${d.scope === "mine" ? __("Your activity today") : __("All counters today")}</div>
			<div class="spos-grid spos-kpis">
				${kpi(L.transactions_today, __("Sales today"))}
				${kpi(L.completed, __("Completed"))}
				${kpi(L.partially_completed, __("Partially completed"), L.partially_completed ? "is-warn" : "")}
				${kpi(L.failed, __("Failed"), L.failed ? "is-alert" : "")}
				${kpi(L.invoices_submitted, __("Invoices created"))}
				${kpi(d.open_failures, __("Open invoice failures"), d.open_failures ? "is-alert" : "")}
			</div>
			<div class="spos-grid" style="grid-template-columns:repeat(auto-fit,minmax(380px,1fr));margin-top:16px">
				<div class="spos-card"><h5>${__("Today's invoices by business")}</h5>${site_totals}
					<div class="spos-note">${__("Each business's own invoice totals, per currency. They are not one company's revenue and are not added together.")}</div></div>
				<div class="spos-card"><h5>${__("Connected businesses")}</h5>${sites}</div>
				<div class="spos-card"><h5>${__("Recent transactions")}</h5>${recent}</div>
				<div class="spos-card"><h5>${__("Recent invoice references")}</h5>${invoices}</div>
			</div>`);
		this.$body.find("[data-txn]").on("click", (e) => frappe.set_route("spos-transactions", $(e.currentTarget).attr("data-txn")));
		this.$body.find("[data-site]").on("click", (e) => frappe.set_route("Form", "Sanvidhi Site Connection", $(e.currentTarget).attr("data-site")));
	}
}
