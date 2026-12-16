// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Collect Dues (/desk/spos-dues), one customer (/desk/spos-dues/<customer>) and one collection
// (/desk/spos-dues/collection/<name>). Balances are read live from every business; the server shares the payment.

frappe.pages["spos-dues"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Collect Dues"), single_column: true });
	$(wrapper).find(".layout-main-section").addClass("spos-page");
	frappe.breadcrumbs.add("Sanvidhi POS");
	frappe.require(["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"], () => {
		frappe.require("/assets/sanvidhi_pos/js/sanvidhi_pos/counter.js", async () => {
			wrapper.view = new SposDues(page);
			await wrapper.view.start();
			wrapper.view.route();
		});
	});
};

frappe.pages["spos-dues"].on_page_show = function (wrapper) {
	wrapper.view && wrapper.view.ready && wrapper.view.route();
};

class SposDues {
	constructor(page) {
		this.page = page;
		const S = (this.S = window.spos);
		S.nav_buttons(page, "spos-dues");
		this.sells = S.can("sell");
		this.rows = [];
		this.$body = $(`<div class="spos-stack">
			<div class="spos-split is-master" ${this.sells ? "" : "hidden"}>
				<div><section class="spos-card spos-panel"><header><h5>${__("Customer")}</h5></header>
					<label class="spos-field spos-profile-field"><span>${__("POS Profile")}</span><select class="form-control spos-profile" aria-label="${__("POS Profile")}"></select></label>
					<label class="spos-field spos-terminal-field"><span>${__("POS Counter")}</span><select class="form-control spos-terminal" aria-label="${__("POS Counter")}"></select></label>
					<input type="search" class="form-control spos-q" placeholder="${__("Name, mobile or email")}" aria-label="${__("Search customers")}">
					<div class="spos-list"></div></section></div>
				<div><section class="spos-card spos-panel spos-detail"></section></div>
			</div>
			<div class="spos-history"></div></div>`).appendTo(page.main);
		this.$detail = this.$body.find(".spos-detail");
		this.empty();
		this.$body.find(".spos-q").on("input", frappe.utils.debounce(() => this.search(), 250));
		const pick = (e) => frappe.set_route("spos-dues", $(e.currentTarget).attr("data-name"));
		this.$body.on("click", "tr[data-name]", pick).on("keydown", "tr[data-name]", (e) => e.key === "Enter" && pick(e));
		const open = (e) => frappe.set_route("spos-dues", "collection", $(e.currentTarget).attr("data-due"));
		this.$body.on("click", "tr[data-due]", open).on("keydown", "tr[data-due]", (e) => e.key === "Enter" && open(e));
		this.$body.on("click", ".spos-load-more", () => this.history(false));
		this.$body.find(".spos-profile").on("change", async (e) => {
			await this.load_profile(e.currentTarget.value);
			if (this.customer) this.load();
		});
		this.$body.find(".spos-terminal").on("change", (e) => {
			this.terminal = e.currentTarget.value || null;
			localStorage.setItem(this.terminal_key(), this.terminal || "");
		});
		this.$detail.on("click", ".spos-reload", () => this.load());
		this.$detail.on("click", ".spos-collect", () => this.collect());
		const of = (e) => ({ site_connection: $(e.currentTarget).attr("data-site"), invoice: $(e.currentTarget).attr("data-invoice") || null });
		this.$detail.on("click", ".spos-leave-out", (e) => this.leave_out(of(e)));
		this.$detail.on("click", ".spos-take-back", (e) => {
			const x = of(e);
			this.exclude = this.exclude.filter((y) => y.site_connection !== x.site_connection || y.invoice !== x.invoice);
			this.load();
		});
		this.$detail.on("click", ".spos-review-payments", (e) => {
			const x = of(e);
			S.counter.review_payments(x.site_connection, x.invoice, () => this.load());
		});
	}

