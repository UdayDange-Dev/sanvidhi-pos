// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Transaction history (/desk/spos-transactions) and transaction details (/desk/spos-transactions/<name>).

frappe.pages["spos-transactions"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("POS Transactions"), single_column: true });
	$(wrapper).find(".layout-main-section").addClass("spos-page");
	frappe.breadcrumbs.add("Sanvidhi POS");
	frappe.require(window.spos ? window.spos.ASSETS : ["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"], () => {
		frappe.require("/assets/sanvidhi_pos/js/sanvidhi_pos/counter.js", () => {
			wrapper.view = new SposTransactions(page);
			wrapper.view.route();
		});
	});
};

frappe.pages["spos-transactions"].on_page_show = function (wrapper) {
	wrapper.view && wrapper.view.route();
};

class SposTransactions {
	constructor(page) {
		this.page = page;
		this.S = window.spos;

		this.S.nav_buttons(page, "spos-transactions");
		this.$list = $(`<div></div>`).appendTo(page.main);
		this.$detail = $(`<div></div>`).appendTo(page.main).hide();
		this.make_filters();
		this.on_realtime = (data) => {
			if (this.current && data && data.name === this.current) this.show(this.current);
		};
		frappe.realtime.on("sanvidhi_pos_transaction", this.on_realtime);
	}

	route() {
		const name = frappe.get_route()[1];
		if (name) this.show(decodeURIComponent(name));
		else this.show_list();
	}

	make_filters() {
		const S = this.S;
		this.$list.addClass("spos-stack").html(`
			<div class="spos-toolbar">
				<input type="search" class="form-control spos-q" placeholder="${__("Transaction, customer, invoice or business")}" aria-label="${__("Search transactions")}">
				<select class="form-control spos-status" aria-label="${__("Status")}"><option value="">${__("All statuses")}</option>
					${["Draft", "Pending", "Processing", "Completed", "Partially Completed", "Failed", "Cancelled", "Return Pending"].map((s) => `<option value="${s}">${__(s)}</option>`).join("")}</select>
				<select class="form-control spos-kind" aria-label="${__("Sales or returns")}"><option value="">${__("Sales and returns")}</option><option value="0">${__("Sales")}</option><option value="1">${__("Returns")}</option></select>
				<label class="spos-field"><span>${__("From")}</span><input type="date" class="form-control spos-from" aria-label="${__("From date")}"></label>
				<label class="spos-field"><span>${__("To")}</span><input type="date" class="form-control spos-to" aria-label="${__("To date")}"></label>
			</div>
			<section class="spos-card spos-panel"><header><h5>${__("Transactions")} <span class="spos-count is-info spos-shown"></span></h5></header>
				<div class="spos-rows"></div><div class="spos-more"></div></section>`);
		const reload = frappe.utils.debounce(() => this.load(true), 300);
		this.$list.find("input, select").on("input change", reload);
		this.$list.on("click", "tr[data-name]", (e) => frappe.set_route("spos-transactions", $(e.currentTarget).attr("data-name")));
		this.$list.on("keydown", "tr[data-name]", (e) => e.key === "Enter" && frappe.set_route("spos-transactions", $(e.currentTarget).attr("data-name")));
		this.$list.find(".spos-more").on("click", "button", (e) => {
			$(e.currentTarget).prop("disabled", true);
			this.load(false);
		});
		this.rows = [];
		this.S_ready = true;
	}

	show_list() {
		this.current = null;
		this.page.set_title(__("POS Transactions"));
		this.page.clear_primary_action();
		this.page.clear_secondary_action();
		this.$detail.hide();
		this.$list.show();
		// Links from the dashboard pass a status filter: /desk/spos-transactions?status=Partially%20Completed
		const status = (frappe.utils.get_query_params() || {}).status;
		if (status && this.$list.find(`.spos-status option[value="${CSS.escape(status)}"]`).length) this.$list.find(".spos-status").val(status);
		this.load(true);
	}

