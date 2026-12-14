// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// POS Counter Management: POS counters (terminals), open counter sessions with live drawer figures, and closed sessions
// with their cash differences for review. Cash drawer tracking only: no settlement between businesses.

frappe.pages["spos-counters"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("POS Counter Management"), single_column: true });
	$(wrapper).find(".layout-main-section").addClass("spos-page");
	frappe.breadcrumbs.add("Sanvidhi POS");
	frappe.require(["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"], () => {
		frappe.require("/assets/sanvidhi_pos/js/sanvidhi_pos/counter.js", () => {
			wrapper.view = new SposCounters(page);
		});
	});
};

frappe.pages["spos-counters"].on_page_show = function (wrapper) {
	wrapper.view && wrapper.view.load();
};

class SposCounters {
	constructor(page) {
		this.page = page;
		this.S = window.spos;
		this.S.nav_buttons(page, "spos-counters");
		page.set_secondary_action(__("Refresh"), () => this.load());
		this.$body = $(`<div class="spos-dashboard">
			<div class="spos-note">${__("Physical cash at each counter: opening float, cash sales, cash in and out, refunds, and the count at closing. UPI, card and other non-cash payments are shown but never counted as drawer cash. This is not settlement between businesses.")}</div>
			<div class="spos-kpi-grid spos-counter-kpis"></div>
			<section class="spos-card spos-panel"><header><h5>${__("Open Counters")}</h5></header><div class="spos-active"></div></section>
			<section class="spos-card spos-panel"><header><h5>${__("POS Counters")}</h5></header><div class="spos-terminals"></div></section>
			<section class="spos-card spos-panel"><header><h5>${__("Latest Closings")}</h5>
				<label class="checkbox-inline spos-muted" style="margin:0"><input type="checkbox" class="spos-only-issues"> ${__("Only discrepancies or pending review")}</label></header>
				<div class="spos-closed"></div></section>
		</div>`).appendTo(page.main);
		this.$body.find(".spos-only-issues").on("change", () => this.render_closed());
		this.$body.on("click", "[data-session]", (e) => {
			e.preventDefault();
			this.S.counter.show_session($(e.currentTarget).attr("data-session"), () => this.load());
		});
		this.$body.on("click", "[data-open-terminal]", async (e) => {
			const $t = $(e.currentTarget);
			const r = await this.S.counter.open_dialog($t.attr("data-open-terminal"), $t.attr("data-terminal-name"), frappe.boot.sysdefaults.currency);
			if (r) this.load();
		});
		this.load();
	}

	async load() {
		const S = this.S;
		try {
			this.data = await S.get("counters.counter_overview");
		} catch (e) {
			this.$body.find(".spos-active").html(S.empty_state(__("You do not have access to counter management."), "lock"));
			return;
		}
		const d = this.data;
		const kpi = (label, value, sub, cls = "") => `<div class="spos-card spos-kpi ${cls}"><div class="spos-kpi-label" title="${S.esc(label)}">${S.esc(label)}</div>
			<div class="spos-kpi-value">${value}</div><div class="spos-kpi-sub">${sub ? S.esc(sub) : "&nbsp;"}</div></div>`;
		this.$body.find(".spos-counter-kpis").html([
			kpi(__("Open Counters"), S.esc(d.active.length), d.scope === "mine" ? __("Yours") : __("All POS counters")),
			kpi(__("Expected Cash in Drawers"), this.sum_html(d.active, "expected_cash"), __("Open counters, live")),
			kpi(__("Cash Sales (Open)"), this.sum_html(d.active, "cash_sales"), __("Counted drawer cash")),
			kpi(__("Cash Out (Open)"), this.sum_html(d.active, "cash_out"), __("Including petty cash")),
			kpi(__("Pending Review"), S.esc(d.pending_review), __("Closed sessions"), d.pending_review ? "is-warn" : ""),
			kpi(__("Discrepancies"), S.esc(d.discrepancies), __("Beyond tolerance {0}", [format_currency(d.tolerance, frappe.boot.sysdefaults.currency)]), d.discrepancies ? "is-alert" : ""),
		].join(""));
		this.render_active();
		this.render_terminals();
		this.render_closed();
	}

	sum_html(rows, key) {
		const by = {};
		rows.forEach((r) => (by[r.currency] = (by[r.currency] || 0) + flt(r[key])));
		const entries = Object.entries(by);
		return entries.length ? entries.map(([c, a]) => `<div>${this.S.money(a, c)}</div>`).join("") : "—";
	}

	terminal_name(name) {
		const t = (this.data.terminals || []).find((x) => x.name === name);
		return t ? t.terminal_name : name;
	}