	// A manager collects without a business or an invoice. The reason is saved on the collection.
	leave_out(x) {
		const S = this.S;
		const b = this.balances.businesses.find((y) => y.site_connection === x.site_connection);
		frappe.prompt([{ fieldtype: "HTML", fieldname: "info", options: `<div class="spos-note">${__("{0} is left out. What the customer pays now is shared without it; what is owed there stays owed.", [`<b>${S.esc(x.invoice || b.site_name)}</b>`])}</div>` },
			{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1 }], (v) => {
			this.exclude = [...this.exclude.filter((y) => y.site_connection !== x.site_connection || (x.invoice && y.invoice !== x.invoice)), { ...x, reason: v.reason }];
			this.load();
		}, __("Leave out"), __("Leave out"));
	}

	empty() {
		this.$detail.html(this.S.empty_state(__("Select a customer to read what they owe each business."), "customer"));
	}

	async start() {
		if (this.sells) {
			await this.load_profile(localStorage.getItem("sanvidhi_pos:profile") || undefined);
			this.search();
		}
		this.ready = true;
	}

	terminal_key() {
		return `sanvidhi_pos:terminal:${frappe.session.user}:${this.profile ? this.profile.name : ""}`;
	}

	async load_profile(name) {
		const S = this.S;
		let ctx;
		try {
			ctx = await S.get("pos.get_pos_context", name ? { pos_profile: name } : {});
		} catch (e) {
			ctx = await S.get("pos.get_pos_context", {});
		}
		const profiles = ctx.profiles || [];
		if (!ctx.profile && profiles.length) ctx = await S.get("pos.get_pos_context", { pos_profile: profiles[0].value || profiles[0].name || profiles[0] });
		this.profile = ctx.profile || null;
		const opt = (value, label, selected) => `<option value="${S.esc(value)}" ${selected ? "selected" : ""}>${S.esc(label)}</option>`;
		this.$body.find(".spos-profile").html(profiles.map((p) => opt(p.value || p.name || p, p.label || p.name || p, this.profile && (p.value || p.name || p) === this.profile.name)).join(""));
		this.$body.find(".spos-profile-field").toggle(profiles.length > 1);
		const terminals = (this.profile && this.profile.terminals) || [];
		const saved = localStorage.getItem(this.terminal_key());
		const t = terminals.find((x) => x.name === saved) || terminals[0];
		this.terminal = t ? t.name : null;
		this.$body.find(".spos-terminal").html(terminals.map((x) => opt(x.name, x.terminal_name, x.name === this.terminal)).join(""));
		this.$body.find(".spos-terminal-field").toggle(terminals.length > 1);
	}

	route() {
		const r = frappe.get_route();
		this.history(true);
		if (r[1] === "collection" && r[2]) return this.show_collection(r[2]);
		const name = r[1];
		if (!this.sells) return;
		if (!name) {
			this.customer = null;
			this.mark();
			return this.empty();
		}
		if (this.customer === name && this.balances) return; // back from a collection: it reloads when it changed something
		this.customer = name;
		this.exclude = [];
		this.mark();
		this.load();
	}

	mark() {
		this.$body.find(".spos-list tr").removeClass("is-active").filter((_, el) => el.dataset.name === this.customer).addClass("is-active");
	}

	async search() {
		const S = this.S;
		const rows = await S.get("customers.search_customers", { query: this.$body.find(".spos-q").val(), limit: 50 });
		this.$body.find(".spos-list").html(rows.length
			? `<table class="spos-table spos-customer-list"><tbody>${rows.map((r) => `<tr class="spos-click" tabindex="0" data-name="${S.esc(r.name)}"><td><b>${S.esc(r.customer_name)}</b>
				<div class="spos-muted spos-ellipsis">${S.esc([r.mobile_no, r.email_id].filter(Boolean).join(" · ")) || "—"}</div></td></tr>`).join("")}</tbody></table>`
			: S.empty_state(__("No customers found."), "customer"));
		this.mark();
	}

	async load() {
		const S = this.S;
		const seq = (this.seq = (this.seq || 0) + 1);
		this.balances = null;
		this.$detail.html(`<div class="spos-empty">${__("Reading the balances from each business…")}</div>`);
		let b;
		try {
			b = await S.get("dues.get_balances", { customer: this.customer, pos_profile: this.profile ? this.profile.name : undefined, exclude: JSON.stringify(this.exclude || []) });
		} catch (e) {
			if (seq === this.seq) this.$detail.html(S.empty_state(__("The balances could not be read."), "triangle-alert") + `<div class="spos-panel-foot"><button class="btn btn-default btn-sm spos-reload">${__("Try again")}</button></div>`);
			return;
		}
		if (seq !== this.seq) return;
		this.balances = b;
		this.render();
		if (window.matchMedia("(max-width: 992px)").matches) this.$detail[0].scrollIntoView({ block: "start" });
	}

