// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt

// Sanvidhi POS landing page. Navigation foundation only: the sections below are placeholders
// and perform no billing, checkout or remote-site calls.

frappe.pages["sanvidhi-pos-home"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Sanvidhi POS Home"),
		single_column: true,
	});

	frappe.breadcrumbs.add("Sanvidhi POS");
	wrapper.sanvidhi_pos_home = new sanvidhi_pos.PosHome(page);
};

frappe.provide("sanvidhi_pos");

sanvidhi_pos.PosHome = class PosHome {
	constructor(page) {
		this.page = page;
		this.render();
	}

	sections() {
		return [
			{
				key: "pos-terminal",
				icon: "monitor",
				title: __("POS Terminal"),
				description: __("Open a counter session and start billing."),
			},
			{
				key: "new-sale",
				icon: "shopping-cart",
				title: __("New Sale"),
				description: __("One cart for items from every connected ERPNext site."),
			},
			{
				key: "transactions",
				icon: "receipt",
				title: __("Transactions"),
				description: __("Past sales with the invoice reference from each site."),
			},
			{
				key: "settings",
				icon: "settings",
				title: __("Settings"),
				description: __("Connected ERPNext sites and POS preferences."),
			},
		];
	}

	render() {
		const esc = frappe.utils.escape_html;
		const cards = this.sections()
			.map(
				(s) => `
				<div class="sp-card" data-section="${esc(s.key)}">
					<div class="sp-card-icon">${frappe.utils.icon(s.icon, "md")}</div>
					<div class="sp-card-body">
						<div class="sp-card-title">${esc(s.title)}</div>
						<div class="sp-card-text">${esc(s.description)}</div>
					</div>
					<span class="indicator-pill gray sp-card-badge">${esc(__("Coming soon"))}</span>
				</div>`
			)
			.join("");

		$(this.page.body).html(`
			<div class="sanvidhi-pos-home">
				<div class="sp-hero">
					<h2 class="sp-title">${esc(__("Sanvidhi POS"))}</h2>
					<p class="sp-tagline">${esc(__("One Checkout. Multiple Businesses. One Experience."))}</p>
					<p class="sp-welcome">
						${esc(
							__(
								"Welcome! Sanvidhi POS brings sales for several ERPNext sites into one checkout. Each site keeps its own items, stock, prices, taxes and invoices."
							)
						)}
					</p>
				</div>
				<div class="sp-grid">${cards}</div>
			</div>
		`);

		$(this.page.body)
			.find(".sp-card")
			.on("click", (e) => {
				const title = $(e.currentTarget).find(".sp-card-title").text();
				frappe.show_alert({
					message: __("{0} is not available yet.", [title]),
					indicator: "blue",
				});
			});
	}
};
