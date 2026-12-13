// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Product Browser: the cached catalogue of every business, with its source site. Read-only.
// Managers can synchronise a business's catalogue from here.

frappe.pages["spos-products"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Product Browser"), single_column: true });
	$(wrapper).find(".layout-main-section").addClass("spos-page");
	frappe.breadcrumbs.add("Sanvidhi POS");
	frappe.require(["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"], () => {
		wrapper.view = new SposProducts(page);
	});
};

class SposProducts {
	constructor(page) {
		this.page = page;
		this.S = window.spos;
		this.S.nav_buttons(page, "spos-products");
		this.start = 0;
		this.rows = [];
		this.$body = $(`<div>
			<div class="spos-toolbar">
				<input type="search" class="form-control spos-q" placeholder="${__("Name, code or barcode")}">
				<select class="form-control spos-site"><option value="">${__("All businesses")}</option></select>
				<select class="form-control spos-group"><option value="">${__("All item groups")}</option></select>
				<label class="checkbox-inline spos-muted" style="margin:0"><input type="checkbox" class="spos-instock"> ${__("In stock only")}</label>
			</div>
			<div class="spos-note">${__("Prices and stock shown here are a cache of each business's own figures (time of last refresh shown per item). Checkout always asks the business again.")}</div>
			<div class="spos-card"><div class="spos-rows"></div><div class="spos-more"></div></div>
		</div>`).appendTo(page.main);
		this.$body.find("input, select").on("input change", frappe.utils.debounce(() => this.load(true), 300));
		this.$body.find(".spos-more").on("click", "button", () => this.load(false));
		this.init();
	}

	async init() {
		const S = this.S;
		const [sites, groups] = await Promise.all([S.get("pos.list_sites"), S.get("products.item_groups")]);
		this.sites = sites;
		sites.forEach((s) => this.$body.find(".spos-site").append(`<option value="${S.esc(s.name)}">${S.esc(s.site_name)}</option>`));
		groups.forEach((g) => this.$body.find(".spos-group").append(`<option value="${S.esc(g)}">${S.esc(g)}</option>`));
		if (frappe.user.has_role(["Sanvidhi POS Administrator", "Sanvidhi POS Manager", "System Manager"])) {
			sites.forEach((s) =>
				this.page.add_inner_button(s.site_name, () => this.sync(s), __("Synchronise products"))
			);
		}
		this.load(true);
	}

	async sync(site) {
		await this.S.call("connections.sync_products", { site_connection: site.name, background: 1 });
		frappe.show_alert({ message: __("Product synchronisation for {0} started in the background.", [this.S.esc(site.site_name)]), indicator: "blue" });
	}

	async load(reset) {
		const S = this.S;
		if (reset) {
			this.start = 0;
			this.rows = [];
		}
		const f = (sel) => this.$body.find(sel);
		const r = await S.get("products.browse_products", {
			query: f(".spos-q").val(), site: f(".spos-site").val(), item_group: f(".spos-group").val(),
			in_stock_only: f(".spos-instock").is(":checked") ? 1 : 0, start: this.start, page_length: 50,
		});
		this.rows = this.rows.concat(r.items);
		this.start += r.items.length;
		f(".spos-rows").html(this.rows.length
			? `<table class="spos-table"><thead><tr><th>${__("Item")}</th><th>${__("Business")}</th><th>${__("Group")}</th><th>${__("UOM")}</th><th>${__("Barcodes")}</th>
				<th class="text-right">${__("Selling price")}</th><th class="text-right">${__("Stock")}</th><th>${__("Warehouse")}</th><th>${__("Refreshed")}</th></tr></thead><tbody>
				${this.rows.map((p) => `<tr><td><b>${S.esc(p.item_name)}</b><div class="spos-muted">${S.esc(p.item_code)}</div>
						${p.description ? `<div class="spos-muted" style="max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${S.esc(p.description)}</div>` : ""}</td>
					<td>${S.site_badge(p.site_name, p.site_connection)}</td><td>${S.esc(p.item_group || "")}</td>
					<td>${(p.uoms || []).map((u) => S.esc(u.uom) + (u.conversion_factor !== 1 ? ` (×${S.esc(u.conversion_factor)})` : "")).join(", ")}</td>
					<td class="spos-muted">${(p.barcodes || []).map(S.esc).join("<br>")}</td>
					<td class="text-right">${p.has_price ? S.money(p.selling_rate, p.currency) : `<span class="spos-stock-out">${__("No price")}</span>`}</td>
					<td class="text-right">${p.is_stock_item ? S.esc(flt(p.stock_qty)) : `<span class="spos-muted">${__("n/a")}</span>`}</td>
					<td class="spos-muted">${S.esc(p.warehouse || "")}</td><td class="spos-muted">${S.esc(p.fetched_at ? comment_when(p.fetched_at) : "")}</td></tr>`).join("")}
				</tbody></table>`
			: S.empty_state(__("No products. Configure a business site and synchronise its products.")));
		f(".spos-more").html(r.has_more ? `<div class="spos-more"><button class="btn btn-default btn-sm">${__("Load more")}</button></div>` : "");
	}
}