	render() {
		const S = this.S;
		const b = this.balances;
		const state = (x) => {
			if (x.state === "left_out") return `<div class="spos-muted">${__("Left out of this collection: {0}", [S.esc(x.reason)])}</div>`;
			if (x.state !== "ok") return `<div class="spos-error-text">${S.esc(x.error)}${x.state === "unavailable" ? "" : ` <a href="/desk/spos-customers">${__("Customers")}</a>`}</div>`;
			return x.invoices.length ? "" : `<div class="spos-muted">${__("Nothing due.")}</div>`;
		};
		const tool = (cls, label, site, invoice) => `<button type="button" class="btn btn-default btn-xs ${cls}" data-site="${S.esc(site)}" data-invoice="${S.esc(invoice || "")}">${label}</button>`;
		const tools = (x, i) => {
			if (!b.can_exclude || x.state !== "ok") return "";
			const out = [];
			if (["reconcile", "left_out"].includes(i.status) && flt(i.unposted)) out.push(tool("spos-review-payments", __("Review payments"), x.site_connection, i.invoice));
			if (i.status === "left_out") out.push(tool("spos-take-back", __("Take back in"), x.site_connection, i.invoice));
			else if (i.blocks) out.push(tool("spos-leave-out", __("Leave out"), x.site_connection, i.invoice));
			return out.length ? `<div class="spos-pay-actions">${out.join("")}</div>` : "";
		};
		const html = b.businesses.map((x) => `<div class="spos-preview-site ${["ok", "left_out"].includes(x.state) ? "" : "has-error"}">
			<div class="spos-preview-head"><div>${S.site_badge(x.site_name, x.site_connection)} <span class="spos-muted">${S.esc(x.remote_customer || "")}</span></div>
				<b>${x.state === "ok" ? S.money(x.due, b.currency) : "—"}</b></div>
			${state(x)}
			${x.invoices.length ? S.table({
				cols: [{ label: __("Invoice") }, { label: __("Date") }, { label: __("Invoice total"), cls: "text-right" }, { label: __("Due"), cls: "text-right" }],
				cls: "spos-alloc",
				rows: x.invoices.map((i) => [
					`<b>${S.esc(i.invoice)}</b>${i.sale ? `<div class="spos-muted">${S.esc(i.sale)}</div>` : ""}${i.status === "left_out" ? `<div class="spos-muted">${__("Left out: {0}", [S.esc(i.reason)])}</div>` : ""}${i.problem ? `<div class="spos-error-text">${S.esc(i.problem)}</div>` : ""}${tools(x, i)}`,
					S.esc(frappe.datetime.str_to_user(i.posting_date)),
					S.money(i.total, i.currency),
					`<b>${i.status === "ok" && x.state === "ok" ? S.money(i.due, i.currency) : "—"}</b>${flt(i.unposted) || i.status !== "ok" ? `<div class="spos-muted">${flt(i.unposted) ? __("{0} on the site, {1} received here", [S.money(i.site_outstanding, i.currency), S.money(i.unposted, i.currency)]) : __("{0} on the site", [S.money(i.site_outstanding, i.currency)])}</div>` : ""}`,
				]),
			}) : ""}
			${b.can_exclude && x.state !== "ok" ? `<div class="spos-pay-actions">${x.state === "left_out" ? tool("spos-take-back", __("Take back in"), x.site_connection) : tool("spos-leave-out", __("Leave this business out"), x.site_connection)}</div>` : ""}
		</div>`).join("");
		const blocked = b.blockers.length ? `<div class="alert alert-warning spos-blockers"><b>${__("Nothing can be collected yet.")}</b> ${__("The payment would be shared wrongly:")}
			<ul>${b.blockers.map((x) => `<li>${S.esc([x.site_name, x.invoice].filter(Boolean).join(" · "))}: ${S.esc(x.message)}</li>`).join("")}</ul>
			${b.can_exclude ? __("Solve it, or leave it out with a reason.") : __("Ask a POS Manager.")}</div>` : "";
		this.$detail.html(`<header><h5>${S.esc(b.customer_name)} <span class="spos-muted">${S.esc(b.customer)}</span></h5>
				<div class="spos-panel-tools"><button type="button" class="btn btn-default btn-sm spos-reload">${__("Refresh")}</button></div></header>
			<div class="spos-due-total"><span class="spos-muted">${b.blockers.length ? __("Known so far") : b.excluded.length ? __("Total due without what is left out") : __("Total due")}</span><b>${S.money(b.total_due, b.currency)}</b></div>
			${blocked}${html}
			<div class="spos-panel-foot"><button type="button" class="btn btn-primary spos-collect" ${b.total_due > 0 && !b.blockers.length ? "" : "disabled"}>${__("Collect payment")}</button></div>`);
	}

