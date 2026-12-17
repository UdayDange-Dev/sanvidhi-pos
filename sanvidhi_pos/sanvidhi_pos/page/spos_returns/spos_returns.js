// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Returns: find the original sale, choose quantities, and send each line back to the business that
// sold it as a credit note against that business's original invoice (ERPNext make_sales_return).

frappe.pages["spos-returns"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("POS Returns"), single_column: true });
	$(wrapper).find(".layout-main-section").addClass("spos-page");
	frappe.breadcrumbs.add("Sanvidhi POS");
	frappe.require(["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"], () => {
		wrapper.view = new SposReturns(page);
		wrapper.view.route();
	});
};

frappe.pages["spos-returns"].on_page_show = function (wrapper) {
	wrapper.view && wrapper.view.route();
};

class SposReturns {
	constructor(page) {
		this.page = page;
		this.S = window.spos;
		this.S.nav_buttons(page, "spos-returns");
		this.$body = $(`<div class="spos-stack">
			<div class="spos-toolbar"><input type="search" class="form-control spos-q" placeholder="${__("Find a sale: transaction, customer or invoice")}" aria-label="${__("Find a sale")}"></div>
			<div class="spos-sales"></div>
			<section class="spos-card spos-panel spos-lines" hidden></section>
		</div>`).appendTo(page.main);
		this.$body.find(".spos-q").on("input", frappe.utils.debounce(() => this.search(), 300));
		this.$body.on("click", "tr[data-sale]", (e) => frappe.set_route("spos-returns", $(e.currentTarget).attr("data-sale")));
		this.$body.on("click", ".spos-sales .spos-load-more", (e) => {
			$(e.currentTarget).prop("disabled", true);
			this.search(true);
		});
		this.$body.on("keydown", "tr[data-sale]", (e) => e.key === "Enter" && frappe.set_route("spos-returns", $(e.currentTarget).attr("data-sale")));
	}

	route() {
		const sale = frappe.get_route()[1];
		if (sale) this.open(decodeURIComponent(sale));
		else {
			this.$body.find(".spos-lines").prop("hidden", true);
			this.search();
		}
	}

	// Server-side search, 30 sales a page. A newer search (typing) always wins over an older, slower one.
	async search(more = false) {
		const S = this.S;
		const seq = more ? this.seq : (this.seq = (this.seq || 0) + 1);
		const query = this.$body.find(".spos-q").val();
		if (!more) this.sales = [];
		const r = await S.get("returns.find_sales", { query, start: this.sales.length, page_length: 30 });
		if (seq !== this.seq) return;
		const seen = new Set(this.sales.map((x) => x.name));
		this.sales = this.sales.concat(r.rows.filter((x) => !seen.has(x.name)));
		const rows = this.sales;
		this.$body.find(".spos-sales").html(S.panel({
			title: __("Completed sales"), count: rows.length + (r.has_more ? "+" : ""),
			body: rows.length
				? S.table({
					cols: [{ label: __("Sale") }, { label: __("Date") }, { label: __("Customer") }, { label: __("Invoices") }, { label: __("Total"), cls: "text-right" }, { label: __("Returns") }],
					row_attr: (i) => `class="spos-click" tabindex="0" data-sale="${S.esc(rows[i].name)}"`,
					rows: rows.map((x) => [
						`<b>${S.esc(x.name)}</b>`,
						S.datetime(x.posting_datetime),
						S.esc(x.customer_name || __("Walk-in")),
						`<span class="spos-refs">${S.esc(x.invoice_references || "—")}</span>`,
						S.money(x.invoice_total, x.currency),
						`<span class="spos-muted">${S.esc(__(x.return_status || "—"))}</span>`,
					]),
				}) + (r.has_more ? `<div class="spos-panel-foot"><button class="btn btn-default btn-sm spos-load-more">${__("Load more")}</button></div>` : "")
				: S.empty_state(query ? __("No completed sale matches “{0}”.", [S.esc(query)]) : __("No completed sale found."), "change"),
		}));
	}

