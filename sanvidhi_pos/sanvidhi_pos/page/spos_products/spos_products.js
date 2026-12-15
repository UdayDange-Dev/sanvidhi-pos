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

		this.rows = [];
		this.$body = $(`<div class="spos-stack">
			<div class="spos-toolbar">
				<input type="search" class="form-control spos-q" placeholder="${__("Name, code or barcode")}" aria-label="${__("Search products")}">
				<select class="form-control spos-site" aria-label="${__("Business")}"><option value="">${__("All businesses")}</option></select>
				<select class="form-control spos-group" aria-label="${__("Item group")}"><option value="">${__("All item groups")}</option></select>
				<label class="spos-check"><input type="checkbox" class="spos-instock"> ${__("In stock only")}</label>
			</div>
			<div class="spos-note">${__("Prices and stock shown here are a cache of each business's own figures (time of last refresh shown per item). Checkout always asks the business again.")}</div>
			<section class="spos-card spos-panel"><header><h5>${__("Products")} <span class="spos-count is-info spos-shown"></span></h5></header>
				<div class="spos-rows"></div><div class="spos-more"></div></section>
		</div>`).appendTo(page.main);
		this.$body.find("input, select").on("input change", frappe.utils.debounce(() => this.load(true), 300));
		this.$body.find(".spos-more").on("click", "button", (e) => {
			$(e.currentTarget).prop("disabled", true);
			this.load(false);
		});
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
		const seq = reset ? (this.seq = (this.seq || 0) + 1) : this.seq;
		const f = (sel) => this.$body.find(sel);
		const r = await S.get("products.browse_products", {
			query: f(".spos-q").val(), site: f(".spos-site").val(), item_group: f(".spos-group").val(),
			in_stock_only: f(".spos-instock").is(":checked") ? 1 : 0, start: reset ? 0 : this.rows.length, page_length: 50,
		});
		if (seq !== this.seq) return; // filters changed while this page was loading
		const key = (x) => `${x.site_connection}:${x.item_code}`;
		const have = reset ? [] : this.rows;
		const seen = new Set(have.map(key));
		this.rows = have.concat(r.items.filter((x) => !seen.has(key(x))));
		f(".spos-shown").text(this.rows.length);
		f(".spos-rows").html(this.rows.length
			? S.table({
				cols: [{ label: __("Item") }, { label: __("Business") }, { label: __("Group") }, { label: __("UOM") },
					{ label: __("Selling price"), cls: "text-right" }, { label: __("Stock"), cls: "text-right" }],
				min: 740,
				rows: this.rows.map((p) => [
					`<b>${S.esc(p.item_name)}</b><div class="spos-muted">${S.esc(p.item_code)}${(p.barcodes || []).length ? ` · ${__("Barcode")}: ${(p.barcodes || []).map(S.esc).join(", ")}` : ""}</div>${p.description ? `<div class="spos-muted spos-desc" title="${S.esc(p.description)}">${S.esc(p.description)}</div>` : ""}`,
					S.site_badge(p.site_name, p.site_connection),
					S.esc(p.item_group || "—"),
					(p.uoms || []).map((u) => S.esc(u.uom) + (u.conversion_factor !== 1 ? ` (×${S.esc(u.conversion_factor)})` : "")).join(", ") || "—",
					p.has_price ? S.money(p.selling_rate, p.currency) : `<span class="spos-stock-out">${__("No price")}</span>`,
					`${p.is_stock_item ? S.esc(flt(p.stock_qty)) : `<span class="spos-muted">${__("n/a")}</span>`}
						<div class="spos-muted spos-xs">${S.esc(p.warehouse || "")}${p.warehouse ? " · " : ""}${__("refreshed {0}", [S.when(p.fetched_at)])}</div>`,
				]),
			})
			: S.empty_state(__("No products. Configure a business site and synchronise its products."), "stock"));
		f(".spos-more").html(r.has_more ? `<button class="btn btn-default btn-sm">${__("Load more")}</button>` : "");
	}
}
