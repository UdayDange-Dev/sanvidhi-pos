// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Sanvidhi POS Home: today's POS activity and the health of each connected business.
// Counts are local POS figures. Money figures are invoice totals reported by each business, shown
// per currency and never added across currencies.
//
// The API returns raw values (dates as "YYYY-MM-DD HH:MM:SS", numbers, plain text). All formatting
// happens here, and every value is escaped before it is placed in HTML.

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
		const can_sell = frappe.user.has_role(["Sanvidhi POS Cashier", "Sanvidhi POS Manager", "Sanvidhi POS Administrator", "System Manager"]);
		this.$body = $(`<div class="spos-dashboard">
			<div class="spos-dash-header">
				<div class="spos-dash-brand">
					<img src="/assets/sanvidhi_pos/images/sanvidhi-pos-logo.svg" alt="">
					<div><h2>${__("Sanvidhi POS")}</h2><p>${__("One Checkout. Multiple Businesses. One Experience.")}</p></div>
				</div>
				<div class="spos-dash-actions">
					<span class="spos-muted spos-dash-updated"></span>
					<button class="btn btn-default btn-sm spos-refresh">${frappe.utils.icon("refresh", "sm")} ${__("Refresh")}</button>
					${can_sell ? `<button class="btn btn-primary btn-sm spos-open-terminal">${frappe.utils.icon("monitor", "sm")} ${__("Open POS Terminal")}</button>` : ""}
				</div>
			</div>
			<div class="spos-dash"></div>
		</div>`).appendTo(page.main);
		this.$body.find(".spos-refresh").on("click", () => this.load());
		this.$body.find(".spos-open-terminal").on("click", () => frappe.set_route("spos-terminal"));
		this.load();
	}

	async load() {
		const S = this.S;
		const $dash = this.$body.find(".spos-dash");
		let d;
		try {
			d = await S.get("pos.get_dashboard");
		} catch (e) {
			$dash.html(S.empty_state(__("You do not have access to Sanvidhi POS. Ask an administrator for a POS role."), "lock"));
			return;
		}
		this.$body.find(".spos-dash-updated").html(__("Updated {0}", [S.when(d.generated_at)]));
		$dash.html(`
			<div class="spos-muted spos-dash-scope">${d.scope === "mine" ? __("Your activity today") : __("All counters today")}</div>
			<div class="spos-kpi-grid">${this.kpis(d)}</div>
			<div class="spos-dash-row">
				<section class="spos-card spos-panel">
					<header><h5>${__("Today's Invoices by Business")}</h5></header>
					${this.site_totals(d)}
					<div class="spos-note">${__("Each business's own invoice totals, per currency, as reported by its ERPNext. They are not one company's revenue.")}</div>
				</section>
				<section class="spos-card spos-panel">
					<header><h5>${__("Connected Businesses")}</h5></header>
					${this.sites(d)}
				</section>
			</div>
			<section class="spos-card spos-panel">
				<header><h5>${__("Recent Transactions")}</h5>
					<a class="spos-link" href="/desk/spos-transactions">${__("View all")}</a></header>
				${this.recent(d)}
			</section>`);
		$dash.find("[data-txn]").on("click", (e) => frappe.set_route("spos-transactions", $(e.currentTarget).attr("data-txn")));
		$dash.find("[data-site]").on("click", (e) => frappe.set_route("Form", "Sanvidhi Site Connection", $(e.currentTarget).attr("data-site")));
	}

	kpis(d) {
		const S = this.S;
		const L = d.local || {};
		const card = (label, value_html, sub, cls = "") => `<div class="spos-card spos-kpi ${cls}">
			<div class="spos-kpi-label" title="${S.esc(label)}">${S.esc(label)}</div>
			<div class="spos-kpi-value">${value_html}</div>
			<div class="spos-kpi-sub">${sub ? S.esc(sub) : "&nbsp;"}</div></div>`;
		const sales = d.sales_by_currency || [];
		const sales_html = sales.length
			? sales.map((s) => `<div class="spos-kpi-money">${S.money(s.amount, s.currency)}</div>`).join("")
			: S.money(0, frappe.boot.sysdefaults && frappe.boot.sysdefaults.currency);
		return [
			card(__("Sales Today"), sales_html, __("{0} transactions · as invoiced, net of returns", [L.transactions_today || 0]), sales.length > 1 ? "is-multi" : ""),
			card(__("Completed Transactions"), S.esc(L.completed || 0), __("All businesses invoiced")),
			card(__("Partially Completed"), S.esc(L.partially_completed || 0), __("Some invoices still missing"), L.partially_completed ? "is-warn" : ""),
			card(__("Failed Transactions"), S.esc(L.failed || 0), __("No invoice could be created"), L.failed ? "is-alert" : ""),
			card(__("Invoices Created"), S.esc(L.invoices_submitted || 0), L.invoice_in_progress ? __("{0} in progress", [L.invoice_in_progress]) : __("Today, on all businesses")),
			card(__("Open Invoice Failures"), S.esc(d.open_failures || 0), d.open_failures ? __("Retry from Invoice Recovery") : __("Nothing to recover"), d.open_failures ? "is-alert" : ""),
		].join("");
	}

	site_totals(d) {
		const S = this.S;
		if (!(d.site_totals || []).length) return S.empty_state(__("No invoices yet today."), "file");
		return `<div class="spos-table-wrap"><table class="spos-table spos-table-fixed spos-min-400">
			<colgroup><col style="width:28%"><col style="width:18%"><col style="width:27%"><col style="width:27%"></colgroup>
			<thead><tr><th>${__("Business")}</th><th class="text-right">${__("Invoices")}</th>
				<th class="text-right">${__("Sales")}</th><th class="text-right">${__("Returns")}</th></tr></thead>
			<tbody>${d.site_totals.map((s) => `<tr>
				<td class="spos-ellipsis">${S.site_badge(s.site_name, s.site_connection)}</td>
				<td class="text-right">${S.esc(s.invoices)}</td>
				<td class="text-right">${S.money(s.sales, s.currency)}</td>
				<td class="text-right">${s.returns ? S.money(-Math.abs(s.returns), s.currency) : "—"}</td></tr>`).join("")}</tbody></table></div>`;
	}

	sites(d) {
		const S = this.S;
		if (!(d.sites || []).length) return S.empty_state(__("No business site is configured yet."), "link");
		return `<div class="spos-table-wrap"><table class="spos-table spos-table-fixed spos-min-560">
			<colgroup><col style="width:20%"><col style="width:20%"><col style="width:19%"><col style="width:15%"><col style="width:14%"><col style="width:12%"></colgroup>
			<thead><tr><th>${__("Business")}</th><th>${__("Company")}</th><th>${__("Connection")}</th><th>${__("Last Test")}</th>
				<th title="${__("Last successful product synchronisation")}">${__("Last Sync")}</th><th>${__("Invoicing")}</th></tr></thead>
			<tbody>${d.sites.map((s) => `<tr class="spos-click" data-site="${S.esc(s.name)}">
				<td class="spos-ellipsis">${S.site_badge(s.site_name, s.name)}</td>
				<td class="spos-ellipsis" title="${S.esc(s.company)}">${S.text(s.company)}</td>
				<td>${S.indicator(s.connection_status || "Not Tested")}</td>
				<td class="spos-muted">${S.when(s.last_connection_test, __("Never"))}</td>
				<td class="spos-muted">${S.when(s.last_successful_sync, __("Never"))}</td>
				<td>${s.invoice_creation_enabled ? S.indicator("On") : `<span class="spos-muted">${__("Off")}</span>`}</td></tr>`).join("")}</tbody></table></div>`;
	}

	recent(d) {
		const S = this.S;
		if (!(d.recent_transactions || []).length) return S.empty_state(__("No transactions yet."), "list");
		const refs = (t) => (t.invoice_references || "").split(",").map((r) => r.trim()).filter(Boolean);
		const sites = (t) => (t.sites_involved || "").split(",").map((r) => r.trim()).filter(Boolean);
		return `<div class="spos-table-wrap"><table class="spos-table spos-table-fixed spos-min-760">
			<colgroup><col style="width:15%"><col style="width:17%"><col style="width:14%"><col style="width:16%"><col style="width:16%"><col style="width:11%"><col style="width:11%"></colgroup>
			<thead><tr><th>${__("Transaction")}</th><th>${__("Customer")}</th><th>${__("Date")}</th><th>${__("Businesses")}</th>
				<th>${__("Invoices")}</th><th class="text-right">${__("Amount")}</th><th class="text-right">${__("Status")}</th></tr></thead>
			<tbody>${d.recent_transactions.map((t) => `<tr class="spos-click" data-txn="${S.esc(t.name)}">
				<td><b>${S.esc(t.name)}</b>${t.is_return ? `<div class="spos-muted">${__("Return")}</div>` : ""}</td>
				<td class="spos-ellipsis" title="${S.esc(t.customer_name || "")}">${S.esc(t.customer_name || __("Walk-in"))}</td>
				<td class="spos-muted" title="${S.datetime(t.posting_datetime)}">${S.when(t.posting_datetime)}</td>
				<td>${sites(t).length ? sites(t).map((s) => S.site_badge(s, s)).join(" ") : "—"}</td>
				<td class="spos-muted spos-refs">${refs(t).length ? refs(t).map((r) => `<div class="spos-ellipsis" title="${S.esc(r)}">${S.esc(r)}</div>`).join("") : "—"}</td>
				<td class="text-right">${t.invoice_references ? S.money(t.invoice_total, t.currency) : "—"}</td>
				<td class="text-right">${S.indicator(t.status)}</td></tr>`).join("")}</tbody></table></div>`;
	}
}