	async collect() {
		const S = this.S;
		const b = this.balances;
		const request_id = frappe.utils.get_random(20);
		const done = await S.counter.tender_dialog({
			title: __("Collect dues · {0}", [b.customer_name]), total: b.total_due, currency: b.currency, submit_label: __("Record payment"), allow_due: false, with_status: false,
			check_references: { method: "dues.duplicate_references", args: {} },
			quote: async (payments) => {
				const q = await S.call("dues.preview", { balance_hash: b.balance_hash, payments });
				return { ...q, total: q.total_due, currency: b.currency, pending: 0, amount_label: __("Due"), show_invoices: true, businesses: q.businesses.map((x) => ({ ...x, amount: x.due })) };
			},
			submit: (payments) => S.call("dues.collect", { customer: b.customer, balance_hash: b.balance_hash, request_id, payments, pos_profile: this.profile ? this.profile.name : undefined,
				terminal: this.terminal, exclude: JSON.stringify(this.exclude || []) }, { freeze: true, freeze_message: __("Checking the balances once more…") }),
		});
		if (done) {
			frappe.show_alert({ message: __("{0} recorded.", [S.money(done.doc.amount, done.doc.currency)]), indicator: "green" });
			this.show_collection(done.doc.name, done);
			this.history(true);
		}
		this.load(); // also after a refusal: the balances may have changed
	}

	async history(reset) {
		const S = this.S;
		const seq = (this.hseq = (this.hseq || 0) + 1);
		const r = await S.get("dues.list_collections", { start: reset ? 0 : this.rows.length, page_length: 30 });
		if (seq !== this.hseq) return;
		const have = reset ? [] : this.rows;
		const seen = new Set(have.map((x) => x.name));
		const rows = (this.rows = have.concat(r.rows.filter((x) => !seen.has(x.name))));
		this.$body.find(".spos-history").html(S.panel({
			title: __("Collections"), count: rows.length + (r.has_more ? "+" : ""),
			body: rows.length ? S.table({
				cols: [{ label: __("Collection") }, { label: __("Date / Cashier") }, { label: __("Customer") }, { label: __("Collected"), cls: "text-right" }, { label: __("Remaining due"), cls: "text-right" }, { label: __("Status") }],
				row_attr: (i) => `class="spos-click" tabindex="0" data-due="${S.esc(rows[i].name)}"`,
				rows: rows.map((x) => [`<b>${S.esc(x.name)}</b>`, `${S.datetime(x.posting_datetime)}<div class="spos-muted">${S.esc(frappe.user.full_name(x.cashier))}</div>`, S.esc(x.customer_name),
					S.money(x.amount, x.currency), S.money(x.remaining_due, x.currency), S.indicator(x.status)]),
			}) + (r.has_more ? `<div class="spos-panel-foot"><button class="btn btn-default btn-sm spos-load-more">${__("Load more")}</button></div>` : "")
				: S.empty_state(__("No dues were collected yet."), "list-alt"),
		}));
	}

