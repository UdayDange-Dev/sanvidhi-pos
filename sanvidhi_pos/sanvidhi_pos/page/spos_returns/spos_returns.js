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
		this.$body = $(`<div>
			<div class="spos-toolbar"><input type="search" class="form-control spos-q" style="max-width:360px" placeholder="${__("Find a sale: transaction, customer or invoice")}"></div>
			<div class="spos-card spos-sales"></div>
			<div class="spos-card spos-lines" style="margin-top:12px;display:none"></div>
		</div>`).appendTo(page.main);
		this.$body.find(".spos-q").on("input", frappe.utils.debounce(() => this.search(), 300));
		this.$body.on("click", "tr[data-sale]", (e) => frappe.set_route("spos-returns", $(e.currentTarget).attr("data-sale")));
	}

	route() {
		const sale = frappe.get_route()[1];
		if (sale) this.open(decodeURIComponent(sale));
		else {
			this.$body.find(".spos-lines").hide();
			this.search();
		}
	}

	async search() {
		const S = this.S;
		const rows = await S.get("returns.find_sales", { query: this.$body.find(".spos-q").val() });
		this.$body.find(".spos-sales").html(
			rows.length
				? `<table class="spos-table"><thead><tr><th>${__("Sale")}</th><th>${__("Date")}</th><th>${__("Customer")}</th><th>${__("Invoices")}</th><th class="text-right">${__("Total")}</th><th>${__("Returns")}</th></tr></thead><tbody>
					${rows.map((r) => `<tr class="spos-click" data-sale="${S.esc(r.name)}"><td><b>${S.esc(r.name)}</b></td><td>${S.datetime(r.posting_datetime)}</td>
						<td>${S.esc(r.customer_name || __("Walk-in"))}</td><td>${S.esc(r.invoice_references || "")}</td>
						<td class="text-right">${S.money(r.invoice_total, r.currency)}</td><td class="spos-muted">${S.esc(__(r.return_status || ""))}</td></tr>`).join("")}</tbody></table>`
				: S.empty_state(__("No completed sale found."))
		);
	}

	async open(sale) {
		const S = this.S;
		this.sale = sale;
		const lines = await S.get("returns.get_returnable", { transaction: sale });
		const $c = this.$body.find(".spos-lines").show();
		const by_site = {};
		lines.forEach((l) => (by_site[l.site_connection] = by_site[l.site_connection] || []).push(l));
		$c.html(`
			<h5>${__("Return from {0}", [S.esc(sale)])} <a class="small" href="/desk/spos-transactions/${encodeURIComponent(sale)}">${__("open sale")}</a></h5>
			<div class="spos-note">${__("Each line goes back only to the business that sold it, as a credit note against that business's original invoice.")}</div>
			${Object.entries(by_site).map(([site, rows]) => `
				<div class="spos-preview-site">
					<div class="spos-preview-head"><div>${S.site_badge(site, site)} ${__("Original invoice")}: <b>${S.esc(rows[0].remote_invoice || "—")}</b></div></div>
					<table class="spos-table"><thead><tr><th>${__("Item")}</th><th class="text-right">${__("Sold")}</th><th class="text-right">${__("Already returned")}</th>
						<th class="text-right">${__("Rate")}</th><th class="text-right" style="width:140px">${__("Return qty")}</th></tr></thead><tbody>
					${rows.map((l) => `<tr><td>${S.esc(l.item_name)}<div class="spos-muted">${S.esc(l.item_code)}</div>
							${l.invoiced ? "" : `<div class="spos-error-text">${__("Never invoiced on this business: cannot be returned.")}</div>`}</td>
						<td class="text-right">${S.esc(l.qty)} ${S.esc(l.uom)}</td><td class="text-right">${S.esc(l.returned_qty || 0)}</td>
						<td class="text-right">${S.money(l.rate)}</td>
						<td class="text-right"><input type="number" class="form-control input-sm spos-rqty" min="0" max="${l.returnable_qty}" step="any" value="0"
							data-line="${S.esc(l.original_item)}" ${l.returnable_qty > 0 ? "" : "disabled"}>
							<div class="spos-muted">${__("max {0}", [l.returnable_qty])}</div></td></tr>`).join("")}
					</tbody></table>
				</div>`).join("")}
			<div class="text-right"><button class="btn btn-primary spos-create">${__("Create return and review")}</button></div>`);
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
		const ret = await S.call("returns.create_return", { transaction: this.sale, lines: JSON.stringify(lines) }, { freeze: true });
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
			</div>`).join("") + `<div class="spos-note">${__("After the credit notes are created, record the refund on the return (Record refund). A cash refund is taken from your open counter drawer. Sanvidhi POS does not settle refunds between businesses.")}</div>`);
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
