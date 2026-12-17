// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Customer Management: a local customer and how it is identified on each business site.
// Mappings are made only by explicit action (link an existing remote customer, or create one when
// the business allows it and no likely duplicate exists). Nothing is merged automatically.

frappe.pages["spos-customers"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("POS Customers"), single_column: true });
	$(wrapper).find(".layout-main-section").addClass("spos-page");
	frappe.breadcrumbs.add("Sanvidhi POS");
	frappe.require(["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"], () => {
		wrapper.view = new SposCustomers(page);
	});
};

class SposCustomers {
	constructor(page) {
		this.page = page;
		this.S = window.spos;
		this.S.nav_buttons(page, "spos-customers");
		page.set_primary_action(__("New Customer"), () => this.create_local());
		this.$body = $(`<div class="spos-stack"><div class="spos-split is-master">
			<div><section class="spos-card spos-panel"><header><h5>${__("Customers")} <span class="spos-count is-info spos-shown"></span></h5></header>
				<input type="search" class="form-control spos-q" placeholder="${__("Name, mobile or email")}" aria-label="${__("Search customers")}">
				<div class="spos-list"></div></section></div>
			<div><section class="spos-card spos-panel spos-detail">${this.S.empty_state(__("Select a customer to see how it is linked on each business."), "customer")}</section></div>
		</div></div>`).appendTo(page.main);
		this.$body.find(".spos-q").on("input", frappe.utils.debounce(() => this.search(), 250));
		this.$body.on("click", "tr[data-i]", (e) => this.open(this.rows[Number($(e.currentTarget).attr("data-i"))]));
		this.$body.on("keydown", "tr[data-i]", (e) => e.key === "Enter" && this.open(this.rows[Number($(e.currentTarget).attr("data-i"))]));
		this.search();
	}

	async search() {
		const S = this.S;
		this.rows = await S.get("customers.search_customers", { query: this.$body.find(".spos-q").val(), limit: 50 });
		this.$body.find(".spos-shown").text(this.rows.length);
		this.$body.find(".spos-list").html(this.rows.length
			? `<table class="spos-table spos-customer-list"><tbody>${this.rows.map((r, i) => `<tr class="spos-click ${this.customer && this.customer.name === r.name ? "is-active" : ""}" tabindex="0" data-i="${i}" data-name="${S.esc(r.name)}"><td><b>${S.esc(r.customer_name)}</b>
				<div class="spos-muted spos-ellipsis">${S.esc([r.mobile_no, r.email_id].filter(Boolean).join(" · ")) || "—"}</div></td></tr>`).join("")}</tbody></table>`
			: S.empty_state(__("No customers found."), "customer"));
	}

	create_local() {
		const d = new frappe.ui.Dialog({
			title: __("New Customer"),
			fields: [
				{ fieldtype: "Data", fieldname: "customer_name", label: __("Name"), reqd: 1 },
				{ fieldtype: "Data", fieldname: "mobile_no", label: __("Mobile number"), reqd: 1 },
				{ fieldtype: "Data", fieldname: "email_id", label: __("Email"), options: "Email" },
				{ fieldtype: "Small Text", fieldname: "address", label: __("Address (optional)"), description: __("Kept on this POS only.") },
			],
			primary_action_label: __("Create"),
			primary_action: async (v) => {
				const c = await this.S.call("customers.create_customer", v);
				if (c.existing) frappe.show_alert({ message: this.S.esc(c.message), indicator: "blue" }, 6);
				d.hide();
				if (this.S.can("manage")) await this.S.ensure_customer(c.name).catch(() => {});
				this.open(c);
				this.search();
			},
		});
		d.show();
	}