	async load(reset) {
		const S = this.S;
		// a filter change starts a new sequence: an older, slower page must not land on the new results
		const seq = reset ? (this.seq = (this.seq || 0) + 1) : this.seq;
		const $ = (sel) => this.$list.find(sel);
		const r = await S.get("transactions.search_transactions", {
			query: $(".spos-q").val(),
			status: $(".spos-status").val(),
			is_return: $(".spos-kind").val(),
			from_date: $(".spos-from").val(),
			to_date: $(".spos-to").val(),
			start: reset ? 0 : this.rows.length,
			page_length: 50,
		});
		if (seq !== this.seq) return;
		const have = reset ? [] : this.rows;
		const seen = new Set(have.map((x) => x.name));
		this.rows = have.concat(r.rows.filter((x) => !seen.has(x.name)));
		$(".spos-shown").text(this.rows.length);
		$(".spos-rows").html(
			this.rows.length
				? S.table({
					cols: [{ label: __("Transaction") }, { label: __("Date / Cashier") }, { label: __("Customer") },
						{ label: __("Businesses / Invoices") }, { label: __("Total"), cls: "text-right" }, { label: __("Status / Payment") }],
					row_attr: (i) => `class="spos-click" tabindex="0" data-name="${S.esc(this.rows[i].name)}"`,
					rows: this.rows.map((t) => [
						`<b>${S.esc(t.name)}</b>${t.is_return ? `<div class="spos-muted">${__("Return of {0}", [S.esc(t.return_against)])}</div>` : ""}${t.return_status ? `<div class="spos-muted">${S.esc(__(t.return_status))}</div>` : ""}`,
						`${S.datetime(t.posting_datetime)}<div class="spos-muted">${S.esc(frappe.user.full_name(t.cashier))}</div>`,
						S.esc(t.customer_name || __("Walk-in")),
						`<span class="spos-refs">${S.esc(t.invoice_references || t.sites_involved || "—")}</span>`,
						t.invoice_total != null && t.invoice_references ? S.money(t.invoice_total, t.currency) : `<span class="spos-muted">${__("est.")} ${S.money(t.estimated_total)}</span>`,
						`${S.indicator(t.status)}<div class="spos-muted">${S.esc(__(t.payment_status || "—"))}${flt(t.due_amount) ? ` · ${__("{0} due", [S.money(t.due_amount, t.currency)])}` : ""}</div>`,
					]),
				})
				: S.empty_state(__("No transactions match these filters."), "list-alt")
		);
		$(".spos-more").html(r.has_more ? `<button class="btn btn-default btn-sm">${__("Load more")}</button>` : "");
	}

