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
		this.$body = $(`<div class="spos-stack">
			<div class="spos-note">${__("Physical cash at each counter: opening float, cash sales, cash in and out, refunds, and the count at closing. UPI, card and other non-cash payments are shown but never counted as drawer cash. This is not settlement between businesses.")}</div>
			<div class="spos-kpi-grid spos-counter-kpis"></div>
			<section class="spos-card spos-panel"><header><h5>${__("Open Counters")} <span class="spos-count is-info spos-n-active"></span></h5></header><div class="spos-active"></div></section>
			<section class="spos-card spos-panel"><header><h5>${__("POS Counters")} <span class="spos-count is-info spos-n-terminals"></span></h5></header><div class="spos-terminals"></div></section>
			<section class="spos-card spos-panel"><header><h5>${__("Latest Closings")}</h5>
				<div class="spos-panel-tools"><label class="spos-check"><input type="checkbox" class="spos-only-issues"> ${__("Only discrepancies or pending review")}</label></div></header>
				<div class="spos-closed"></div></section>
		</div>`).appendTo(page.main);
		this.$body.find(".spos-only-issues").on("change", () => this.load_closed(false));
		this.$body.on("click", ".spos-closed .spos-load-more", (e) => {
			$(e.currentTarget).prop("disabled", true);
			this.load_closed(true);
		});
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
		const n = (v) => S.esc(format_number(v || 0, null, 0));
		this.$body.find(".spos-counter-kpis").html([
			S.kpi_card({ label: __("Open Counters"), value_html: n(d.active.length), icon: "store", sub: d.scope === "mine" ? __("Yours") : __("All POS counters") }),
			S.kpi_card({ label: __("Expected Cash in Drawers"), value_html: this.sum_html(d.active, "expected_cash"), icon: "wallet", sub: __("Open counters, live") }),
			S.kpi_card({ label: __("Cash Sales (Open)"), value_html: this.sum_html(d.active, "cash_sales"), icon: "receipt-indian-rupee", sub: __("Counted drawer cash") }),
			S.kpi_card({ label: __("Cash Out (Open)"), value_html: this.sum_html(d.active, "cash_out"), icon: "arrows-up-from-line", sub: __("Including petty cash") }),
			S.kpi_card({ label: __("Pending Review"), value_html: n(d.pending_review), icon: "calendar-clock", sub: __("Closed sessions"),
				state: d.pending_review ? "warn" : "", state_label: d.pending_review ? __("Review needed") : "" }),
			S.kpi_card({ label: __("Discrepancies"), value_html: n(d.discrepancies), icon: "triangle-alert",
				sub: __("Beyond tolerance {0}, not yet reviewed", [format_currency(d.tolerance, frappe.boot.sysdefaults.currency)]),
				state: d.discrepancies ? "alert" : "", state_label: d.discrepancies ? __("Check variance") : "" }),
		].join(""));
		this.$body.find(".spos-n-active").text(d.active.length);
		this.$body.find(".spos-n-terminals").text((d.terminals || []).length);
		this.render_active();
		this.render_terminals();
		// first page of closings comes with the overview; with the filter on, ask the server for the filtered list
		this.closed = { rows: d.closed, more: d.closed_more };
		if (this.$body.find(".spos-only-issues").is(":checked")) this.load_closed(false);
		else this.render_closed();
	}

	sum_html(rows, key) {
		const by = {};
		rows.forEach((r) => (by[r.currency] = (by[r.currency] || 0) + flt(r[key])));
		const entries = Object.entries(by);
		if (!entries.length) return this.S.money(0, frappe.boot.sysdefaults.currency);
		return entries.length === 1 ? this.S.money(entries[0][1], entries[0][0]) : entries.map(([c, a]) => `<div class="spos-kpi-money">${this.S.money(a, c)}</div>`).join("");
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
				<div class="spos-note">${__("Non-cash payments (not drawer cash): {0}", [S.money(s.non_cash_total, s.currency)])}</div>
				<div class="spos-panel-foot"><button class="btn btn-default btn-sm" data-session="${S.esc(s.name)}">${__("Open {0}", [S.esc(s.name)])}</button></div>
			</div>`).join("")}</div>`);
	}

	render_terminals() {
		const S = this.S;
		const rows = this.data.terminals;
		if (!rows.length) return this.$body.find(".spos-terminals").html(S.empty_state(__("No POS counter is configured. Create one under POS Counters."), "monitor"));
		const can_sell = frappe.user.has_role(["Sanvidhi POS Cashier", "Sanvidhi POS Manager", "Sanvidhi POS Administrator", "System Manager"]);
		this.$body.find(".spos-terminals").html(S.table({
			cols: [{ label: __("POS Counter"), width: "24%" }, { label: __("POS Profile"), width: "20%" }, { label: __("Location"), width: "18%" },
				{ label: __("Session"), width: "20%" }, { label: "", cls: "text-right", width: "18%" }],
			min: 740, fixed: true,
			rows: rows.map((t) => [
				`<b>${S.esc(t.terminal_name)}</b><div class="spos-muted">${S.esc(t.name)}</div>`,
				`<span class="spos-ellipsis">${S.text(t.pos_profile)}</span>`,
				`<span class="spos-ellipsis">${S.text(t.location)}</span>`,
				t.open_sessions.length ? t.open_sessions.map((n) => `<a href="#" data-session="${S.esc(n)}">${S.esc(n)}</a>`).join("<br>") : `<span class="spos-muted">${t.require_counter_session ? __("Closed") : __("No session required")}</span>`,
				can_sell ? `<button class="btn btn-xs btn-default" data-open-terminal="${S.esc(t.name)}" data-terminal-name="${S.esc(t.terminal_name)}">${__("Open Counter")}</button>` : "",
			]),
		}));
	}

	// Closed sessions are paged and filtered on the server (all sessions, not only the page in the browser).
	async load_closed(more) {
		const seq = more ? this.closed_seq : (this.closed_seq = (this.closed_seq || 0) + 1);
		const only = this.$body.find(".spos-only-issues").is(":checked") ? 1 : 0;
		const have = more && this.closed ? this.closed.rows : [];
		const r = await this.S.get("counters.closed_sessions", { start: have.length, page_length: 30, only_issues: only });
		if (seq !== this.closed_seq) return;
		const seen = new Set(have.map((x) => x.name));
		this.closed = { rows: have.concat(r.rows.filter((x) => !seen.has(x.name))), more: r.has_more };
		this.render_closed();
	}

	render_closed() {
		const S = this.S;
		if (!this.data || !this.closed) return;
		const only = this.$body.find(".spos-only-issues").is(":checked");
		const rows = this.closed.rows;
		if (!rows.length) return this.$body.find(".spos-closed").html(S.empty_state(only ? __("No discrepancies or sessions waiting for review.") : __("No closed counter sessions yet."), "check"));
		this.$body.find(".spos-closed").html(S.table({
			cols: [{ label: __("Session"), width: "16%" }, { label: __("POS Counter / Cashier"), width: "18%" }, { label: __("Closed"), width: "13%" },
				{ label: __("Expected"), cls: "text-right", width: "13%" }, { label: __("Counted"), cls: "text-right", width: "13%" },
				{ label: __("Variance"), cls: "text-right", width: "14%" }, { label: __("Review"), cls: "text-right", width: "13%" }],
			min: 960, fixed: true,
			row_attr: (i) => `class="spos-click" tabindex="0" data-session="${S.esc(rows[i].name)}"`,
			rows: rows.map((c) => [
				`<b>${S.esc(c.name)}</b>`,
				`<span class="spos-ellipsis">${S.esc(this.terminal_name(c.terminal))}</span><div class="spos-muted spos-ellipsis">${S.esc(c.cashier_name)}</div>`,
				`<span class="spos-muted">${S.when(c.closing_datetime)}</span>`,
				S.money(c.expected_cash, c.currency),
				S.money(c.counted_cash, c.currency),
				S.counter.variance_html(c.adjusted_variance, c.currency),
				S.indicator(c.review_status || "Pending Review"),
			]),
		}) + (this.closed.more ? `<div class="spos-panel-foot"><button class="btn btn-default btn-sm spos-load-more">${__("Load more")}</button></div>` : ""));
	}
}