	async show_collection(name, view) {
		const S = this.S;
		if (this.dialog) this.dialog.hide();
		if (!view) {
			try {
				view = await S.get("dues.get_collection", { name });
			} catch (e) {
				return;
			}
		}
		const d = (this.dialog = new frappe.ui.Dialog({ title: __("Due collection {0}", [name]), size: "extra-large", fields: [{ fieldtype: "HTML", fieldname: "body" }],
			primary_action_label: __("Print receipt"), primary_action: () => S.print_html(name, S.due_receipt_html(view)) }));
		const $w = d.fields_dict.body.$wrapper;
		const reload = async () => {
			view = await S.get("dues.get_collection", { name });
			render();
			this.history(true);
			if (this.customer) this.load();
		};
		const render = () => {
			const t = view.doc;
			$w.html(`<div class="spos-stack"><div class="spos-kv-list">
				<div><span>${__("Status")}</span><span>${S.indicator(t.status)}</span></div>
				<div><span>${__("Customer")}</span><a href="/desk/spos-dues/${encodeURIComponent(t.customer)}">${S.esc(t.customer_name)}</a></div>
				<div><span>${__("Date")}</span><span>${S.datetime(t.posting_datetime)} · ${S.esc(view.cashier_name)}</span></div>
				<div><span>${__("Due before")}</span><span>${S.money(t.total_outstanding, t.currency)}</span></div>
				<div><span>${__("Collected")}</span><b>${S.money(t.amount, t.currency)}</b></div>
				<div><span>${__("Remaining due")}</span><span>${S.money(t.remaining_due, t.currency)}</span></div>
								${t.reversed_on ? `<div><span>${__("Reversed")}</span><span>${S.datetime(t.reversed_on)} · ${S.esc(frappe.user.full_name(t.reversed_by))}: ${S.esc(t.reversal_reason)}</span></div>` : ""}</div>
				${S.counter.excluded_html(view.exclusions)}
				<div><h6>${__("Invoices")}</h6>${S.table({
					cols: [{ label: __("Business / invoice") }, { label: __("Due before"), cls: "text-right" }, { label: __("Collected"), cls: "text-right" }, { label: __("Remaining due"), cls: "text-right" }],
					cls: "spos-alloc",
					rows: view.invoices.map((i) => [`${S.site_badge(i.site_name, i.site_connection)} ${S.esc(i.remote_invoice)}`, S.money(i.outstanding, t.currency), S.money(i.allocated, t.currency), S.money(i.remaining, t.currency)]),
				})}</div>
				<div><h6>${__("Payments")}</h6>${S.counter.payments_html(view.payments, { currency: t.currency, names: Object.fromEntries(view.invoices.map((i) => [i.site_connection, i.site_name])), can_manage: view.can_manage && t.status === "Collected", can_settle: view.can_manage && t.status === "Collected" })}</div></div>`);
			d.$wrapper.find(".spos-reverse").remove();
			if (view.can_reverse) {
				$(`<button class="btn btn-default btn-sm spos-reverse">${__("Reverse")}</button>`).prependTo(d.$wrapper.find(".modal-footer .standard-actions")).on("click", () => {
					frappe.prompt([{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1 }], async (v) => {
						await S.call("dues.reverse_collection", { name, reason: v.reason }, { freeze: true });
						frappe.show_alert({ message: __("Collection reversed."), indicator: "orange" });
						reload();
					}, __("Reverse {0}?", [name]), __("Reverse"));
				});
			}
		};
		$w.on("click", ".spos-settle", async (e) => {
			const p = view.payments.find((x) => x.name === $(e.currentTarget).attr("data-payment"));
			if (await S.counter.settle_dialog(name, p, view.doc.currency, true)) reload();
		});
		S.counter.bind_posting($w, (payment) => {
			const p = view.payments.find((x) => x.name === payment);
			return { parenttype: S.counter.PARENT.due, parent: name, label: `${S.esc(p.mode_of_payment)} ${S.money(p.amount, view.doc.currency)} · ${S.esc(p.remote_invoice)}` };
		}, reload);
		d.onhide = () => {
			if (frappe.get_route()[1] === "collection") frappe.set_route("spos-dues", ...(this.customer ? [this.customer] : []));
		};
		d.show();
		render();
	}
}
