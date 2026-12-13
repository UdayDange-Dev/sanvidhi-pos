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
		this.$body = $(`<div class="spos-grid" style="grid-template-columns:minmax(260px,1fr) minmax(0,2fr)">
			<div class="spos-card"><input type="search" class="form-control spos-q" placeholder="${__("Name, mobile or email")}" style="margin-bottom:8px"><div class="spos-list"></div></div>
			<div class="spos-card spos-detail">${this.S.empty_state(__("Select a customer to see how it is linked on each business."), "users")}</div>
		</div>`).appendTo(page.main);
		this.$body.find(".spos-q").on("input", frappe.utils.debounce(() => this.search(), 250));
		this.$body.on("click", "tr[data-i]", (e) => this.open(this.rows[Number($(e.currentTarget).attr("data-i"))]));
		this.search();
	}

	async search() {
		const S = this.S;
		this.rows = await S.get("customers.search_customers", { query: this.$body.find(".spos-q").val(), limit: 50 });
		this.$body.find(".spos-list").html(this.rows.length
			? `<table class="spos-table">${this.rows.map((r, i) => `<tr class="spos-click" data-i="${i}"><td><b>${S.esc(r.customer_name)}</b>
				<div class="spos-muted">${S.esc([r.mobile_no, r.email_id].filter(Boolean).join(" · "))}</div></td></tr>`).join("")}</table>`
			: S.empty_state(__("No customers found.")));
	}

	create_local() {
		const d = new frappe.ui.Dialog({
			title: __("New Customer"),
			fields: [
				{ fieldtype: "Data", fieldname: "customer_name", label: __("Customer Name"), reqd: 1 },
				{ fieldtype: "Data", fieldname: "mobile_no", label: __("Mobile") },
				{ fieldtype: "Data", fieldname: "email_id", label: __("Email"), options: "Email" },
			],
			primary_action_label: __("Create"),
			primary_action: async (v) => {
				const c = await this.S.call("customers.create_customer", v);
				d.hide();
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
		$d.html(`<h5>${S.esc(customer.customer_name)} <span class="spos-muted">${S.esc(customer.name)}</span>
				<a class="small" href="/desk/customer/${encodeURIComponent(customer.name)}">${__("open")}</a></h5>
			<div class="spos-note">${__("A sale to this customer can only be invoiced on businesses where the customer is linked. Without a customer, each business's walk-in customer is used.")}</div>
			<table class="spos-table"><thead><tr><th>${__("Business")}</th><th>${__("Customer on that business")}</th><th>${__("How")}</th><th></th></tr></thead><tbody>
			${rows.map((r) => `<tr><td>${S.site_badge(r.site_name, r.site_connection)}</td>
				<td>${r.mapped ? `<b>${S.esc(r.remote_customer)}</b><div class="spos-muted">${S.esc(r.remote_customer_name || "")}</div>` : `<span class="spos-muted">${__("Not linked")}</span>`}</td>
				<td class="spos-muted">${S.esc(__(r.mapping_source || ""))}</td>
				<td class="text-right"><button class="btn btn-xs btn-default spos-link" data-site="${S.esc(r.site_connection)}" data-name="${S.esc(r.site_name)}" data-create="${r.allow_customer_creation ? 1 : 0}">
					${r.mapped ? __("Change") : __("Link")}</button></td></tr>`).join("") || `<tr><td colspan="4">${S.empty_state(__("No business sites are enabled."))}</td></tr>`}
			</tbody></table>`);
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
				$res.html(S.empty_state(__("Could not search this business."), "alert-triangle"));
			}
		}, 400);
		d.fields_dict.q.$input.on("input", search);
		search();
		d.show();
	}
}