	render_active() {
		const S = this.S;
		const rows = this.data.active;
		if (!rows.length) return this.$body.find(".spos-active").html(S.empty_state(__("No counter is open."), "lock"));
		this.$body.find(".spos-active").html(`<div class="spos-session-cards">${rows.map((s) => `
			<div class="spos-card spos-session-card">
				<div class="spos-session-head"><div><h5>${S.esc(this.terminal_name(s.terminal))}</h5>
					<div class="spos-muted">${S.esc(s.cashier_name)} · ${__("opened")} ${S.when(s.opening_datetime)}</div></div>${S.indicator("Open")}</div>
				<div class="spos-kv">
					<span>${__("Opening cash")}</span><span>${S.money(s.opening_cash, s.currency)}</span>
					<span>${__("Cash sales")}</span><span>${S.money(s.cash_sales, s.currency)}</span>
					<span>${__("Cash in")}</span><span>${S.money(s.cash_in, s.currency)}</span>
					<span>${__("Cash out")}</span><span>${S.money(-s.cash_out, s.currency)}</span>
					<span>${__("Cash refunds")}</span><span>${S.money(-s.cash_refunds, s.currency)}</span>
					${flt(s.adjustments) ? `<span>${__("Adjustments")}</span><span>${S.money(s.adjustments, s.currency)}</span>` : ""}
					<span class="spos-kv-total">${__("Expected cash")}</span><span class="spos-kv-total">${S.money(s.expected_cash, s.currency)}</span>
				</div>
				<div class="spos-muted" style="margin-top:8px">${__("Non-cash payments: {0}", [S.money(s.non_cash_total, s.currency)])}</div>
				<div style="margin-top:10px"><button class="btn btn-default btn-sm" data-session="${S.esc(s.name)}">${__("Open {0}", [S.esc(s.name)])}</button></div>
			</div>`).join("")}</div>`);
	}

	render_terminals() {
		const S = this.S;
		const rows = this.data.terminals;
		if (!rows.length) return this.$body.find(".spos-terminals").html(S.empty_state(__("No POS counter is configured. Create one under POS Counters."), "monitor"));
		const can_sell = frappe.user.has_role(["Sanvidhi POS Cashier", "Sanvidhi POS Manager", "Sanvidhi POS Administrator", "System Manager"]);
		this.$body.find(".spos-terminals").html(`<div class="spos-table-wrap"><table class="spos-table spos-table-fixed spos-min-560">
			<colgroup><col style="width:24%"><col style="width:20%"><col style="width:18%"><col style="width:20%"><col style="width:18%"></colgroup>
			<thead><tr><th>${__("POS Counter")}</th><th>${__("POS Profile")}</th><th>${__("Location")}</th><th>${__("Session")}</th><th></th></tr></thead><tbody>
			${rows.map((t) => `<tr><td><b>${S.esc(t.terminal_name)}</b><div class="spos-muted">${S.esc(t.name)}</div></td>
				<td class="spos-ellipsis">${S.text(t.pos_profile)}</td><td class="spos-ellipsis">${S.text(t.location)}</td>
				<td>${t.open_sessions.length ? t.open_sessions.map((n) => `<a href="#" data-session="${S.esc(n)}">${S.esc(n)}</a>`).join("<br>") : `<span class="spos-muted">${t.require_counter_session ? __("Closed") : __("No session required")}</span>`}</td>
				<td class="text-right">${can_sell ? `<button class="btn btn-xs btn-default" data-open-terminal="${S.esc(t.name)}" data-terminal-name="${S.esc(t.terminal_name)}">${__("Open Counter")}</button>` : ""}</td></tr>`).join("")}
			</tbody></table></div>`);
	}

	render_closed() {
		const S = this.S;
		if (!this.data) return;
		const only = this.$body.find(".spos-only-issues").is(":checked");
		const rows = this.data.closed.filter((c) => !only || c.discrepancy || c.review_status === "Pending Review");
		if (!rows.length) return this.$body.find(".spos-closed").html(S.empty_state(only ? __("No discrepancies or sessions waiting for review.") : __("No closed counter sessions yet."), "check"));
		this.$body.find(".spos-closed").html(`<div class="spos-table-wrap"><table class="spos-table spos-table-fixed spos-min-760">
			<colgroup><col style="width:16%"><col style="width:16%"><col style="width:13%"><col style="width:13%"><col style="width:13%"><col style="width:16%"><col style="width:13%"></colgroup>
			<thead><tr><th>${__("Session")}</th><th>${__("POS Counter / Cashier")}</th><th>${__("Closed")}</th><th class="text-right">${__("Expected")}</th>
				<th class="text-right">${__("Counted")}</th><th class="text-right">${__("Variance")}</th><th class="text-right">${__("Review")}</th></tr></thead><tbody>
			${rows.map((c) => `<tr class="spos-click" data-session="${S.esc(c.name)}"><td><b>${S.esc(c.name)}</b></td>
				<td class="spos-ellipsis">${S.esc(this.terminal_name(c.terminal))}<div class="spos-muted spos-ellipsis">${S.esc(c.cashier_name)}</div></td>
				<td class="spos-muted">${S.when(c.closing_datetime)}</td>
				<td class="text-right">${S.money(c.expected_cash, c.currency)}</td><td class="text-right">${S.money(c.counted_cash, c.currency)}</td>
				<td class="text-right">${S.counter.variance_html(c.adjusted_variance, c.currency)}</td>
				<td class="text-right">${S.indicator(c.review_status || "Pending Review")}</td></tr>`).join("")}
			</tbody></table></div>`);
	}
}
