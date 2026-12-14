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
		this.start = 0;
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
		this.$list.html(`
			<div class="spos-toolbar">
				<input type="search" class="form-control spos-q" placeholder="${__("Transaction, customer, invoice or business")}">
				<select class="form-control spos-status"><option value="">${__("All statuses")}</option>
					${["Draft", "Pending", "Processing", "Completed", "Partially Completed", "Failed", "Cancelled", "Return Pending"].map((s) => `<option value="${s}">${__(s)}</option>`).join("")}</select>
				<select class="form-control spos-kind"><option value="">${__("Sales and returns")}</option><option value="0">${__("Sales")}</option><option value="1">${__("Returns")}</option></select>
				<input type="date" class="form-control spos-from" title="${__("From")}"><input type="date" class="form-control spos-to" title="${__("To")}">
			</div>
			<div class="spos-card"><div class="spos-rows"></div><div class="spos-more"></div></div>`);
		const reload = frappe.utils.debounce(() => this.load(true), 300);
		this.$list.find("input, select").on("input change", reload);
		this.$list.on("click", "tr[data-name]", (e) => frappe.set_route("spos-transactions", $(e.currentTarget).attr("data-name")));
		this.$list.find(".spos-more").on("click", "button", () => this.load(false));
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
		if (reset) {
			this.start = 0;
			this.rows = [];
		}
		const $ = (sel) => this.$list.find(sel);
		const r = await S.get("transactions.search_transactions", {
			query: $(".spos-q").val(),
			status: $(".spos-status").val(),
			is_return: $(".spos-kind").val(),
			from_date: $(".spos-from").val(),
			to_date: $(".spos-to").val(),
			start: this.start,
			page_length: 50,
		});
		this.rows = this.rows.concat(r.rows);
		this.start += r.rows.length;
		$(".spos-rows").html(
			this.rows.length
				? `<table class="spos-table"><thead><tr><th>${__("Transaction")}</th><th>${__("Date")}</th><th>${__("Customer")}</th><th>${__("Cashier")}</th>
					<th>${__("Businesses / Invoices")}</th><th class="text-right">${__("Total")}</th><th>${__("Status")}</th><th>${__("Payment")}</th></tr></thead><tbody>
					${this.rows.map((t) => `<tr class="spos-click" data-name="${S.esc(t.name)}">
						<td><b>${S.esc(t.name)}</b>${t.is_return ? `<div class="spos-muted">${__("Return of {0}", [S.esc(t.return_against)])}</div>` : ""}
							${t.return_status ? `<div class="spos-muted">${S.esc(__(t.return_status))}</div>` : ""}</td>
						<td>${S.datetime(t.posting_datetime)}</td>
						<td>${S.esc(t.customer_name || __("Walk-in"))}</td>
						<td>${S.esc(frappe.user.full_name(t.cashier))}</td>
						<td>${S.esc(t.invoice_references || t.sites_involved || "")}</td>
						<td class="text-right">${t.invoice_total != null && t.invoice_references ? S.money(t.invoice_total, t.currency) : `<span class="spos-muted">${__("est.")} ${S.money(t.estimated_total)}</span>`}</td>
						<td>${S.indicator(t.status)}</td>
						<td class="spos-muted">${S.esc(__(t.payment_status || ""))}</td></tr>`).join("")}</tbody></table>`
				: S.empty_state(__("No transactions match these filters."))
		);
		$(".spos-more").html(r.has_more ? `<div class="spos-more"><button class="btn btn-default btn-sm">${__("Load more")}</button></div>` : "");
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
			this.$detail.html(S.empty_state(__("Transaction {0} could not be opened.", [S.esc(name)]), "alert-triangle"));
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
		this.page.remove_inner_button(__("Record payment"));
		if (data.can_record_payment) {
			this.page.add_inner_button(t.is_return ? __("Record refund") : __("Record payment"), async () => {
				const ok = await S.counter.payment_dialog({
					transaction: name,
					is_return: !!t.is_return,
					amount: t.invoice_total,
					sites: (data.status.batches || []).filter((b) => b.status === "Submitted").map((b) => ({ site_connection: b.site_connection, site_name: b.site_name })),
					existing: data.payments,
				});
				if (ok) this.show(name);
			});
		}
		const batches = data.status.batches || [];
		const items_by_site = {};
		data.items.forEach((i) => (items_by_site[i.site_connection] = items_by_site[i.site_connection] || []).push(i));
		const sites_html = batches.map((b) => `
			<div class="spos-preview-site ${b.status === "Failed" ? "has-error" : ""}">
				<div class="spos-preview-head"><div>${S.site_badge(b.site_name, b.site_connection)}
					<b>${S.esc(b.remote_invoice || __("No invoice yet"))}</b> <span class="spos-muted">${__("attempts: {0}", [b.attempts || 0])}</span></div>${S.indicator(b.status)}</div>
				${b.last_error ? `<div class="spos-error-text">${S.esc(b.error_type ? b.error_type + ": " : "")}${S.esc(b.last_error)}</div>` : ""}
				<table class="spos-table"><thead><tr><th>${__("Item")}</th><th class="text-right">${__("Qty")}</th><th class="text-right">${__("Rate")}</th>
					<th class="text-right">${__("Amount")}</th><th class="text-right">${__("Returned")}</th></tr></thead><tbody>
					${(items_by_site[b.site_connection] || []).map((i) => `<tr><td>${S.esc(i.item_name)}<div class="spos-muted">${S.esc(i.item_code)}</div></td>
						<td class="text-right">${S.esc(i.qty)} ${S.esc(i.uom)}</td><td class="text-right">${S.money(i.remote_rate, b.currency)}</td>
						<td class="text-right">${S.money(i.remote_amount, b.currency)}</td><td class="text-right">${i.returned_qty ? S.esc(i.returned_qty) : ""}</td></tr>`).join("")}
				</tbody></table>
				<div class="spos-preview-totals"><b>${__("Invoice total")}: ${S.money(b.rounded_total || b.grand_total, b.currency)}</b></div>
			</div>`).join("") || `<div class="spos-note">${__("No business has prepared an invoice for this transaction yet.")}</div>`;
		const unbatched = data.items.filter((i) => !batches.some((b) => b.site_connection === i.site_connection));
		const cart_html = unbatched.length
			? `<div class="spos-card" style="margin-top:12px"><h5>${__("Cart lines")}</h5><table class="spos-table">${unbatched.map((i) => `<tr><td>${S.esc(i.item_name)}</td><td>${S.esc(i.site_connection)}</td><td class="text-right">${S.esc(i.qty)} ${S.esc(i.uom)}</td><td class="text-right">${S.money(i.estimated_rate)}</td></tr>`).join("")}</table></div>`
			: "";
		const payments = data.payments.length
			? `<table class="spos-table">${data.payments.map((p) => `<tr><td>${S.esc(p.mode_of_payment)}<div class="spos-muted">${p.is_cash ? __("Drawer cash") : __("Not drawer cash")}${p.counter_session ? " · " + S.esc(p.counter_session) : ""}</div></td>
				<td>${p.intended_site ? S.site_badge(p.intended_site, p.intended_site) : `<span class="spos-muted">${__("Not allocated")}</span>`}</td>
				<td>${S.text(p.reference_no)}</td><td class="text-right">${S.money(t.is_return ? -p.amount : p.amount, t.currency)}</td><td class="spos-muted">${S.esc(__(p.status))}</td></tr>`).join("")}</table>`
			: `<div class="spos-muted">${__("No payment recorded.")}</div>`;
		const returns = data.returns.length
			? data.returns.map((r) => `<div><a href="/desk/spos-transactions/${encodeURIComponent(r.name)}">${S.esc(r.name)}</a> ${S.indicator(r.status)} <span class="spos-muted">${S.esc(r.invoice_references || "")}</span></div>`).join("")
			: `<div class="spos-muted">${__("No returns.")}</div>`;
		const log = (data.log || []).length
			? `<div class="spos-card" style="margin-top:12px"><h5>${__("Audit history")}</h5><table class="spos-table"><thead><tr><th>${__("When")}</th><th>${__("Operation")}</th><th>${__("Business")}</th><th>${__("Result")}</th><th>${__("Details")}</th></tr></thead><tbody>
				${data.log.map((l) => `<tr><td class="spos-muted">${S.datetime(l.creation)}</td><td>${S.esc(l.operation)}</td><td>${S.esc(l.site_connection || "")}</td>
					<td>${S.esc(l.status)}${l.http_status ? ` <span class="spos-muted">HTTP ${S.esc(l.http_status)}</span>` : ""}</td><td class="spos-muted">${S.esc(l.message || "")}</td></tr>`).join("")}</tbody></table></div>`
			: "";
		this.$detail.html(`
			<div class="spos-grid" style="grid-template-columns: minmax(0,2fr) minmax(260px,1fr)">
				<div>${sites_html}${cart_html}</div>
				<div>
					<div class="spos-card">
						<h5>${__("Details")}</h5>
						<div class="spos-r-meta">
							${t.is_return ? `<div><span>${__("Return of")}</span><a href="/desk/spos-transactions/${encodeURIComponent(t.return_against)}">${S.esc(t.return_against)}</a></div>` : ""}
							<div><span>${__("Date")}</span><span>${S.datetime(t.posting_datetime)}</span></div>
							<div><span>${__("Customer")}</span><span>${S.esc(t.customer_name || __("Walk-in"))}</span></div>
							<div><span>${__("Cashier")}</span><span>${S.esc(frappe.user.full_name(t.cashier))}</span></div>
							<div><span>${__("POS Profile")}</span><span>${S.esc(t.pos_profile)}</span></div>
							<div><span>${__("Invoice total")}</span><b>${t.invoice_references ? S.money(t.invoice_total, t.currency) : "—"}</b></div>
							<div><span>${__("Payment")}</span><span>${S.esc(__(t.payment_status || ""))}</span></div>
							${t.return_status ? `<div><span>${__("Returns")}</span><span>${S.esc(__(t.return_status))}</span></div>` : ""}
						</div>
						${t.last_error ? `<div class="spos-error-text" style="margin-top:8px">${S.esc(t.last_error)}</div>` : ""}
					</div>
					<div class="spos-card" style="margin-top:12px"><h5>${__("Payments")}</h5>${payments}
						<div class="spos-note">${__("Recorded only. Settlement between businesses is not performed.")}</div></div>
					${t.is_return ? "" : `<div class="spos-card" style="margin-top:12px"><h5>${__("Returns")}</h5>${returns}
						${data.can_return ? `<button class="btn btn-default btn-sm spos-new-return" style="margin-top:8px">${__("Return items")}</button>` : ""}</div>`}
				</div>
			</div>
			${log}`);
		this.$detail.find(".spos-new-return").on("click", () => frappe.set_route("spos-returns", name));
	}
}