	async open(customer) {
		const S = this.S;
		this.customer = customer;
		const rows = await S.get("customers.get_customer_sites", { customer: customer.name });
		const $d = this.$body.find(".spos-detail");
		this.$body.find(".spos-customer-list tr").removeClass("is-active").filter((_, el) => el.dataset.name === customer.name).addClass("is-active");
		const manager = S.can("manage");
		// Cashiers see whether the customer is ready on each business; the businesses' own references and the
		// manual link tool are for managers.
		const state = (r) => {
			const key = r.mapped ? "linked" : { Creating: "creating", "Outcome Unknown": "unknown", Failed: "failed", "Needs Verification": "choose" }[r.status] || "missing";
			const [label, color] = S.customer_state(key);
			return `<span class="indicator-pill ${color}">${S.esc(label)}</span>`;
		};
		$d.html(`<header><h5 class="spos-ellipsis">${S.esc(customer.customer_name)} <span class="spos-muted">${S.esc(customer.name)}</span></h5>
				<div class="spos-panel-tools">${S.can("manage") && rows.some((r) => !r.mapped) ? `<button type="button" class="btn btn-default btn-sm spos-ensure">${__("Set up everywhere")}</button>` : ""}
					<a href="/desk/spos-dues/${encodeURIComponent(customer.name)}">${__("Dues")}</a>
					<a href="/desk/customer/${encodeURIComponent(customer.name)}">${__("Open customer")}</a></div></header>
			<div class="spos-note">${__("A sale to this customer can only be invoiced on businesses where the customer is linked. Without a customer, each business's walk-in customer is used.")}</div>
			${rows.length
				? manager
					? S.table({
						cols: [{ label: __("Business") }, { label: __("Status") }, { label: __("Customer on that business") }, { label: __("How") }, { label: "", cls: "text-right" }],
						min: 640,
						rows: rows.map((r) => [
							S.site_badge(r.site_name, r.site_connection),
							state(r),
							r.mapped ? `<b>${S.esc(r.remote_customer)}</b><div class="spos-muted">${S.esc(r.remote_customer_name || "")}</div>` : `<span class="spos-muted">${__("Not linked")}</span>`,
							`<span class="spos-muted">${S.esc(__(r.mapping_source || "—"))}</span>`,
							`<button class="btn btn-xs btn-default spos-link" data-site="${S.esc(r.site_connection)}" data-name="${S.esc(r.site_name)}" data-create="${r.allow_customer_creation ? 1 : 0}">${r.mapped ? __("Change") : __("Link")}</button>`,
						]),
					})
					: S.table({
						cols: [{ label: __("Business") }, { label: __("Status") }],
						rows: rows.map((r) => [S.site_badge(r.site_name, r.site_connection), state(r)]),
					})
				: S.empty_state(__("No business sites are enabled."), "integration")}`);
		// stacked layout (tablets, phones): the detail is below the list, so bring it into view
		if (window.matchMedia("(max-width: 992px)").matches) $d[0].scrollIntoView({ block: "start" });
		$d.find(".spos-ensure").on("click", async () => {
			await S.ensure_customer(customer.name).catch(() => {});
			this.open(customer);
		});
		$d.find(".spos-link").on("click", (e) => {
			const $b = $(e.currentTarget);
			this.link($b.attr("data-site"), $b.attr("data-name"), $b.attr("data-create") === "1");
		});
	}

	link(site, site_name, can_create) {
		const S = this.S;
		let rows = [];
		const d = new frappe.ui.Dialog({
			title: __("Link on {0}", [S.esc(site_name)]),
			size: "large",
			fields: [
				{ fieldtype: "Data", fieldname: "q", label: __("Search customers on {0}", [S.esc(site_name)]), default: this.customer.customer_name },
				{ fieldtype: "HTML", fieldname: "results" },
			],
		});
		if (can_create) {
			d.set_primary_action(__("Create on {0}", [S.esc(site_name)]), async () => {
				const r = await S.call("customers.create_remote_customer", { customer: this.customer.name, site_connection: site }, { freeze: true });
				if (!r.created) {
					frappe.show_alert({ message: S.esc(r.message), indicator: "orange" }, 8);
					rows = r.candidates || [];
					render();
					return;
				}
				d.hide();
				this.open(this.customer);
			});
		}
		const $res = d.fields_dict.results.$wrapper;
		const render = () => $res.html(rows.length
			? `<table class="spos-table">${rows.map((r, i) => `<tr><td><b>${S.esc(r.customer_name)}</b><div class="spos-muted">${S.esc(r.name)}</div></td>
				<td>${S.esc(r.mobile_no || "")}</td><td>${S.esc(r.email_id || "")}</td>
				<td class="text-right"><button class="btn btn-xs btn-default" data-i="${i}">${__("Link")}</button></td></tr>`).join("")}</table>`
			: S.empty_state(__("No matching customer on this business.")));
		$res.on("click", "button[data-i]", async (e) => {
			await S.call("customers.link_remote_customer", { customer: this.customer.name, site_connection: site, remote_customer: rows[Number($(e.currentTarget).attr("data-i"))].name }, { freeze: true });
			d.hide();
			this.open(this.customer);
		});
		const search = frappe.utils.debounce(async () => {
			try {
				rows = await S.get("customers.search_remote_customers", { site_connection: site, query: d.get_value("q") || "" });
				render();
			} catch (e) {
				$res.html(S.empty_state(__("Could not search this business."), "triangle-alert"));
			}
		}, 400);
		d.fields_dict.q.$input.on("input", search);
		search();
		d.show();
	}
}