	async show(name) {
		const S = this.S;
		this.current = name;
		this.$list.hide();
		this.$detail.show().html(`<div class="spos-empty">${__("Loading…")}</div>`);
		let data;
		try {
			data = await S.get("transactions.get_transaction", { transaction: name });
		} catch (e) {
			this.$detail.html(S.empty_state(__("Transaction {0} could not be opened.", [S.esc(name)]), "triangle-alert"));
			return;
		}
		const t = data.doc;
		this.page.set_title(t.name);
		this.page.set_indicator(__(t.status), { Completed: "green", Failed: "red", "Partially Completed": "orange", Processing: "blue" }[t.status] || "gray");
		this.page.clear_primary_action();
		this.page.clear_secondary_action();
		this.page.set_secondary_action(__("Back to list"), () => frappe.set_route("spos-transactions"));
		if (data.can_retry) {
			this.page.set_primary_action(__("Retry failed businesses"), async () => {
				await S.call("transactions.retry_failed", { transaction: name }, { freeze: true, freeze_message: __("Retrying only the failed businesses…") });
				this.show(name);
			});
		} else if (["Completed", "Partially Completed"].includes(t.status)) {
			this.page.set_primary_action(__("Receipt"), () => S.show_receipt(name));
		}
		this.page.remove_inner_button(__("Record refund"));
		this.page.remove_inner_button(__("Correct payments"));
		this.page.remove_inner_button(__("Return to cart"));
		this.page.remove_inner_button(__("Cancel checkout"));
		if (data.can_release) {
			const release = (label, question, method, done) => this.page.add_inner_button(label, () => frappe.confirm(question, async () => {
				try {
					await S.call(method, { transaction: name }, { freeze: true });
					frappe.show_alert({ message: done, indicator: "green" });
				} catch (e) {
					/* shown by frappe */
				}
				this.show(name);
			}));
			if (!t.is_return) {
				release(__("Return to cart"), __("Return {0} to the cart? Its draft invoices are removed and the items are kept in Held Carts.", [S.esc(name)]),
					"checkout.back_to_cart", __("Returned to the cart."));
			}
			release(__("Cancel checkout"), __("Cancel {0}? Its draft invoices are removed. This cannot be undone.", [S.esc(name)]),
				"checkout.cancel_transaction", __("Checkout cancelled."));
		}
		if (data.can_record_payment) {
			this.page.add_inner_button(t.is_return ? __("Record refund") : __("Correct payments"), async () => {
				const record = (payments, due_amount) => S.call("checkout.record_payments", { transaction: name, payments, due_amount }, { freeze: true });
				const ok = t.is_return
					? await S.counter.refund_dialog({ transaction: name, due: data.due, existing: data.payments.filter((p) => p.status !== "Reversed"), submit: record })
					: await S.counter.tender_dialog({
						title: __("Correct payments · {0}", [name]), existing: data.tenders, submit_label: __("Save correction"),
						total: data.due.reduce((a, x) => a + flt(x.amount), 0), currency: t.currency,
						intro: data.payments.length ? `<div class="spos-note">${__("The payments recorded now are kept as Reversed; the new ones are added.")}</div>` : "",
						check_references: { method: "checkout.duplicate_references", args: { transaction: name } },
						quote: (payments) => S.call("checkout.preview_payment", { transaction: name, payments }),
						submit: record,
					});
				if (ok) this.show(name);
			});
		}
		const batches = data.status.batches || [];
		const items_by_site = {};
		data.items.forEach((i) => (items_by_site[i.site_connection] = items_by_site[i.site_connection] || []).push(i));
		const item_cols = [{ label: __("Item") }, { label: __("Qty"), cls: "text-right" }, { label: __("Rate"), cls: "text-right" },
			{ label: __("Amount"), cls: "text-right" }, { label: __("Returned"), cls: "text-right" }];
		const schemes = data.schemes || {};
		const scheme_html = (b) => {
			const s = schemes[b.site_connection] || {};
			const parts = [];
			if (flt(s.scheme_item_discount_total)) parts.push(`${__("Item scheme discounts")}: − ${S.money(Math.abs(flt(s.scheme_item_discount_total)), b.currency)}`);
			if (flt(s.scheme_discount_amount)) parts.push(`${__("Bill scheme")}${(s.bill_schemes || []).length ? " (" + s.bill_schemes.map((x) => S.esc(x.title)).join(", ") + ")" : ""}: − ${S.money(Math.abs(flt(s.scheme_discount_amount)), b.currency)}`);
			if (flt(s.item_discount_total)) parts.push(`${__("Manual item discounts")}: − ${S.money(Math.abs(flt(s.item_discount_total)), b.currency)}`);
			if (flt(s.bill_discount_amount)) parts.push(`${__("Manual bill discount")}: − ${S.money(Math.abs(flt(s.bill_discount_amount)), b.currency)}`);
			return parts.length ? `<div class="spos-preview-totals spos-muted">${parts.join(" · ")}</div>` : "";
		};
		const free_rows = (b) => ((schemes[b.site_connection] || {}).free_items || []).map((f) => [
			`${S.esc(f.item_name)} <span class="spos-free-chip">${__("Free")}</span><div class="spos-muted">${S.esc(f.item_code)}${(f.schemes || []).length ? " · " + f.schemes.map((x) => S.esc(x.title)).join(", ") : ""}</div>`,
			`${S.esc(flt(f.qty))} ${S.esc(f.uom || "")}`,
			S.money(f.rate, b.currency),
			S.money(f.amount, b.currency),
			"",
		]);
		const sites_html = batches.map((b) => `
			<div class="spos-preview-site ${b.status === "Failed" ? "has-error" : ""}">
				<div class="spos-preview-head"><div>${S.site_badge(b.site_name, b.site_connection)}
					<b>${S.esc(b.remote_invoice || __("No invoice yet"))}</b> <span class="spos-muted">${__("attempts: {0}", [b.attempts || 0])}</span></div>${S.indicator(b.status)}</div>
				${b.last_error ? `<div class="spos-error-text">${S.esc(b.error_type ? b.error_type + ": " : "")}${S.esc(b.last_error)}</div>` : ""}
				${S.table({
					cols: item_cols, min: 560,
					rows: (items_by_site[b.site_connection] || []).map((i) => [
						`${S.esc(i.item_name)}<div class="spos-muted">${S.esc(i.item_code)}${(i.schemes || []).length ? " · " + __("Scheme: {0}", [i.schemes.map((x) => S.esc(x.title)).join(", ")]) : ""}</div>`,
						`${S.esc(i.qty)} ${S.esc(i.uom)}`,
						S.money(i.remote_rate, b.currency),
						S.money(i.remote_amount, b.currency),
						i.returned_qty ? S.esc(i.returned_qty) : "",
					]).concat(free_rows(b)),
				})}
				${scheme_html(b)}
				<div class="spos-preview-totals"><b>${__("Invoice total")}: ${S.money(b.rounded_total || b.grand_total, b.currency)}</b></div>
			</div>`).join("") || `<div class="spos-note">${__("No business has prepared an invoice for this transaction yet.")}</div>`;
		const unbatched = data.items.filter((i) => !batches.some((b) => b.site_connection === i.site_connection));
		const cart_html = unbatched.length
			? S.panel({ title: __("Cart lines"), body: S.table({
				cols: [{ label: __("Item") }, { label: __("Business") }, { label: __("Qty"), cls: "text-right" }, { label: __("Estimated rate"), cls: "text-right" }],
				min: 560,
				rows: unbatched.map((i) => [S.esc(i.item_name), S.site_badge(i.site_connection, i.site_connection), `${S.esc(i.qty)} ${S.esc(i.uom)}`, S.money(i.estimated_rate)]),
			}) })
			: "";
		const payments = S.counter.payments_html(data.payments, { currency: t.currency, names: Object.fromEntries((data.status.batches || []).map((b) => [b.site_connection, b.site_name])), sign: t.is_return ? -1 : 1, can_manage: data.can_manage, can_settle: data.can_settle });
		const balances = data.status.balances || [];
		const shares = !t.is_return && balances.length && !["Draft", "Pending", "Cancelled"].includes(t.status)
			? S.panel({ title: __("Payment by business"), body: S.table({
				cols: [{ label: __("Business / invoice") }, { label: __("Invoice"), cls: "text-right" }, { label: __("Collected"), cls: "text-right" },
					{ label: __("Remaining due"), cls: "text-right" }, { label: __("Allocation") }],
				cls: "spos-alloc",
				rows: balances.map((b) => [
					`${S.site_badge(b.site_name, b.site_connection)}<div class="spos-muted">${S.esc(b.invoice || __("No invoice yet"))}</div>`,
					S.money(b.total, b.currency),
					`${S.money(b.collected, b.currency)}${flt(b.later) ? `<div class="spos-muted">${__("{0} later", [S.money(b.later, b.currency)])}</div>` : ""}${flt(b.credited) ? `<div class="spos-muted">${__("{0} credited", [S.money(b.credited, b.currency)])}</div>` : ""}${flt(b.refunded) ? `<div class="spos-muted">${__("{0} refunded", [S.money(b.refunded, b.currency)])}</div>` : ""}`,
					`<b>${S.money(b.remaining, b.currency)}</b>`,
					b.allocation_status ? S.indicator(b.allocation_status) : `<span class="spos-muted">—</span>`,
				]),
			}) + `<div class="spos-note">${__("Remaining due as known to this POS. The business's own ERPNext is read again when dues are collected.")}</div>`,
			tools: flt(t.due_amount) && t.customer && S.can("sell") ? `<button type="button" class="btn btn-default btn-sm spos-collect">${__("Collect dues")}</button>` : "" })
			: "";
		const returns = data.returns.length
			? `<div class="spos-kv-list">${data.returns.map((r) => `<div><a href="/desk/spos-transactions/${encodeURIComponent(r.name)}">${S.esc(r.name)}</a>
				<span>${S.indicator(r.status)} <span class="spos-muted">${S.esc(r.invoice_references || "")}</span></span></div>`).join("")}</div>`
			: `<div class="spos-muted">${__("No returns.")}</div>`;
		const log = (data.log || []).length
			? S.panel({ title: __("Audit history"), count: data.log.length, body: S.table({
				cols: [{ label: __("When") }, { label: __("Operation") }, { label: __("Business") }, { label: __("Result") }, { label: __("Details") }],
				min: 740,
				rows: data.log.map((l) => [
					`<span class="spos-muted">${S.datetime(l.creation)}</span>`,
					S.esc(l.operation),
					S.esc(l.site_connection || "—"),
					`${S.esc(l.status)}${l.http_status ? ` <span class="spos-muted">HTTP ${S.esc(l.http_status)}</span>` : ""}`,
					`<span class="spos-muted">${S.esc(l.message || "")}</span>`,
				]),
			}) })
			: "";
		const details = `<div class="spos-kv-list">
				${t.is_return ? `<div><span>${__("Return of")}</span><a href="/desk/spos-transactions/${encodeURIComponent(t.return_against)}">${S.esc(t.return_against)}</a></div>` : ""}
				<div><span>${__("Date")}</span><span>${S.datetime(t.posting_datetime)}</span></div>
				<div><span>${__("Customer")}</span><span>${S.esc(t.customer_name || __("Walk-in"))}</span></div>
				<div><span>${__("Cashier")}</span><span>${S.esc(frappe.user.full_name(t.cashier))}</span></div>
				<div><span>${__("POS Profile")}</span><span>${S.esc(t.pos_profile)}</span></div>
				<div><span>${__("Invoice total")}</span><b>${t.invoice_references ? S.money(t.invoice_total, t.currency) : "—"}</b></div>
				${t.is_return || !t.invoice_references ? "" : `<div><span>${__("Collected at sale")}</span><span>${S.money(t.collected_amount || data.payments.filter((p) => !["Reversed", "Pending", "Failed"].includes(p.status)).reduce((a, p) => a + flt(p.amount), 0), t.currency)}</span></div>
				<div><span>${__("Remaining due")}</span><b>${S.money(t.due_amount || 0, t.currency)}</b></div>`}
				<div><span>${__("Payment")}</span><span>${S.indicator(t.payment_status || "Not Recorded")}</span></div>
				${t.return_status ? `<div><span>${__("Returns")}</span><span>${S.esc(__(t.return_status))}</span></div>` : ""}
			</div>
			${t.last_error ? `<div class="spos-error-text" style="margin-top:8px">${S.esc(t.last_error)}</div>` : ""}`;
		this.$detail.html(`<div class="spos-stack">
			<div class="spos-split">
				<div>${shares}${S.panel({ title: __("Payments"), body: `${payments}<div class="spos-note">${__("Recorded means received at the counter. Settled means a manager verified the money. Posting to the business's ERPNext is separate.")}</div>` })}${S.panel({ title: __("Invoices by business"), count: batches.length, body: sites_html })}${cart_html}</div>
				<div>
					${S.panel({ title: __("Details"), body: details })}
					${t.is_return ? "" : S.panel({ title: __("Returns"), body: `${returns}${data.can_return ? `<div class="spos-panel-foot"><button class="btn btn-default btn-sm spos-new-return">${__("Return items")}</button></div>` : ""}` })}
				</div>
			</div>
			${log}</div>`);
		this.$detail.find(".spos-settle").on("click", async (e) => {
			const p = data.payments.find((x) => x.name === $(e.currentTarget).attr("data-payment"));
			if (await S.counter.settle_dialog(name, p, (data.due.find((x) => x.site_connection === p.intended_site) || {}).currency || t.currency)) this.show(name);
		});
		this.$detail.find(".spos-collect").on("click", () => frappe.set_route("spos-dues", t.customer));
		// $detail itself stays: bind to the new content, which is replaced together with its handlers.
		S.counter.bind_posting(this.$detail.children(), (payment) => {
			const p = data.payments.find((x) => x.name === payment);
			return { parenttype: S.counter.PARENT.sale, parent: name, label: `${S.esc(p.mode_of_payment)} ${S.money(p.amount, t.currency)} · ${S.esc(p.remote_invoice || p.intended_site)}` };
		}, () => this.show(name));
		this.$detail.find(".spos-new-return").on("click", () => frappe.set_route("spos-returns", name));
	}
}
