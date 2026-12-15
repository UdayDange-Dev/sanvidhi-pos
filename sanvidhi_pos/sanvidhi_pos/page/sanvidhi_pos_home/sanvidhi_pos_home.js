// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Sanvidhi POS Home: the operational dashboard.
//
// Layout: header (brand, date, user and scope, actions) → 8 KPI cards → Quick Access → today's
// invoices by business + connected businesses → recent transactions → grouped workspace links.
//
// Counts are local POS figures. Money figures are invoice totals reported by each business (net of
// credit notes), shown per currency and never added across currencies. What a user sees is scoped on
// the server (a cashier sees their own activity); links and tiles are shown only for pages the user
// can open, and every page checks permissions again on the server.
//
// The API returns raw values. All formatting happens here, and every value is escaped.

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
		// actions sit in Frappe's page head, where every other Sanvidhi POS page has its buttons
		this.$refresh = page.set_secondary_action(__("Refresh"), () => this.load(), "refresh-cw");
		this.$refresh.addClass("spos-refresh");
		if (this.S.can("sell")) page.set_primary_action(__("Open POS Counter"), () => frappe.set_route("spos-terminal"), "store");
		this.$body = $(`<div class="spos-dashboard"><div class="spos-head-slot"></div><div class="spos-dash">
			<div class="spos-loading spos-muted">${__("Loading…")}</div></div></div>`).appendTo(page.main);
		this.$body.on("click", "[data-txn]", (e) => frappe.set_route("spos-transactions", $(e.currentTarget).attr("data-txn")));
		this.$body.on("keydown", "[data-txn]", (e) => e.key === "Enter" && $(e.currentTarget).trigger("click"));
		this.render_head(null);
		this.load();
	}

	render_head(d) {
		const S = this.S;
		const today = frappe.datetime.str_to_user(frappe.datetime.get_today());
		const weekday = moment(frappe.datetime.get_today()).format("dddd");
		const scope = d ? (d.scope === "mine" ? __("Your activity") : __("All counters")) : "";
		const I = (name) => frappe.utils.icon(name, "sm");
		const context = `<span>${I("calendar-days")}${S.esc(weekday)}, <b>${S.esc(today)}</b></span>
			<span>${I("user-round")}${S.esc(frappe.session.user_fullname || frappe.session.user)}${scope ? " · " + S.esc(scope) : ""}</span>
			${d ? `<span class="spos-dash-updated">${I("history")}${__("Updated {0}", [S.when(d.generated_at)])}</span>` : ""}`;
		this.$body.find(".spos-head-slot").html(S.page_head({
			title: __("Sanvidhi POS"), subtitle: __("One Checkout. Multiple Businesses. One Experience."), logo: true, context,
		}));
	}

	async load() {
		if (this.loading) return;
		const S = this.S;
		const $dash = this.$body.find(".spos-dash");
		this.loading = true;
		this.$refresh.prop("disabled", true);
		let d;
		try {
			d = await S.get("pos.get_dashboard");
		} catch (e) {
			$dash.html(S.empty_state(__("You do not have access to Sanvidhi POS. Ask an administrator for a POS role."), "permission"));
			return;
		} finally {
			this.loading = false;
			this.$refresh.prop("disabled", false);
		}
		this.render_head(d);
		$dash.html(`
			${S.section(d.scope === "mine" ? __("Your day at a glance") : __("Today at a glance"), `<div class="spos-kpi-grid">${this.kpis(d)}</div>`)}
			${S.section(__("Quick Access"), `<div class="spos-tiles">${this.tiles(d)}</div>`)}
			<div class="spos-dash-row">
				<section class="spos-card spos-panel">
					<header><h5>${__("Today's Invoices by Business")}</h5></header>
					${this.site_totals(d)}
					<div class="spos-note">${__("Each business's own invoices and credit notes, per currency, as calculated by its ERPNext. They are not one company's revenue and say nothing about settlement between businesses.")}</div>
				</section>
				<section class="spos-card spos-panel">
					<header><h5>${__("Connected Businesses")}</h5>
						${S.can("oversee") ? `<a class="spos-link" href="${S.desk_url("List/Sanvidhi Site Connection")}">${__("Manage")}</a>` : ""}</header>
					${this.sites(d)}
				</section>
			</div>
			<section class="spos-card spos-panel">
				<header><h5>${__("Recent Transactions")}</h5>
					<a class="spos-link" href="${S.desk_url("spos-transactions")}">${__("View all")}</a></header>
				${this.recent(d)}
			</section>
			${S.section(__("Workspace"), `<div class="spos-groups">${this.groups(d)}</div>`)}`);
	}

	kpis(d) {
		const S = this.S;
		const k = d.kpis || {};
		const n = (v) => S.esc(format_number(v || 0, null, 0)); // plain text (frappe.format returns HTML)
		const sales = k.sales_today || [];
		const default_currency = frappe.boot.sysdefaults && frappe.boot.sysdefaults.currency;
		const sales_html = sales.length
			? sales.map((s) => `<div class="${sales.length > 1 ? "spos-kpi-money" : ""}">${S.money(s.amount, s.currency)}</div>`).join("")
			: S.money(0, default_currency);
		const pending = (v) => (v ? "alert" : "ok");
		const connected_all = k.businesses_enabled && k.businesses_connected === k.businesses_enabled;
		const mine = d.scope === "mine";
		return [
			S.kpi_card({
				label: __("Today's Sales"), value_html: sales_html, icon: "receipt-indian-rupee",
				sub: __("{0} invoices · {1} credit notes · as invoiced", [k.invoices_today || 0, k.credit_notes_today || 0]),
				route: "spos-transactions",
			}),
			S.kpi_card({
				label: __("Today's Transactions"), value_html: n(k.transactions_today), icon: "receipt",
				sub: __("{0} completed · confirmed checkouts only", [k.completed_today || 0]), route: "spos-transactions",
			}),
			S.kpi_card({
				label: __("Open POS Counters"), value_html: n(k.open_counters), icon: "store",
				sub: mine ? __("Your open counter sessions") : __("Counter sessions open now"), route: "spos-counters",
			}),
			S.kpi_card({
				label: __("Pending Invoice Recovery"), value_html: n(k.pending_recovery), icon: "history",
				state: pending(k.pending_recovery), state_label: k.pending_recovery ? __("Needs retry") : __("Nothing pending"),
				sub: __("Failed invoice operations"), route: S.can("oversee") ? "spos-recovery" : "spos-transactions",
			}),
			S.kpi_card({
				label: __("Partially Completed"), value_html: n(k.partially_completed), icon: "git-branch",
				state: k.partially_completed ? "warn" : "ok", state_label: k.partially_completed ? __("Action needed") : __("None open"),
				sub: __("Some businesses not invoiced"), route: "spos-transactions", query: { status: "Partially Completed" },
			}),
			S.kpi_card({
				label: __("Failed Operations"), value_html: n(k.failed_operations_today), icon: "circle-x",
				state: pending(k.failed_operations_today), state_label: k.failed_operations_today ? __("Check the log") : __("None today"),
				sub: __("Today, from the operation log"),
				route: S.can("oversee") ? "List/Sanvidhi Operation Log" : null, query: { status: "Failed" },
			}),
			S.kpi_card({
				label: __("Cash Short / Excess"), value_html: n(k.cash_pending_review), icon: "banknote",
				state: k.cash_pending_review ? "warn" : "ok", state_label: k.cash_pending_review ? __("Review needed") : __("Nothing to review"),
				sub: __("Closed sessions pending review: {0}", [k.sessions_pending_review || 0]), route: "spos-counters",
			}),
			S.kpi_card({
				label: __("Connected Businesses"), value_html: `${n(k.businesses_connected)} <span class="spos-muted">/ ${n(k.businesses_enabled)}</span>`, icon: "plug",
				state: !k.businesses_enabled ? "" : connected_all ? "ok" : "warn",
				state_label: !k.businesses_enabled ? "" : connected_all ? __("All connected") : __("{0} not connected", [k.businesses_enabled - k.businesses_connected]),
				sub: k.businesses_enabled ? __("Based on the last connection test") : __("No business site configured"),
				route: S.can("oversee") ? "List/Sanvidhi Site Connection" : null,
			}),
		].join("");
	}

	tiles(d) {
		const S = this.S;
		const k = d.kpis || {};
		const t = [];
		if (S.can("sell")) t.push(S.tile({ label: __("Open POS"), route: "spos-terminal", icon: "store" }));
		if (S.can("sell")) t.push(S.tile({ label: __("Collect Dues"), route: "spos-dues", icon: "hand-coins" }));
		t.push(S.tile({ label: __("Transactions"), route: "spos-transactions", icon: "receipt" }));
		t.push(S.tile({ label: __("Product Browser"), route: "spos-products", icon: "package" }));
		if (S.can("sell")) t.push(S.tile({ label: __("Customers"), route: "spos-customers", icon: "users" }));
		if (S.can("manage")) t.push(S.tile({ label: __("Returns"), route: "spos-returns", icon: "undo-2" }));
		if (S.can("oversee")) t.push(S.tile({ label: __("Invoice Recovery"), route: "spos-recovery", icon: "history", count: k.pending_recovery, count_state: "alert" }));
		t.push(S.tile({ label: __("POS Counters"), route: "List/Sanvidhi POS Terminal", icon: "monitor-dot" }));
		t.push(S.tile({ label: __("Counter Sessions"), route: "List/Sanvidhi POS Counter Session", icon: "calendar-clock", count: k.sessions_pending_review, title: __("Closed sessions pending review") }));
		t.push(S.tile({ label: __("Cash Movements"), route: "List/Sanvidhi POS Cash Movement", icon: "arrow-left-right" }));
		return t.join("");
	}

	groups(d) {
		const S = this.S;
		const k = d.kpis || {};
		const L = (label, route, cond = true, extra = {}) => (cond ? [{ label, route, ...extra }] : []);
		const groups = [
			{ title: __("Operations"), icon: "store", links: [
				...L(__("POS Counter"), "spos-terminal", S.can("sell")),
				...L(__("Collect Dues"), "spos-dues"),
				...L(__("Transactions"), "spos-transactions"),
				...L(__("Product Browser"), "spos-products"),
				...L(__("Customers"), "spos-customers", S.can("sell")),
				...L(__("Returns"), "spos-returns", S.can("manage")),
				...L(__("Invoice Recovery"), "spos-recovery", S.can("oversee"), { count: k.pending_recovery }),
			] },
			{ title: __("Counter & Cash Management"), icon: "banknote", links: [
				...L(__("POS Counters"), "List/Sanvidhi POS Terminal"),
				...L(__("POS Counter Management"), "spos-counters", true, { count: k.cash_pending_review }),
				...L(__("Counter Sessions"), "List/Sanvidhi POS Counter Session"),
				...L(__("Cash Movements"), "List/Sanvidhi POS Cash Movement"),
			] },
			{ title: __("Integrations"), icon: "plug", links: [
				...L(__("ERPNext Site Connections"), "List/Sanvidhi Site Connection", S.can("oversee")),
				...L(__("Customer Mappings"), "List/Sanvidhi Customer Mapping"),
				...L(__("Operation Log"), "List/Sanvidhi Operation Log", S.can("oversee")),
			] },
			{ title: __("Administration"), icon: "settings", links: [
				...L(__("POS Profiles"), "List/Sanvidhi POS Profile"),
				...L(__("POS Settings"), "Form/Sanvidhi POS Settings/Sanvidhi POS Settings", S.can("oversee")),
			] },
			{ title: __("Reports"), icon: "chart-column", links: (SposHome.REPORTS || []).filter((r) => S.can(r.roles)).map((r) => ({ label: __(r.label), route: `query-report/${r.name}` })) },
		];
		return groups.map((g) => S.link_group(g)).join("");
	}

	site_totals(d) {
		const S = this.S;
		if (!(d.site_totals || []).length) return S.empty_state(__("No invoices yet today."), "small-file");
		return `<div class="spos-table-wrap"><table class="spos-table spos-table-fixed spos-min-400">
			<colgroup><col style="width:30%"><col style="width:16%"><col style="width:27%"><col style="width:27%"></colgroup>
			<thead><tr><th>${__("Business")}</th><th class="text-right" title="${__("Invoices / credit notes")}">${__("Docs")}</th>
				<th class="text-right">${__("Sales")}</th><th class="text-right">${__("Net")}</th></tr></thead>
			<tbody>${d.site_totals.map((s) => `<tr>
				<td class="spos-ellipsis">${S.site_badge(s.site_name, s.site_connection)}</td>
				<td class="text-right">${S.esc(s.invoices)}${s.credit_notes ? ` <span class="spos-muted">/ ${S.esc(s.credit_notes)}</span>` : ""}</td>
				<td class="text-right">${S.money(s.sales, s.currency)}</td>
				<td class="text-right" title="${s.returns ? S.esc(__("Credit notes: {0}", [format_currency(s.returns, s.currency)])) : ""}">${S.money(s.net, s.currency)}</td></tr>`).join("")}</tbody></table></div>`;
	}

	sites(d) {
		const S = this.S;
		if (!(d.sites || []).length) {
			return S.empty_state(__("No business site is configured yet."), "integration",
				S.can("manage") ? { label: __("Add a site connection"), route: "List/Sanvidhi Site Connection" } : null);
		}
		return `<div class="spos-table-wrap"><table class="spos-table spos-table-fixed spos-min-560">
			<colgroup><col style="width:20%"><col style="width:19%"><col style="width:18%"><col style="width:14%"><col style="width:14%"><col style="width:15%"></colgroup>
			<thead><tr><th>${__("Business")}</th><th>${__("Company")}</th><th>${__("Connection")}</th><th>${__("Last Test")}</th>
				<th title="${__("Last successful product synchronisation")}">${__("Last Sync")}</th><th>${__("Invoicing")}</th></tr></thead>
			<tbody>${d.sites.map((s) => `<tr>
				<td class="spos-ellipsis">${S.site_badge(s.site_name, s.name)}</td>
				<td class="spos-ellipsis" title="${S.esc(s.company)}">${S.text(s.company)}</td>
				<td>${S.indicator(s.connection_status || "Not Tested")}</td>
				<td class="spos-muted">${S.when(s.last_connection_test, __("Never"))}</td>
				<td class="spos-muted">${S.when(s.last_successful_sync, __("Never"))}</td>
				<td>${s.invoice_creation_enabled ? S.indicator("On") : `<span class="spos-muted">${__("Off")}</span>`}</td></tr>`).join("")}</tbody></table></div>`;
	}

	recent(d) {
		const S = this.S;
		if (!(d.recent_transactions || []).length) {
			return S.empty_state(__("No transactions yet."), "list-alt", S.can("sell") ? { label: __("Open POS Counter"), route: "spos-terminal" } : null);
		}
		const refs = (t) => (t.invoice_references || "").split(",").map((r) => r.trim()).filter(Boolean);
		const sites = (t) => (t.sites_involved || "").split(",").map((r) => r.trim()).filter(Boolean);
		return `<div class="spos-table-wrap"><table class="spos-table spos-table-fixed spos-min-760">
			<colgroup><col style="width:15%"><col style="width:17%"><col style="width:13%"><col style="width:16%"><col style="width:17%"><col style="width:11%"><col style="width:11%"></colgroup>
			<thead><tr><th>${__("Transaction")}</th><th>${__("Customer")}</th><th>${__("Date")}</th><th>${__("Businesses")}</th>
				<th>${__("Invoices")}</th><th class="text-right">${__("Amount")}</th><th class="text-right">${__("Status")}</th></tr></thead>
			<tbody>${d.recent_transactions.map((t) => `<tr class="spos-click" tabindex="0" data-txn="${S.esc(t.name)}">
				<td><b>${S.esc(t.name)}</b>${t.is_return ? `<div class="spos-muted">${__("Return")}</div>` : ""}</td>
				<td class="spos-ellipsis" title="${S.esc(t.customer_name || "")}">${S.esc(t.customer_name || __("Walk-in"))}</td>
				<td class="spos-muted">${S.when(t.confirmed_on || t.posting_datetime)}</td>
				<td>${sites(t).length ? sites(t).map((s) => S.site_badge(s, s)).join(" ") : "—"}</td>
				<td class="spos-muted spos-refs">${refs(t).length ? refs(t).map((r) => `<div class="spos-ellipsis" title="${S.esc(r)}">${S.esc(r)}</div>`).join("") : "—"}</td>
				<td class="text-right">${t.invoice_references ? S.money(t.invoice_total, t.currency) : "—"}</td>
				<td class="text-right">${S.indicator(t.status)}</td></tr>`).join("")}</tbody></table></div>`;
	}
}

// Reports listed under Workspace → Reports. Only reports that exist are listed (filled in when they are added).
SposHome.REPORTS = [];