	async open(sale) {
		const S = this.S;
		this.sale = sale;
		const lines = await S.get("returns.get_returnable", { transaction: sale });
		const $c = this.$body.find(".spos-lines").prop("hidden", false);
		const by_site = {};
		lines.forEach((l) => (by_site[l.site_connection] = by_site[l.site_connection] || []).push(l));
		$c.html(`
			<header><h5>${__("Return from {0}", [S.esc(sale)])}</h5><div class="spos-panel-tools"><a href="/desk/spos-transactions/${encodeURIComponent(sale)}">${__("Open sale")}</a></div></header>
			<div class="spos-note">${__("Each line goes back only to the business that sold it, as a credit note against that business's original invoice.")}</div>
			${lines.some((l) => l.is_free_item) ? `<div class="spos-note">${__("Free items from a business's scheme can be returned on their own. Paid items that earned free items can be returned only together with those free items, because ERPNext does not take a scheme back on a credit note.")}</div>` : ""}
			${Object.entries(by_site).map(([site, rows]) => `
				<div class="spos-preview-site">
					<div class="spos-preview-head"><div>${S.site_badge(site, site)} ${__("Original invoice")}: <b>${S.esc(rows[0].remote_invoice || "—")}</b></div></div>
					${S.table({
						cols: [{ label: __("Item") }, { label: __("Sold"), cls: "text-right" }, { label: __("Already returned"), cls: "text-right" },
							{ label: __("Rate"), cls: "text-right" }, { label: __("Return qty"), cls: "text-right spos-qty-input-cell", width: "150px" }],
						min: 740,
						rows: rows.map((l) => [
							`${S.esc(l.item_name)}${l.is_free_item ? ` <span class="spos-free-chip">${__("Free")}</span>` : ""}<div class="spos-muted">${S.esc(l.item_code)}${
								(l.scheme_titles || []).length ? " · " + __("Scheme: {0}", [l.scheme_titles.map((t) => S.esc(t)).join(", ")]) : ""}</div>${l.invoiced ? "" : `<div class="spos-error-text">${__("Never invoiced on this business: cannot be returned.")}</div>`}`,
							`${S.esc(l.qty)} ${S.esc(l.uom)}`,
							S.esc(l.returned_qty || 0),
							S.money(l.rate),
							`<input type="number" class="form-control input-sm spos-rqty" min="0" max="${S.esc(l.returnable_qty)}" step="any" value="0" aria-label="${__("Return quantity for {0}", [S.esc(l.item_name)])}"
								data-line="${S.esc(l.original_item)}" ${l.returnable_qty > 0 ? "" : "disabled"}><div class="spos-muted">${__("max {0}", [S.esc(l.returnable_qty)])}</div>`,
						]),
					})}
				</div>`).join("")}
			<div class="spos-panel-foot"><button class="btn btn-primary spos-create">${__("Create return and review")}</button></div>`);
		$c[0].scrollIntoView({ block: "start" });
		$c.find(".spos-create").on("click", () => this.create());
	}

	async create() {
		const S = this.S;
		const lines = [];
		let invalid = false;
		this.$body.find(".spos-rqty").each((_, el) => {
			const qty = flt($(el).val());
			if (qty > flt($(el).attr("max"))) invalid = true;
			if (qty > 0) lines.push({ original_item: $(el).attr("data-line"), qty });
		});
		if (invalid) return frappe.msgprint(__("A return quantity is more than what can still be returned."));
		if (!lines.length) return frappe.msgprint(__("Enter a quantity for at least one item."));
		let ret;
		try {
			ret = await S.call("returns.create_return", { transaction: this.sale, lines: JSON.stringify(lines) }, { freeze: true });
		} catch (e) {
			return; // the server's reason (quantities, a scheme's free items) is already shown
		}
		this.review(ret.name, true);
	}

	async review(name, prepare) {
		const S = this.S;
		let p;
		try {
			p = prepare
				? await S.call("checkout.prepare_checkout", { transaction: name }, { freeze: true, freeze_message: __("Each business is preparing its credit note…") })
				: await S.get("checkout.get_preview", { transaction: name });
		} catch (e) {
			return;
		}
		const d = new frappe.ui.Dialog({ title: __("Review return {0}", [name]), size: "large", fields: [{ fieldtype: "HTML", fieldname: "body" }] });
		d.fields_dict.body.$wrapper.html(p.sites.map((s) => `
			<div class="spos-preview-site ${s.error ? "has-error" : ""}">
				<div class="spos-preview-head"><div>${S.site_badge(s.site_name, s.site_connection)} <b>${S.esc(s.company)}</b></div>${S.indicator(s.error ? "Failed" : s.status)}</div>
				${s.error ? `<div class="spos-error-text">${S.esc(s.error)}</div>` : ""}
				<table class="spos-table">${s.items.map((i) => `<tr><td>${S.esc(i.item_name)}</td><td class="text-right">${S.esc(i.qty)} ${S.esc(i.uom)}</td><td class="text-right">${S.money(i.amount, s.currency)}</td></tr>`).join("")}</table>
				${s.error ? "" : `<div class="spos-preview-totals"><b>${__("Credit")}: ${S.money(s.rounded_total || s.grand_total, s.currency)}</b></div>`}
			</div>`).join("") + `<div class="spos-note">${__("After the credit notes are created, record the refund on the return (Record refund). Only a cash refund is taken from your open counter drawer.")}</div>`);
		if (p.ready) {
			const request_id = frappe.utils.get_random(16);
			d.set_primary_action(__("Confirm and create credit notes"), async () => {
				d.get_primary_btn().prop("disabled", true);
				try {
					const st = await S.call("checkout.confirm_checkout", { transaction: name, preview_hash: p.preview_hash, request_id });
					d.hide();
					frappe.show_alert({ message: __("Return {0}: {1}", [name, __(st.status)]), indicator: st.status === "Completed" ? "green" : "orange" });
					frappe.set_route("spos-transactions", name);
				} catch (e) {
					d.get_primary_btn().prop("disabled", false);
				}
			});
		} else {
			d.set_primary_action(__("Review again"), () => {
				d.hide();
				this.review(name, true);
			});
		}
		d.set_secondary_action_label(__("Cancel return"));
		d.set_secondary_action(async () => {
			d.hide();
			await S.call("checkout.cancel_transaction", { transaction: name }, { freeze: true });
			frappe.show_alert({ message: __("Return {0} cancelled.", [name]), indicator: "gray" });
			this.open(this.sale);
		});
		d.show();
	}
}
