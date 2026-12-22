// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// POS Terminal: one cart, several businesses.
// The browser holds only the cashier's choices (site, item, qty, UOM, discount). Prices shown while
// shopping are estimates from the product cache; at checkout each business site prices its own
// draft invoice and the cashier confirms exactly those figures.

frappe.pages["spos-terminal"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("POS Counter"), single_column: true });
	$(wrapper).find(".layout-main-section").addClass("spos-page");
	frappe.breadcrumbs.add("Sanvidhi POS");
	frappe.require(
		["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"],
		() => frappe.require("/assets/sanvidhi_pos/js/sanvidhi_pos/counter.js", () => (wrapper.terminal = new SposTerminal(page, wrapper)))
	);
};

frappe.pages["spos-terminal"].on_page_show = function (wrapper) {
	wrapper.terminal && wrapper.terminal.focus_search();
};

class SposTerminal {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = wrapper;
		this.S = window.spos;
		this.lines = [];
		this.customer = null; // {name, customer_name}
		this.txn = null; // server cart name
		this.products = [];
		this.start = 0;
		this.filters = { query: "", site: "", item_group: "", in_stock_only: 0 };
		this.save_timer = null;
		this.saving = Promise.resolve();
		this.make_layout();
		this.bind_keys();
		this.load_context();
	}

	// ------------------------------------------------------------------ setup

	make_layout() {
		const S = this.S;
		this.page.set_secondary_action(__("Held Carts"), () => this.show_held());
		// Tablets and phones: the cart is below the products, so the header carries a jump to it (hidden on desktop).
		this.page.btn_primary.addClass("spos-cart-jump");
		this.update_cart_jump(0);
		this.page.add_menu_item(__("Switch POS Profile"), () => this.choose_profile(true));
		this.page.add_menu_item(__("Switch POS Counter"), () => this.choose_terminal(true));
		this.page.add_menu_item(__("Open Counter"), () => this.open_counter());
		this.page.add_menu_item(__("Cash In"), () => this.cash_movement("Cash In"));
		this.page.add_menu_item(__("Cash Out"), () => this.cash_movement("Cash Out"));
		this.page.add_menu_item(__("Close Counter"), () => this.close_counter());
		this.page.add_menu_item(__("Counter Details"), () => this.counter_details());
		this.page.add_menu_item(__("Refresh prices and stock in cart"), () => this.refresh_cart_prices());
		this.page.add_menu_item(__("Keyboard shortcuts"), () => this.show_shortcuts());
		S.nav_buttons(this.page, "spos-terminal");

		this.$body = $(`
			<div class="spos-terminal">
				<div class="spos-left">
					<div class="spos-search-row">
						<input type="search" class="form-control spos-search" autocomplete="off"
							placeholder="${__("Search items or scan a barcode")}  ( / )" aria-label="${__("Search items or scan a barcode")}">
						<select class="form-control spos-site-filter" aria-label="${__("Business")}"><option value="">${__("All businesses")}</option></select>
					</div>
					<div class="spos-toolbar">
						<label class="spos-check"><input type="checkbox" class="spos-instock"> ${__("In stock only")}</label>
						<span class="spos-muted spos-result-info"></span>
					</div>
					<div class="spos-chips"></div>
					<div class="spos-products"></div>
					<div class="spos-more"></div>
				</div>
				<div class="spos-right">
					<div class="spos-card spos-cart">
						<div class="spos-cart-head">
							<h5>${__("Cart")} <span class="spos-muted spos-cart-ref"></span></h5>
							<span class="spos-muted spos-profile-name"></span>
						</div>
						<div class="spos-counter-bar"></div>
						<div class="spos-customer">
							${frappe.utils.icon("users", "sm")}
							<div class="spos-cust-name">${__("Walk-in customer")}</div>
							<button class="btn btn-default btn-xs spos-cust-btn">${__("Customer")}<span class="spos-kbd">F4</span></button>
						</div>
						<div class="spos-cust-sites spos-muted"></div>
						<div class="spos-cart-lines"></div>
						<div class="spos-totals">
							<div><span>${__("Items")}</span><span class="spos-total-qty">0</span></div>
							<div class="spos-disc-row spos-hide"><span>${__("Subtotal")}</span><span class="spos-subtotal"></span></div>
							<div class="spos-disc-row spos-hide"><span>${__("Item discounts")}</span><span class="spos-item-disc"></span></div>
							<div class="spos-scheme-row spos-hide"><span>${__("Scheme discounts (estimate)")}</span><span class="spos-scheme-disc"></span></div>
							<div class="spos-bill-row">
								<button class="btn btn-default btn-xs spos-bill-disc-btn">${__("Apply Bill Discount")}</button>
								<span class="spos-bill-disc"></span>
							</div>
							<div><span>${__("Estimated total")}</span><span class="spos-grand spos-est-total">—</span></div>
							<div class="spos-note">${__("Final prices, taxes and GST are calculated by each business at checkout.")}</div>
						</div>
						<div class="spos-actions">
							<button class="btn btn-default spos-clear-btn">${__("Clear")}</button>
							<button class="btn btn-default spos-hold-btn">${__("Hold")}<span class="spos-kbd">F8</span></button>
							<button class="btn btn-primary spos-checkout-btn">${__("Checkout")}<span class="spos-kbd is-inverse">F9</span></button>
						</div>
					</div>
				</div>
			</div>`).appendTo(this.page.main);

		this.$search = this.$body.find(".spos-search");
		this.$products = this.$body.find(".spos-products");
		this.$lines = this.$body.find(".spos-cart-lines");

		this.$search.on("input", frappe.utils.debounce(() => {
			this.filters.query = this.$search.val().trim();
			this.load_products(true);
		}, 250));
		this.$search.on("keydown", (e) => {
			if (e.key === "Enter") {
				e.preventDefault();
				const code = this.$search.val().trim();
				if (code) this.scan(code);
			}
		});
		this.$body.find(".spos-site-filter").on("change", (e) => {
			this.filters.site = $(e.target).val();
			this.load_products(true);
		});
		this.$body.find(".spos-instock").on("change", (e) => {
			this.filters.in_stock_only = e.target.checked ? 1 : 0;
			this.load_products(true);
		});
		this.$body.on("click", ".spos-chip", (e) => {
			this.filters.item_group = $(e.currentTarget).attr("data-group") || "";
			this.$body.find(".spos-chip").removeClass("active");
			$(e.currentTarget).addClass("active");
			this.load_products(true);
		});
		this.$products.on("click keydown", ".spos-product", (e) => {
			if (e.type === "keydown" && e.key !== "Enter" && e.key !== " ") return;
			e.preventDefault();
			const p = this.products[Number($(e.currentTarget).attr("data-idx"))];
			if (p) this.add_product(p);
		});
		this.$body.find(".spos-more").on("click", "button", () => this.load_products(false));
		this.$body.find(".spos-cust-btn").on("click", () => this.choose_customer());
		this.$body.find(".spos-clear-btn").on("click", () => this.clear_cart(true));
		this.$body.find(".spos-hold-btn").on("click", () => this.hold());
		this.$body.find(".spos-checkout-btn").on("click", () => this.checkout());
		this.$body.find(".spos-counter-bar").on("click", "[data-counter]", (e) => {
			const action = $(e.currentTarget).attr("data-counter");
			({ open: () => this.open_counter(), in: () => this.cash_movement("Cash In"), out: () => this.cash_movement("Cash Out"),
				close: () => this.close_counter(), details: () => this.counter_details(), terminal: () => this.choose_terminal(true) })[action]();
		});

		this.$lines.on("click", ".spos-inc", (e) => this.change_qty(this.line_idx(e), +1));
		this.$lines.on("click", ".spos-dec", (e) => this.change_qty(this.line_idx(e), -1));
		this.$lines.on("click", ".spos-remove", (e) => this.remove_line(this.line_idx(e)));
		this.$lines.on("change", ".spos-qty-input", (e) => this.set_qty(this.line_idx(e), $(e.target).val()));
		this.$lines.on("change", ".spos-uom", (e) => this.set_uom(this.line_idx(e), $(e.target).val()));
		this.$lines.on("click", ".spos-disc-btn", (e) => this.discount_dialog(this.line_idx(e)));
		this.$lines.on("click", ".spos-scheme-refresh", (e) => {
			e.preventDefault();
			this.load_schemes(true);
		});
		this.$body.find(".spos-bill-disc-btn").on("click", () => this.discount_dialog(null));
	}

	bind_keys() {
		const route_is_mine = () => frappe.get_route()[0] === "spos-terminal";
		$(document).off("keydown.spos_terminal").on("keydown.spos_terminal", (e) => {
			if (!route_is_mine() || $(".modal.show").length) return;
			const typing = $(e.target).is("input, textarea, select");
			if (e.key === "F2" || (e.key === "/" && !typing)) {
				e.preventDefault();
				this.focus_search();
			} else if (e.key === "F4") {
				e.preventDefault();
				this.choose_customer();
			} else if (e.key === "F8") {
				e.preventDefault();
				this.hold();
			} else if (e.key === "F9" || (e.key === "Enter" && (e.ctrlKey || e.metaKey))) {
				e.preventDefault();
				this.checkout();
			} else if (e.key === "Escape" && $(e.target).is(this.$search)) {
				this.$search.val("").trigger("input");
			}
		});
	}

	show_shortcuts() {
		frappe.msgprint({
			title: __("Keyboard shortcuts"),
			message: `<table class="table table-sm">
				<tr><td><kbd>/</kbd> ${__("or")} <kbd>F2</kbd></td><td>${__("Search / scan")}</td></tr>
				<tr><td><kbd>Enter</kbd> ${__("in search")}</td><td>${__("Add the scanned barcode or item code")}</td></tr>
				<tr><td><kbd>F4</kbd></td><td>${__("Select customer")}</td></tr>
				<tr><td><kbd>F8</kbd></td><td>${__("Hold cart")}</td></tr>
				<tr><td><kbd>F9</kbd> ${__("or")} <kbd>Ctrl+Enter</kbd></td><td>${__("Checkout")}</td></tr>
				<tr><td><kbd>Esc</kbd></td><td>${__("Clear search")}</td></tr></table>`,
		});
	}

	focus_search() {
		setTimeout(() => this.$search && this.$search.trigger("focus"), 50);
	}

	storage_key() {
		return `sanvidhi_pos:cart:${frappe.session.user}:${this.profile ? this.profile.name : ""}`;
	}

	async load_context(profile_name) {
		const wanted = profile_name || localStorage.getItem("sanvidhi_pos:profile") || undefined;
		try {
			this.ctx = await this.S.get("pos.get_pos_context", { pos_profile: wanted });
		} catch (e) {
			localStorage.removeItem("sanvidhi_pos:profile");
			this.ctx = await this.S.get("pos.get_pos_context", {});
		}
		if (!this.ctx.profile) return this.choose_profile(false);
		this.profile = this.ctx.profile;
		localStorage.setItem("sanvidhi_pos:profile", this.profile.name);
		this.$body.find(".spos-profile-name").text(this.profile.name);
		const $site = this.$body.find(".spos-site-filter").empty().append(`<option value="">${__("All businesses")}</option>`);
		(this.profile.sites || []).forEach((s) => $site.append(`<option value="${this.S.esc(s.name)}">${this.S.esc(s.site_name)}</option>`));
		if (!(this.profile.sites || []).length) {
			this.$products.html(this.S.empty_state(__("No enabled business sites in POS profile {0}.", [this.profile.name]), "triangle-alert"));
			return;
		}
		await this.pick_terminal();
		this.load_groups();
		this.load_products(true);
		const saved = localStorage.getItem(this.storage_key());
		if (saved) this.restore(saved, true);
		else this.render_cart();
		this.focus_search();
	}

	choose_profile(allow_cancel) {
		const profiles = (this.ctx && this.ctx.profiles) || [];
		if (!profiles.length) {
			this.$products.html(this.S.empty_state(__("You are not assigned to any enabled Sanvidhi POS Profile. Ask a POS manager."), "lock"));
			return;
		}
		const d = new frappe.ui.Dialog({
			title: __("Select POS Profile"),
			fields: [{ fieldtype: "Select", fieldname: "profile", label: __("POS Profile"), options: profiles, reqd: 1 }],
			primary_action_label: __("Open"),
			primary_action: ({ profile }) => {
				d.hide();
				this.reset_cart();
				this.terminal = null;
				this.load_context(profile);
			},
		});
		if (!allow_cancel) d.$wrapper.find(".modal-header .btn-modal-close").hide();
		d.show();
	}

	// ------------------------------------------------------------------ products

	async load_groups() {
		const groups = await this.S.get("products.item_groups", { pos_profile: this.profile.name });
		const $chips = this.$body.find(".spos-chips").empty();
		$chips.append(`<button class="spos-chip active" data-group="">${__("All")}</button>`);
		groups.forEach((g) => $chips.append(`<button class="spos-chip" data-group="${this.S.esc(g)}">${this.S.esc(g)}</button>`));
	}

	async load_products(reset) {
		if (!this.profile) return;
		if (reset) {
			this.start = 0;
			this.products = [];
		}
		const seq = (this.product_seq = (this.product_seq || 0) + 1);
		if (reset) this.$products.html(`<div class="spos-empty">${__("Loading…")}</div>`);
		try {
			const r = await this.S.get("products.search_products", {
				pos_profile: this.profile.name,
				query: this.filters.query,
				site: this.filters.site,
				item_group: this.filters.item_group,
				in_stock_only: this.filters.in_stock_only,
				start: this.start,
				page_length: 40,
			});
			if (seq !== this.product_seq) return; // a newer search is running
			this.products = this.products.concat(r.items);
			this.start += r.items.length;
			this.render_products(r.has_more);
		} catch (e) {
			this.$products.html(this.S.empty_state(__("Could not load products."), "triangle-alert"));
		}
	}

	render_products(has_more) {
		const S = this.S;
		if (!this.products.length) {
			this.$products.html(S.empty_state(this.filters.query ? __("No items match “{0}”.", [S.esc(this.filters.query)]) : __("No items yet. Ask a manager to synchronise products.")));
			this.$body.find(".spos-more").empty();
			this.$body.find(".spos-result-info").text("");
			return;
		}
		this.$products.html(
			this.products
				.map((p, idx) => {
					const out = p.is_stock_item && p.stock_qty <= 0;
					const stock_cls = !p.is_stock_item ? "spos-muted" : p.stock_qty <= 0 ? "spos-stock-out" : p.stock_qty < 5 ? "spos-stock-low" : "spos-stock-ok";
					const stock_txt = !p.is_stock_item ? __("Service") : __("Stock: {0}", [flt(p.stock_qty)]);
					const thumb = p.image_url
						? `<img src="${S.esc(p.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">`
						: S.esc((p.item_name || p.item_code).slice(0, 2).toUpperCase());
					return `<div class="spos-product ${out ? "is-out" : ""}" tabindex="0" role="button" data-idx="${idx}"
						title="${S.esc(p.item_name)} (${S.esc(p.item_code)})">
						<div class="spos-thumb">${thumb}</div>
						<div class="spos-pname">${S.esc(p.item_name)}</div>
						<div class="spos-muted spos-xs">${S.esc(p.item_code)}</div>
						<div>${S.site_badge(p.site_name, p.site_connection)}</div>
						${this.offer_html(p)}
						<div class="spos-pmeta">
							<span class="spos-price">${p.has_price ? S.money(p.selling_rate, p.currency) : `<span class="spos-stock-out">${__("No price")}</span>`}</span>
							<span class="${stock_cls}">${S.esc(stock_txt)}</span>
						</div>
					</div>`;
				})
				.join("")
		);
		this.$body.find(".spos-result-info").text(__("{0} items shown", [this.products.length]));
		this.$body.find(".spos-more").html(has_more ? `<button class="btn btn-default btn-sm">${__("Load more")}</button>` : "");
	}

	// An offer the business's own pricing rules have for this product. Only an indication: the business decides at
	// checkout whether it applies (quantity, customer, dates).
	offer_html(p) {
		const S = this.S;
		const offers = p.offers || [];
		if (!offers.length) return "";
		const first = offers[0];
		const label = first.text || first.title;
		const title = offers.map((o) => `${o.title}${o.text ? " — " + o.text : ""}${o.restricted ? " (" + __("for some customers") + ")" : ""}`).join("\n");
		return `<div class="spos-offer" title="${S.esc(title)}"><span class="spos-offer-tag">${__("Offer")}</span>
			<span class="spos-offer-text">${S.esc(label)}${offers.length > 1 ? " " + __("+{0} more", [offers.length - 1]) : ""}</span></div>`;
	}

	async scan(code) {
		let matches;
		try {
			matches = await this.S.get("products.scan_barcode", { pos_profile: this.profile.name, barcode: code });
		} catch (e) {
			return;
		}
		if (!matches.length) {
			frappe.show_alert({ message: __("No item found for {0}", [this.S.esc(code)]), indicator: "orange" });
			return;
		}
		const done = (p) => {
			this.add_product(p);
			this.$search.val("");
			this.filters.query = "";
			this.load_products(true);
		};
		if (matches.length === 1) return done(matches[0]);
		// The same code exists on several businesses: the cashier must choose.
		const d = new frappe.ui.Dialog({ title: __("Which business?"), fields: [{ fieldtype: "HTML", fieldname: "list" }] });
		d.fields_dict.list.$wrapper.html(
			matches
				.map((p, i) => `<button class="btn btn-default btn-block spos-pick" data-i="${i}">
					${this.S.site_badge(p.site_name, p.site_connection)} <b>${this.S.esc(p.item_name)}</b>
					<span>${this.S.money(p.selling_rate, p.currency)}</span></button>`)
				.join("")
		);
		d.fields_dict.list.$wrapper.on("click", ".spos-pick", (e) => {
			d.hide();
			done(matches[Number($(e.currentTarget).attr("data-i"))]);
		});
		d.show();
	}

	// ------------------------------------------------------------------ cart

	line_idx(e) {
		return Number($(e.target).closest("[data-line]").attr("data-line"));
	}

	factor(l, uom) {
		return flt((l.uoms.find((u) => u.uom === (uom || l.uom)) || {}).conversion_factor) || 1;
	}

	add_product(p) {
		if (!p.has_price) {
			frappe.show_alert({ message: __("{0} has no selling price on {1}.", [this.S.esc(p.item_name), this.S.esc(p.site_name)]), indicator: "red" });
			return;
		}
		let line = this.lines.find((l) => l.site_connection === p.site_connection && l.item_code === p.item_code && l.uom === p.stock_uom && !l.discount_type);
		if (line) line.qty = flt(line.qty) + 1;
		else {
			line = {
				site_connection: p.site_connection,
				site_name: p.site_name,
				item_code: p.item_code,
				item_name: p.item_name,
				qty: 1,
				uom: p.stock_uom,
				uoms: p.uoms && p.uoms.length ? p.uoms : [{ uom: p.stock_uom, conversion_factor: 1 }],
				base_rate: p.selling_rate,
				currency: p.currency,
				stock_qty: p.stock_qty,
				is_stock_item: p.is_stock_item,
				discount_type: null,
				discount_value: 0,
				discount_reason: "",
			};
			this.lines.push(line);
		}
		if (line.is_stock_item && this.stock_needed(line) > flt(line.stock_qty)) {
			frappe.show_alert({ message: __("Only {0} of {1} in stock at {2}.", [flt(line.stock_qty), this.S.esc(line.item_name), this.S.esc(line.site_name)]), indicator: "orange" });
		}
		this.changed();
	}

	stock_needed(line) {
		return this.lines
			.filter((l) => l.site_connection === line.site_connection && l.item_code === line.item_code)
			.reduce((sum, l) => sum + flt(l.qty) * this.factor(l), 0);
	}

	change_qty(i, delta) {
		const l = this.lines[i];
		if (!l) return;
		l.qty = Math.max(0, flt(l.qty) + delta);
		if (!l.qty) this.lines.splice(i, 1);
		this.changed();
	}

	set_qty(i, value) {
		const l = this.lines[i];
		if (!l) return;
		const qty = flt(value);
		if (qty <= 0) this.lines.splice(i, 1);
		else l.qty = qty;
		this.changed();
	}

	set_uom(i, uom) {
		if (this.lines[i]) this.lines[i].uom = uom;
		this.changed();
	}

	// Item (i = line index) or bill (i = null) discount. No approval: the cashier applies it within the profile's
	// limit. These figures are a preview; the server recalculates and checks every one of them.
	discount_dialog(i) {
		const S = this.S;
		const bill = i === null;
		const l = bill ? null : this.lines[i];
		if (!bill && !l) return;
		if (!this.profile.allow_discount) {
			frappe.show_alert({ message: __("Discounts are not allowed on this POS profile."), indicator: "orange" });
			return;
		}
		const sch = bill ? null : this.scheme_of(l);
		if (sch && sch.rules.length && !l.discount_type) {
			// The business's scheme applies to this line; ERPNext would replace a manual discount with it.
			frappe.msgprint({ title: __("Scheme applies"), indicator: "blue", message: __("{0} gets {1} from {2}. A manual discount cannot be added to this line: the business's pricing rule replaces it.",
				[`<b>${S.esc(l.item_name)}</b>`, sch.schemes.map((s) => `<b>${S.esc(s.title)}</b>`).join(", "), S.esc(l.site_name)]) });
			return;
		}
		const current = bill ? this.bill_discount || {} : { discount_type: l.discount_type, discount_value: l.discount_value, reason: l.discount_reason };
		const base = bill ? this.eligible_estimate() : this.line_rate(l) * flt(l.qty);
		const max = flt(this.profile.max_discount_percentage);
		let show = () => ({});
		const d = new frappe.ui.Dialog({
			title: bill ? __("Bill Discount") : __("Discount · {0}", [l.item_name]),
			fields: [
				{ fieldtype: "HTML", fieldname: "info" },
				{ fieldtype: "Select", fieldname: "discount_type", label: __("Discount type"), reqd: 1, default: current.discount_type || "Percentage",
					options: [{ value: "Percentage", label: __("Percentage (%)") }, { value: "Amount", label: bill ? __("Amount off the bill") : __("Amount off this line") }],
					onchange: () => show() },
				{ fieldtype: "Float", fieldname: "discount_value", label: __("Discount"), default: current.discount_value || null, onchange: () => show() },
				{ fieldtype: "Data", fieldname: "reason", label: __("Reason (optional)"), default: current.reason || "" },
				{ fieldtype: "HTML", fieldname: "result" },
			],
		});
		// Read what is in the boxes now. Not d.get_values(): in a dialog it calls refresh_input() on a required field whose
		// value is not committed yet, which rewrites the box and wipes what the cashier is typing.
		const read = () => ({
			discount_type: d.fields_dict.discount_type.$input.val() || "Percentage",
			discount_value: flt(d.fields_dict.discount_value.$input.val()),
			reason: (d.fields_dict.reason.$input.val() || "").trim(),
		});
		show = () => {
			const v = read();
			const r = this.discount_of(v.discount_type, v.discount_value, base, bill ? 1 : flt(l.qty));
			d.fields_dict.result.$wrapper.html(r.error
				? `<div class="spos-error-text">${S.esc(r.error)}</div>`
				: `<div class="spos-disc-preview"><span>${__("Before discount")}</span><b>${S.money(base)}</b><span>${__("Discount")}</span><b>− ${S.money(r.amount)}</b>
					<span>${__("After discount")}</span><b>${S.money(base - r.amount)}</b></div>`);
			return r;
		};
		d.fields_dict.info.$wrapper.html(`<div class="spos-muted">${bill
			? __("Applied after item discounts and before GST, and shared between the businesses in proportion to their bills.")
			: __("Original value {0}.", [S.money(base, l.currency)])} ${max < 100 ? __("At most {0}%.", [max]) : ""}</div>`);
		d.fields_dict.discount_value.$input.on("input", () => setTimeout(show, 0)); // while typing, before the field commits its value
		show();
		d.set_primary_action(__("Apply"), () => {
			const v = read();
			if (show().error) return;
			if (!v.discount_value) {
				frappe.show_alert({ message: __("Enter a discount, or use Remove discount."), indicator: "orange" });
				return;
			}
			this.set_discount(i, v);
			d.hide();
		});
		if (current.discount_type) {
			d.set_secondary_action_label(__("Remove discount"));
			d.set_secondary_action(() => {
				this.set_discount(i, null);
				d.hide();
			});
		}
		d.show();
	}

	discount_of(type, value, base, qty) {
		const max = flt(this.profile.max_discount_percentage);
		value = flt(value);
		if (!value) return { amount: 0 };
		if (value < 0) return { error: __("A discount cannot be negative.") };
		if (type === "Percentage") {
			if (value > max) return { error: __("Discount must be between 0 and {0}%.", [max]) };
			return { amount: flt(base * value / 100, 2) };
		}
		if (value > flt(base, 2)) return { error: __("The discount is more than the value {0}.", [this.S.money(base)]) };
		const per_unit = Math.floor(flt(value / (qty || 1), 6) * 100) / 100;
		const amount = flt(per_unit * (qty || 1), 2);
		if (base && amount * 100 > base * max + 0.0001) return { error: __("That is more than {0}% of the value.", [max]) };
		return { amount, per_unit };
	}

	set_discount(i, entry) {
		if (i === null) {
			this.bill_discount = entry;
		} else {
			const l = this.lines[i];
			if (!l) return;
			l.discount_type = entry ? entry.discount_type : null;
			l.discount_value = entry ? entry.discount_value : 0;
			l.discount_reason = entry ? entry.reason : "";
		}
		this.changed();
	}

	line_discount(l) {
		if (!l.discount_type) return 0;
		return flt(this.discount_of(l.discount_type, l.discount_value, this.line_rate(l) * flt(l.qty), flt(l.qty)).amount);
	}

	eligible_estimate() {
		return this.lines.reduce((s, l) => s + this.line_rate(l) * flt(l.qty) - this.line_discount(l) - this.scheme_estimate(l), 0);
	}

	// ------------------------------------------------------------------ promotional schemes
	// Each business's own pricing engine is asked about the saved cart (read-only). What it says is shown as an
	// estimate; the draft invoice at checkout is what counts.

	scheme_key() {
		return JSON.stringify([this.txn, this.customer ? this.customer.name : null,
			this.lines.map((l) => [l.site_connection, l.item_code, l.uom, flt(l.qty)]).sort()]);
	}

	schemes_current() {
		return this.schemes && this.schemes.key === this.scheme_key() ? this.schemes : null;
	}

	scheme_of(l) {
		const s = this.schemes_current();
		if (!s || !s.data) return null;
		return (s.data.lines || []).find((x) => x.site_connection === l.site_connection && x.item_code === l.item_code && x.uom === l.uom) || null;
	}

	// A price scheme's discount on a line, from the business's answer. Nil for free-item schemes and unknown lines.
	scheme_estimate(l) {
		const sch = this.scheme_of(l);
		if (!sch || !sch.rules.length || l.discount_type || sch.kind !== "Price") return 0;
		const value = this.line_rate(l) * flt(l.qty);
		if (flt(sch.discount_percentage)) return flt(value * flt(sch.discount_percentage) / 100, 2);
		if (flt(sch.discount_per_unit)) return Math.min(flt(sch.discount_per_unit * flt(l.qty), 2), value);
		if (sch.special_rate != null && flt(sch.special_rate) < this.line_rate(l)) return flt((this.line_rate(l) - flt(sch.special_rate)) * flt(l.qty), 2);
		return 0;
	}

	load_schemes(refresh) {
		clearTimeout(this.scheme_timer);
		if (!this.txn || !this.lines.length) {
			this.schemes = null;
			return Promise.resolve();
		}
		const key = this.scheme_key();
		const seq = (this.scheme_seq = (this.scheme_seq || 0) + 1);
		this.schemes = { key, loading: true, data: this.schemes && this.schemes.data && this.schemes.key === key ? this.schemes.data : null };
		this.render_cart();
		// Quiet: a failed check must not interrupt the cashier; the cart says offers could not be checked.
		return this.S.get("checkout.scheme_preview", { transaction: this.txn, refresh: refresh ? 1 : 0 }, { silent: true })
			.then((data) => {
				if (seq !== this.scheme_seq) return;
				this.schemes = { key, data };
			})
			.catch(() => {
				if (seq !== this.scheme_seq) return;
				this.schemes = { key, error: __("Offers could not be checked. The businesses still apply their schemes at checkout.") };
			})
			.finally(() => {
				if (seq === this.scheme_seq) this.render_cart();
			});
	}

	scheme_line_html(l) {
		const S = this.S;
		const sch = this.scheme_of(l);
		if (!sch) return "";
		const parts = [];
		if (sch.rules.length) {
			const names = sch.schemes.map((s) => `<b>${S.esc(s.title)}</b>${s.text ? " · " + S.esc(s.text) : ""}`).join("; ");
			const free = (sch.free || []).map((f) => `<span class="spos-free-chip">+ ${S.esc(flt(f.qty))} ${S.esc(f.uom || "")} ${S.esc(f.item_name)} ${__("free")}</span>`).join(" ");
			const est = this.scheme_estimate(l);
			parts.push(`<div class="spos-scheme"><span class="spos-offer-tag">${__("Scheme")}</span> ${names}
				${est ? `<span class="spos-scheme-amt">− ${S.money(est, l.currency)} ${__("(estimate)")}</span>` : ""} ${free}</div>`);
		}
		if (sch.conflict) parts.push(`<div class="spos-error-text spos-xs">${S.esc(sch.conflict)}</div>`);
		if (sch.hint) parts.push(`<div class="spos-scheme-hint">${S.esc(sch.hint.text)}</div>`);
		return parts.join("");
	}

	scheme_site_html(site) {
		const S = this.S;
		const s = this.schemes_current();
		if (!s || !s.data) return "";
		const info = (s.data.sites || []).find((x) => x.site_connection === site);
		if (!info) return "";
		const out = [];
		if (info.status !== "ok") out.push(`<div class="spos-scheme-off">${__("Offers unavailable")}: ${S.esc(info.message || "")}</div>`);
		else if (info.rules_status === "unavailable") out.push(`<div class="spos-scheme-off">${__("Offer list unavailable on {0}; its schemes still apply at checkout.", [S.esc(info.site_name)])}</div>`);
		(info.bill_offers || []).forEach((o) => out.push(`<div class="spos-scheme spos-xs"><span class="spos-offer-tag">${__("Bill offer")}</span>
			<b>${S.esc(o.title)}</b>${o.text ? " · " + S.esc(o.text) : ""}${o.restricted ? " · " + __("for some customers") : ""}</div>`));
		if (info.bill_discount_conflict) out.push(`<div class="spos-error-text spos-xs">${S.esc(info.bill_discount_conflict)}</div>`);
		return out.join("");
	}

	scheme_meta_html() {
		const S = this.S;
		const s = this.schemes;
		if (!this.txn || !this.lines.length || !s) return "";
		const current = this.schemes_current();
		const text = s.error && current ? S.esc(s.error)
			: !current || s.loading ? __("Checking offers with each business…")
			: __("Offers checked at {0}. Final amounts are set by each business at checkout.", [S.esc(frappe.datetime.str_to_user(s.data.refreshed_at).split(" ").pop())]);
		return `<div class="spos-scheme-meta spos-muted spos-xs">${text} <a href="#" class="spos-scheme-refresh" role="button">${__("Refresh offers")}</a></div>`;
	}

	bill_estimate() {
		if (!this.bill_discount) return 0;
		return flt(this.discount_of(this.bill_discount.discount_type, this.bill_discount.discount_value, this.eligible_estimate(), 1).amount);
	}

	remove_line(i) {
		this.lines.splice(i, 1);
		this.changed();
	}

	line_rate(l) {
		return flt(l.base_rate) * this.factor(l);
	}

	line_total(l) {
		return this.line_rate(l) * flt(l.qty) - this.line_discount(l) - this.scheme_estimate(l);
	}

	render_cart() {
		const S = this.S;
		if (!this.lines.length) {
			this.$lines.html(S.empty_state(__("Scan or tap items to start a sale."), "shopping-cart"));
		} else {
			const groups = {};
			this.lines.forEach((l, i) => (groups[l.site_connection] = groups[l.site_connection] || []).push([l, i]));
			this.$lines.html(
				Object.values(groups)
					.map((rows) => {
						const first = rows[0][0];
						const sub = rows.reduce((s, [l]) => s + this.line_total(l), 0);
						return `<div class="spos-site-group">
							<div class="spos-site-group-head">${S.site_badge(first.site_name, first.site_connection)}<span>${S.money(sub, first.currency)}</span></div>
							${this.scheme_site_html(first.site_connection)}
							${rows.map(([l, i]) => this.line_html(l, i)).join("")}
						</div>`;
					})
					.join("") + this.scheme_meta_html()
			);
		}
		const qty = this.lines.reduce((s, l) => s + flt(l.qty), 0);
		const by_currency = {};
		this.lines.forEach((l) => (by_currency[l.currency || ""] = (by_currency[l.currency || ""] || 0) + this.line_total(l)));
		const item_disc = this.lines.reduce((s, l) => s + this.line_discount(l), 0);
		const bill_disc = this.bill_estimate();
		const single = Object.keys(by_currency).length <= 1;
		if (single && bill_disc) Object.keys(by_currency).forEach((c) => (by_currency[c] -= bill_disc));
		const subtotal = this.lines.reduce((s, l) => s + this.line_rate(l) * flt(l.qty), 0);
		const scheme_disc = this.lines.reduce((s, l) => s + this.scheme_estimate(l), 0);
		this.$body.find(".spos-disc-row").toggleClass("spos-hide", !(item_disc || bill_disc || scheme_disc));
		this.$body.find(".spos-scheme-row").toggleClass("spos-hide", !scheme_disc);
		this.$body.find(".spos-scheme-disc").html(`− ${S.money(scheme_disc)}`);
		this.$body.find(".spos-subtotal").html(S.money(subtotal));
		this.$body.find(".spos-item-disc").html(item_disc ? `− ${S.money(item_disc)}` : S.money(0));
		const b = this.bill_discount;
		this.$body.find(".spos-bill-disc").html(b
			? `<span class="spos-disc-chip">${b.discount_type === "Percentage" ? S.esc(flt(b.discount_value)) + "%" : S.money(b.discount_value)}</span> − ${S.money(bill_disc)}`
			: "");
		this.$body.find(".spos-bill-disc-btn").text(b ? __("Edit Bill Discount") : __("Apply Bill Discount"))
			.prop("disabled", !this.lines.length).toggle(!!this.profile && !!this.profile.allow_discount);
		this.$body.find(".spos-total-qty").text(flt(qty));
		this.update_cart_jump(qty);
		this.$body.find(".spos-est-total").html(Object.entries(by_currency).map(([c, v]) => S.money(v, c)).join(" + ") || "—");
		this.$body.find(".spos-cart-ref").text(this.txn ? `· ${this.txn}` : "");
		this.$body.find(".spos-checkout-btn").prop("disabled", !this.lines.length);
		this.render_customer();
	}

	line_html(l, i) {
		const S = this.S;
		const uoms = l.uoms.length > 1
			? `<select class="form-control spos-uom">${l.uoms.map((u) => `<option ${u.uom === l.uom ? "selected" : ""} value="${S.esc(u.uom)}">${S.esc(u.uom)}</option>`).join("")}</select>`
			: `<span>${S.esc(l.uom)}</span>`;
		const sch = this.scheme_of(l);
		const locked = sch && sch.rules.length && !l.discount_type;
		const disc = this.profile.allow_discount
			? `<button class="btn btn-default btn-xs spos-disc-btn ${locked ? "spos-disc-locked" : ""}" ${locked ? `aria-disabled="true" title="${S.esc(__("A scheme applies to this line; a manual discount cannot be added."))}"` : ""}>${
				l.discount_type ? __("Edit discount") : locked ? __("Scheme applies") : __("Discount")}</button>`
			: "";
		const off = this.line_discount(l) + this.scheme_estimate(l);
		const chip = l.discount_type
			? `<span class="spos-disc-chip" title="${S.esc(l.discount_reason || "")}">${l.discount_type === "Percentage" ? "−" + S.esc(flt(l.discount_value)) + "%" : "− " + S.money(off, l.currency)}</span>`
			: "";
		const was = off ? `<div class="spos-was">${S.money(this.line_rate(l) * flt(l.qty), l.currency)}</div>` : "";
		const low = l.is_stock_item && this.stock_needed(l) > flt(l.stock_qty) ? `<span class="spos-stock-out">${__("Only {0} in stock", [flt(l.stock_qty)])}</span>` : "";
		return `<div class="spos-line" data-line="${i}">
			<div><div class="spos-lname" title="${S.esc(l.item_name)}">${S.esc(l.item_name)}</div>
				<div class="spos-muted spos-xs">${S.esc(l.item_code)} · ${S.money(this.line_rate(l), l.currency)}</div></div>
			<div class="spos-qty">
				<button class="btn btn-default spos-dec" aria-label="${__("Decrease")}">−</button>
				<input type="number" class="form-control spos-qty-input" min="0" step="any" value="${flt(l.qty)}" aria-label="${__("Quantity")}">
				<button class="btn btn-default spos-inc" aria-label="${__("Increase")}">+</button>
			</div>
			<div class="spos-line-total">${was}${S.money(this.line_total(l), l.currency)}</div>
			<div class="spos-line-tools">${uoms}${disc}${chip}${low}<a class="spos-remove text-danger" role="button" tabindex="0">${__("Remove")}</a></div>
			${this.scheme_line_html(l)}
		</div>`;
	}

	update_cart_jump(qty) {
		if (this.cart_jump_qty === qty) return;
		this.cart_jump_qty = qty;
		this.page.set_primary_action(qty ? __("Cart · {0}", [flt(qty)]) : __("Cart"), () => {
			const cart = this.$body.find(".spos-cart")[0];
			if (cart) cart.scrollIntoView({ block: "start" });
		}, "shopping-cart");
	}

	render_customer() {
		this.$body.find(".spos-cust-name").text(this.customer ? this.customer.customer_name : __("Walk-in customer"));
	}

	changed() {
		this.render_cart();
		clearTimeout(this.save_timer);
		this.save_timer = setTimeout(() => this.save().catch(() => {}), 600);
	}

	save() {
		clearTimeout(this.save_timer);
		const run = async () => {
			if (!this.lines.length && !this.txn) return;
			try {
				const r = await this.S.call("checkout.save_cart", {
					pos_profile: this.profile.name,
					items: JSON.stringify(this.lines.map((l) => ({
						site_connection: l.site_connection, item_code: l.item_code, qty: l.qty, uom: l.uom,
						discount_type: l.discount_type || null, discount_value: l.discount_type ? l.discount_value : 0, discount_reason: l.discount_reason || "",
					}))),
					bill_discount: JSON.stringify(this.bill_discount || {}),
					customer: this.customer ? this.customer.name : null,
					terminal: this.profile.terminal || null,
					transaction: this.txn,
				});
				this.txn = r.name;
				localStorage.setItem(this.storage_key(), r.name);
				this.render_cart();
				// Ask the businesses about their schemes for exactly what was saved (once the cashier pauses).
				clearTimeout(this.scheme_timer);
				if (!this.schemes_current() || this.schemes.error) this.scheme_timer = setTimeout(() => this.load_schemes(false), 400);
				if (this.customer_sites_key() !== this.customer_key) this.customer_preparing = this.prepare_customer();
			} catch (e) {
				// The server refused the cart (item gone, site disabled...): reload what the server holds.
				if (this.txn) await this.restore(this.txn, true);
				throw e;
			}
		};
		this.saving = this.saving.then(run, run);
		return this.saving;
	}

	async restore(name, quiet) {
		try {
			const cart = await this.S.get("checkout.get_cart", { transaction: name });
			if (cart.status !== "Draft") {
				localStorage.removeItem(this.storage_key());
				this.reset_cart();
				if (cart.status === "Pending" && !quiet) this.open_preview(name, false);
				return;
			}
			const products = {};
			for (const i of cart.items) {
				const r = await this.S.get("products.search_products", { pos_profile: this.profile.name, site: i.site_connection, query: i.item_code, page_length: 5 });
				r.items.forEach((p) => (products[`${p.site_connection}::${p.item_code}`] = p));
			}
			const sites = Object.fromEntries((this.profile.sites || []).map((s) => [s.name, s.site_name]));
			this.lines = cart.items.map((i) => {
				const p = products[`${i.site_connection}::${i.item_code}`] || {};
				const uoms = p.uoms && p.uoms.length ? p.uoms : [{ uom: i.uom, conversion_factor: 1 }];
				const f = flt((uoms.find((u) => u.uom === i.uom) || {}).conversion_factor) || 1;
				return {
					site_connection: i.site_connection,
					site_name: sites[i.site_connection] || i.site_connection,
					item_code: i.item_code,
					item_name: i.item_name,
					qty: i.qty,
					uom: i.uom,
					uoms,
					base_rate: flt(i.estimated_rate) / f,
					currency: p.currency,
					stock_qty: p.stock_qty != null ? p.stock_qty : i.stock_qty_at_add,
					is_stock_item: p.is_stock_item,
					discount_type: i.discount_type || (flt(i.discount_percentage) ? "Percentage" : null),
					discount_value: i.discount_type ? i.discount_value : flt(i.discount_percentage),
					discount_reason: i.discount_reason || "",
				};
			});
			this.bill_discount = cart.bill_discount || null;
			this.txn = cart.name;
			this.customer = cart.customer ? { name: cart.customer, customer_name: cart.customer_name } : null;
			localStorage.setItem(this.storage_key(), cart.name);
			this.render_cart();
			this.render_customer();
			this.customer_preparing = this.prepare_customer();
			this.load_schemes(false);
		} catch (e) {
			localStorage.removeItem(this.storage_key());
			this.reset_cart();
		}
	}

	reset_cart() {
		this.lines = [];
		this.bill_discount = null;
		this.txn = null;
		this.customer = null;
		this.schemes = null;
		clearTimeout(this.scheme_timer);
		this.$body.find(".spos-cust-sites").empty();
		if (this.profile) localStorage.removeItem(this.storage_key());
		this.render_cart();
	}

	clear_cart(confirm) {
		if (!this.lines.length && !this.txn) return;
		const go = async () => {
			clearTimeout(this.save_timer);
			await this.saving.catch(() => {});
			if (this.txn) {
				try {
					await this.S.call("checkout.discard_cart", { transaction: this.txn });
				} catch (e) {
					/* already checked out or cancelled: just start fresh */
				}
			}
			this.reset_cart();
			this.focus_search();
		};
		confirm ? frappe.confirm(__("Remove all items from this cart?"), go) : go();
	}

	async hold() {
		if (!this.lines.length) return;
		await this.save();
		frappe.show_alert({ message: __("Cart {0} held.", [this.txn]), indicator: "blue" });
		this.txn = null;
		this.lines = [];
		this.bill_discount = null;
		this.customer = null;
		localStorage.removeItem(this.storage_key());
		this.$body.find(".spos-cust-sites").empty();
		this.render_cart();
	}

	async show_held() {
		if (!this.profile) return;
		const S = this.S;
		const rows = await S.get("checkout.held_carts", { pos_profile: this.profile.name });
		const d = new frappe.ui.Dialog({ title: __("Held Carts"), size: "large", fields: [{ fieldtype: "HTML", fieldname: "list" }] });
		d.fields_dict.list.$wrapper.html(
			rows.length
				? `<table class="spos-table"><thead><tr><th>${__("Cart")}</th><th>${__("Customer")}</th><th>${__("Businesses")}</th><th class="text-right">${__("Items")}</th><th class="text-right">${__("Estimate")}</th><th></th></tr></thead><tbody>
				${rows.map((r) => `<tr><td>${S.esc(r.name)}<div class="spos-muted">${S.when(r.modified)}</div></td><td>${S.esc(r.customer_name || __("Walk-in"))}</td>
					<td>${S.esc(r.sites_involved)}</td><td class="text-right">${S.esc(r.total_qty)}</td><td class="text-right">${S.money(r.estimated_total)}</td>
					<td class="text-right"><button class="btn btn-xs btn-primary spos-resume" data-name="${S.esc(r.name)}">${__("Resume")}</button></td></tr>`).join("")}
				</tbody></table>`
				: S.empty_state(__("No held carts."))
		);
		d.fields_dict.list.$wrapper.on("click", ".spos-resume", async (e) => {
			const name = $(e.currentTarget).attr("data-name");
			if (this.lines.length && this.txn !== name) await this.hold();
			d.hide();
			await this.restore(name, false);
		});
		d.show();
	}

	async refresh_cart_prices() {
		if (!this.lines.length) return;
		const live = await this.S.call("products.refresh_items", {
			pos_profile: this.profile.name,
			lines: JSON.stringify(this.lines.map((l) => ({ site_connection: l.site_connection, item_code: l.item_code }))),
		}, { freeze: true, freeze_message: __("Reading current prices and stock from each business…") });
		let changed = 0;
		this.lines.forEach((l) => {
			const v = (live[l.site_connection] || {})[l.item_code];
			if (!v) return;
			if (flt(v.selling_rate) !== flt(l.base_rate)) changed++;
			l.base_rate = v.selling_rate;
			l.stock_qty = v.stock_qty;
		});
		this.render_cart();
		frappe.show_alert({ message: changed ? __("{0} price(s) changed.", [changed]) : __("Prices and stock are up to date."), indicator: changed ? "orange" : "green" });
	}

	// ------------------------------------------------------------------ customer

	choose_customer() {
		if (!this.profile) return;
		const S = this.S;
		const d = new frappe.ui.Dialog({
			title: __("Customer"),
			size: "large",
			fields: [
				{ fieldtype: "Data", fieldname: "q", label: __("Search by mobile number or name") },
				{ fieldtype: "HTML", fieldname: "results" },
				{ fieldtype: "Section Break", label: __("New customer"), collapsible: 1 },
				{ fieldtype: "Data", fieldname: "customer_name", label: __("Name") },
				{ fieldtype: "Data", fieldname: "mobile_no", label: __("Mobile number") },
				{ fieldtype: "Small Text", fieldname: "address", label: __("Address (optional)"), description: __("Kept on this POS only.") },
			],
			primary_action_label: __("Create and select"),
			primary_action: async () => {
				// Read the inputs, not get_values(): a value the cashier typed is what is sent.
				const name = (d.fields_dict.customer_name.$input.val() || "").trim();
				const mobile = (d.fields_dict.mobile_no.$input.val() || "").trim();
				const address = (d.fields_dict.address.$input.val() || "").trim();
				if (!name || !mobile) {
					const missing = !name ? d.fields_dict.customer_name : d.fields_dict.mobile_no;
					missing.$wrapper.find(".spos-hint").remove();
					missing.$wrapper.append(`<div class="spos-hint spos-error-text">${!name ? __("Enter the customer's name.") : __("Enter the customer's mobile number.")}</div>`);
					missing.$input.trigger("focus");
					return;
				}
				d.get_primary_btn().prop("disabled", true);
				try {
					const c = await S.call("customers.create_customer", { customer_name: name, mobile_no: mobile, address }, { freeze: true });
					if (c.existing) frappe.show_alert({ message: S.esc(c.message), indicator: "blue" }, 6);
					d.hide();
					this.set_customer(c);
				} catch (e) {
					/* shown by the server message */
				} finally {
					d.get_primary_btn().prop("disabled", false);
				}
			},
			secondary_action_label: __("Walk-in customer"),
			secondary_action: () => {
				d.hide();
				this.set_customer(null);
			},
		});
		d.$wrapper.addClass("spos-cust-dialog");
		d.fields_dict.customer_name.$input.on("input", () => d.fields_dict.customer_name.$wrapper.find(".spos-hint").remove());
		d.fields_dict.mobile_no.$input.attr({ inputmode: "tel", autocomplete: "off" }).on("input", () => d.fields_dict.mobile_no.$wrapper.find(".spos-hint").remove());
		const $res = d.fields_dict.results.$wrapper;
		let results = [];
		let seq = 0;
		const chip = (site) => {
			const [label, color] = {
				linked: [__("Available"), "green"], found: [__("Available"), "green"], missing: [__("Will be set up"), "gray"],
				unknown: [__("Pending"), "orange"], verify: [__("Confirm"), "orange"],
			}[site.state] || [site.state, "gray"];
			return `<span class="spos-cust-chip">${S.site_badge(site.site_name, site.site_connection)}<span class="indicator-pill ${color}">${S.esc(label)}</span></span>`;
		};
		const render = (r) => {
			results = r.results || [];
			const down = (r.sites || []).filter((s) => s.status !== "ok");
			const notes = down.map((s) => `<div class="spos-note spos-cust-down">${s.status === "off"
				? __("{0} cannot be searched from this POS.", [S.esc(s.site_name)])
				: __("{0} could not be reached. Its customers are not shown.", [S.esc(s.site_name)])}</div>`).join("");
			if (!results.length) {
				$res.html(notes + S.empty_state(r.query && r.query.length >= 2
					? __("No customer found. Create a new customer below.")
					: __("Type at least 2 letters or 4 digits.")));
				if (r.query && r.query.length >= 2) {
					d.fields_dict.customer_name.$wrapper.closest(".form-section").find(".section-head.collapsed").trigger("click");
					const digits = r.query.replace(/[^\d+]/g, "");
					if (digits.length >= 10 && !d.fields_dict.mobile_no.$input.val()) d.fields_dict.mobile_no.$input.val(r.query);
					else if (!digits && !d.fields_dict.customer_name.$input.val()) d.fields_dict.customer_name.$input.val(r.query);
				}
				return;
			}
			$res.html(notes + `<div class="spos-cust-results">${results.map((c, i) => `<div class="spos-cust-result spos-click" role="button" tabindex="0" data-i="${i}">
				<div class="spos-cust-main"><b>${S.esc(c.customer_name)}</b>
					<span class="spos-muted">${S.esc(c.mobile_no || __("No mobile number"))}</span>
					${c.address ? `<div class="spos-muted spos-cust-addr">${S.esc(c.address)}</div>` : ""}</div>
				<div class="spos-cust-chips">${(c.sites || []).map(chip).join("")}</div></div>`).join("")}</div>`);
		};
		const search = frappe.utils.debounce(async () => {
			const n = ++seq;
			const query = (d.fields_dict.q.$input.val() || "").trim();
			if (query.length < 2) return render({ query, results: [], sites: [] });
			$res.html(`<div class="spos-empty">${__("Searching…")}</div>`);
			try {
				const r = await S.get("customers.find_customers", { query, pos_profile: this.profile.name });
				if (n === seq) render(r); // a slower, older answer never replaces a newer one
			} catch (e) {
				if (n === seq) $res.html(S.empty_state(__("Customers could not be searched. Try again."), "triangle-alert"));
			}
		}, 300);
		const pick = async (c) => {
			if (!c) return;
			if (c.customer) {
				d.hide();
				return this.set_customer({ name: c.customer, customer_name: c.customer_name });
			}
			try {
				const local = await S.call("customers.select_customer", { sources: JSON.stringify(c.sources || []), pos_profile: this.profile.name }, { freeze: true });
				d.hide();
				this.set_customer(local);
			} catch (e) {
				/* shown */
			}
		};
		$res.on("click", ".spos-cust-result", (e) => pick(results[Number($(e.currentTarget).attr("data-i"))]));
		$res.on("keydown", ".spos-cust-result", (e) => {
			if (e.key === "Enter") pick(results[Number($(e.currentTarget).attr("data-i"))]);
		});
		d.fields_dict.q.$input.attr({ autocomplete: "off" }).on("input", search);
		render({ query: "", results: [], sites: [] });
		d.show();
		setTimeout(() => d.fields_dict.q.$input.trigger("focus"), 200);
	}

	async set_customer(c) {
		this.customer = c ? { name: c.name, customer_name: c.customer_name } : null;
		this.customer_key = null;
		this.render_customer();
		this.$body.find(".spos-cust-sites").empty();
		if (!this.lines.length && !this.txn) return;
		try {
			await this.save(); // prepares the customer on the cart's businesses (the key changed)
		} catch (e) {
			/* the cart is reloaded from the server */
		}
	}

	// The customer is set up on the businesses in the cart, and only those: when the cart's businesses change,
	// it is done again for the new ones. Without a customer, each business must have a walk-in customer.
	customer_sites_key() {
		const sites = [...new Set(this.lines.map((l) => l.site_connection))].sort();
		return `${this.txn || ""}|${this.customer ? this.customer.name : ""}|${sites.join(",")}`;
	}

	async prepare_customer() {
		const $el = this.$body.find(".spos-cust-sites");
		if (!this.txn || !this.lines.length) {
			$el.empty();
			this.customer_key = null;
			return null;
		}
		const S = this.S;
		const key = this.customer_sites_key();
		this.customer_key = key;
		const n = (this.customer_seq = (this.customer_seq || 0) + 1);
		if (this.customer) $el.html(`<div class="spos-cust-status">${__("Preparing customer records for the businesses in this cart…")}</div>`);
		let r;
		try {
			r = await S.call("customers.prepare_customer", { transaction: this.txn }, { silent: true });
		} catch (e) {
			if (n !== this.customer_seq) return null;
			this.customer_key = null;
			$el.html(`<div class="spos-cust-status is-warn">${__("The customer could not be prepared.")} <a class="spos-cust-retry" role="button">${__("Retry")}</a></div>`);
			$el.off("click").on("click", ".spos-cust-retry", () => this.prepare_customer());
			return null;
		}
		if (n !== this.customer_seq) return null; // the customer or the cart changed meanwhile
		this.customer_rows = r.rows || [];
		this.render_customer_status(r);
		return r;
	}

	render_customer_status(r) {
		const S = this.S;
		const $el = this.$body.find(".spos-cust-sites");
		const rows = r.rows || [];
		if (r.ready) {
			$el.html(r.customer && rows.length ? `<div class="spos-cust-status is-ok">${frappe.utils.icon("check", "xs")} ${__("Customer is ready for checkout.")}</div>` : "");
			return;
		}
		const ok = (s) => ["linked", "created", "walk_in"].includes(s);
		const lines = rows.map((row) => {
			const [label, color] = S.customer_state(row.state);
			return `<div class="spos-cust-site">${S.site_badge(row.site_name, row.site_connection)}<span class="indicator-pill ${color}">${S.esc(label)}</span>
				${ok(row.state) ? "" : `<span class="spos-cust-msg">${S.esc(row.message || "")}</span>`}
				${row.state === "choose" ? `<a class="spos-cust-confirm" role="button" data-site="${S.esc(row.site_connection)}">${__("Confirm customer")}</a>` : ""}</div>`;
		}).join("");
		const retry = r.customer && rows.some((row) => ["unknown", "failed", "unavailable", "creating", "missing"].includes(row.state));
		const partial = r.customer && rows.some((row) => ok(row.state));
		$el.html(`<div class="spos-cust-status is-warn">${partial ? __("Customer found. Some businesses still need attention before checkout.") : r.customer ? __("Customer is not ready for checkout yet.") : __("Walk-in sale is not possible for every business in this cart.")}
			${retry ? `<a class="spos-cust-retry" role="button">${__("Retry")}</a>` : ""}</div>${lines}`);
		$el.off("click")
			.on("click", ".spos-cust-retry", () => this.prepare_customer())
			.on("click", ".spos-cust-confirm", (e) => this.confirm_customer($(e.currentTarget).attr("data-site")));
	}

	// A business has a customer who may be the same person: the cashier confirms who it is. Nothing is merged
	// automatically, and the business's own references are never shown.
	confirm_customer(site, on_done) {
		const S = this.S;
		const row = (this.customer_rows || []).find((r) => r.site_connection === site);
		if (!row || !this.customer) return;
		const d = new frappe.ui.Dialog({ title: __("Confirm customer on {0}", [S.esc(row.site_name)]), fields: [{ fieldtype: "HTML", fieldname: "body" }] });
		d.$wrapper.addClass("spos-cust-dialog");
		const cands = row.candidates || [];
		d.fields_dict.body.$wrapper.html(`<div class="spos-note">${__("{0} already has a customer who may be {1}. Choose the same person, or create a new customer there.", [S.esc(row.site_name), `<b>${S.esc(this.customer.customer_name)}</b>`])}</div>
			<div class="spos-cust-results">${cands.map((c, i) => `<div class="spos-cust-result">
				<div class="spos-cust-main"><b>${S.esc(c.customer_name)}</b> <span class="spos-muted">${S.esc(c.mobile_no || __("No mobile number"))}</span></div>
				<button class="btn btn-xs btn-default spos-cust-same" data-i="${i}">${__("This is the customer")}</button></div>`).join("")}</div>
			<button class="btn btn-sm btn-default spos-cust-new" style="margin-top:10px">${__("None of these — create new")}</button>`);
		const choose = async (choice) => {
			try {
				const r = await S.call("customers.resolve_customer_match", { transaction: this.txn, site_connection: site, choice }, { freeze: true });
				d.hide();
				// Success shows in the customer status line; only something left to do is announced.
				if (!["linked", "created"].includes(r.state)) frappe.show_alert({ message: S.esc(r.message || __("The customer is not ready on this business yet.")), indicator: "orange" }, 8);
			} catch (e) {
				return;
			}
			await this.prepare_customer();
			on_done && on_done();
		};
		d.fields_dict.body.$wrapper.on("click", ".spos-cust-same", (e) => choose(cands[Number($(e.currentTarget).attr("data-i"))].token));
		d.fields_dict.body.$wrapper.on("click", ".spos-cust-new", () => choose("__new__"));
		d.show();
	}

	// ------------------------------------------------------------------ checkout

	async checkout() {
		if (!this.lines.length || this.busy) return;
		if (!(await this.ensure_counter())) return;
		this.busy = true;
		try {
			await this.save();
			await (this.customer_preparing || Promise.resolve()).catch(() => {}); // never two customer set-ups at once
			await this.open_preview(this.txn, true);
		} catch (e) {
			/* error already shown */
		} finally {
			this.busy = false;
		}
	}

	async open_preview(txn, prepare) {
		const S = this.S;
		let preview;
		try {
			preview = prepare
				? await S.call("checkout.prepare_checkout", { transaction: txn }, { freeze: true, freeze_message: __("Each business is pricing its invoice…") })
				: await S.get("checkout.get_preview", { transaction: txn });
		} catch (e) {
			return;
		}
		const d = new frappe.ui.Dialog({ title: __("Review checkout · {0}", [txn]), size: "extra-large", fields: [{ fieldtype: "HTML", fieldname: "body" }] });
		// A review must end in a decision: closing the dialog any other way returns to the cart. A checkout left
		// under review cannot be edited and keeps the counter from being closed.
		let left = false;
		let confirming = false;
		const to_cart = async () => {
			left = true;
			try {
				await S.call("checkout.back_to_cart", { transaction: txn }, { freeze: true });
			} catch (e) {
				/* shown */
			}
			await this.restore(txn, true);
		};
		d.onhide = () => {
			if (!left && !confirming) to_cart();
		};
		const body = preview.sites
			.map((s) => {
				const disc_label = (i) => (i.discount_type === "Amount" ? S.money(i.discount_value, s.currency) : flt(i.discount_percentage) ? S.esc(flt(i.discount_percentage)) + "%" : "");
				// The shared table: on a narrow screen each line becomes a block of "label  value" rows instead of scrolling.
				const items = S.table({
					cols: [{ label: __("Item") }, { label: __("Qty"), cls: "text-right" }, { label: __("Price"), cls: "text-right" }, { label: __("Disc"), cls: "text-right" },
						{ label: __("Rate"), cls: "text-right" }, { label: __("Amount"), cls: "text-right" }],
					rows: s.items.map((i) => [
						`${S.esc(i.item_name)}<div class="spos-muted">${S.esc(i.item_code)}</div>${(i.schemes || []).length
							? `<div class="spos-scheme spos-xs"><span class="spos-offer-tag">${__("Scheme")}</span> ${i.schemes.map((x) => S.esc(x.title)).join(", ")}</div>` : ""}`,
						`${S.esc(i.qty)} ${S.esc(i.uom)}`,
						i.price_list_rate != null && flt(i.price_list_rate) !== flt(i.rate) ? `<span class="spos-was">${S.money(i.price_list_rate, s.currency)}</span>` : S.money(i.price_list_rate != null ? i.price_list_rate : i.rate, s.currency),
						flt(i.scheme_discount) ? `${__("Scheme")} ${S.money(flt(i.price_list_rate) - flt(i.rate), s.currency)}` : disc_label(i),
						S.money(i.rate, s.currency),
						S.money(i.amount, s.currency),
					]).concat((s.free_items || []).map((f) => [
						`${S.esc(f.item_name)} <span class="spos-free-chip">${__("Free")}</span><div class="spos-muted">${S.esc(f.item_code)}${(f.schemes || []).length
							? " · " + f.schemes.map((x) => S.esc(x.title)).join(", ") : ""}</div>`,
						`${S.esc(flt(f.qty))} ${S.esc(f.uom || "")}`,
						"",
						"",
						S.money(f.rate, s.currency),
						S.money(f.amount, s.currency),
					])),
				});
				const row = (label, value, cls = "") => `<div class="${cls}"><span>${label}</span><span>${value}</span></div>`;
				const gst = [["CGST", s.cgst], ["SGST", s.sgst], ["IGST", s.igst], [__("Other taxes"), s.other_tax]]
					.filter(([, v]) => flt(v)).map(([k, v]) => row(k, S.money(v, s.currency))).join("");
				const summary = `<div class="spos-preview-sum">
					${row(__("Original subtotal"), S.money(s.gross_total, s.currency))}
					${flt(s.scheme_item_discount_total) ? row(__("Item scheme discounts"), "− " + S.money(s.scheme_item_discount_total, s.currency)) : ""}
					${flt(s.item_discount_total) ? row(__("Manual item discounts"), "− " + S.money(s.item_discount_total, s.currency)) : ""}
					${flt(s.scheme_discount_amount) ? row(__("Bill scheme discount") + ((s.bill_schemes || []).length ? ` <span class="spos-muted">(${s.bill_schemes.map((x) => S.esc(x.title)).join(", ")})</span>` : ""),
						"− " + S.money(s.scheme_discount_amount, s.currency)) : ""}
					${flt(s.bill_discount_amount) ? row(__("Manual bill discount share"), "− " + S.money(s.bill_discount_amount, s.currency)) : ""}
					${(s.free_items || []).length ? row(__("Free items"), S.esc(s.free_items.map((f) => `${flt(f.qty)} ${f.uom || ""} ${f.item_name}`.replace(/\s+/g, " ")).join(", "))) : ""}
					${row(__("Taxable amount"), S.money(s.net_total, s.currency))}
					${gst}
					${row(__("Total tax"), S.money(s.total_taxes, s.currency))}
					${row(__("Invoice total"), S.money(s.rounded_total || s.grand_total, s.currency), "spos-strong")}
				</div>`;
				const needs_customer = s.error && s.error_type === "Customer" && this.customer;
				return `<div class="spos-preview-site ${s.error ? "has-error" : ""}">
					<div class="spos-preview-head"><div>${S.site_badge(s.site_name, s.site_connection)} <b>${S.esc(s.company)}</b>
						<span class="spos-muted">${s.remote_invoice && !s.error ? __("Draft {0}", [S.esc(s.remote_invoice)]) : ""}</span></div>${S.indicator(s.error ? "Failed" : s.status)}</div>
					${s.error ? `<div class="spos-error-text">${S.esc(s.error)}</div>` : ""}
					${needs_customer ? `<button class="btn btn-xs btn-default spos-fix-customer" data-site="${S.esc(s.site_connection)}" style="margin:6px 0">${__("Fix customer on {0}", [S.esc(s.site_name)])}</button>` : ""}
					${items}
					${s.error ? "" : summary}
				</div>`;
			})
			.join("");
		const totals = Object.entries(preview.totals_by_currency || {}).map(([c, v]) => S.money(v, c)).join(" + ");
		const disc = preview.discounts || {};
		const scheme_total = flt(disc.scheme_item_discount_total) + flt(disc.scheme_discount_amount);
		const disc_html = flt(disc.discount_total) || scheme_total || flt(disc.free_item_count) ? `<div class="spos-preview-disc">
			<span>${__("Original subtotal")}: ${S.money(disc.gross_total)}</span>
			${scheme_total ? `<span>${__("Scheme discounts")}: − ${S.money(scheme_total)}</span>` : ""}
			${flt(disc.free_item_count) ? `<span>${__("Free items")}: ${S.esc(disc.free_item_count)}</span>` : ""}
			${flt(disc.item_discount_total) ? `<span>${__("Manual item discounts")}: − ${S.money(disc.item_discount_total)}</span>` : ""}
			${flt(disc.bill_discount_amount) ? `<span>${__("Manual bill discount")}${disc.bill_discount && disc.bill_discount.discount_type === "Percentage" ? ` (${S.esc(flt(disc.bill_discount.discount_value))}%)` : ""}: − ${S.money(disc.bill_discount_amount)}</span>` : ""}
			${flt(disc.discount_total) ? `<b>${__("Total manual discount")}: − ${S.money(disc.discount_total)}</b>` : ""}</div>` : "";
		d.fields_dict.body.$wrapper.html(`
			${body}
			${disc_html}
			<div class="spos-preview-grand">${preview.ready ? __("Amount payable (sum of the invoices)") + ": " + totals : ""}</div>
			<div class="spos-note">${preview.ready
				? __("These figures were calculated by each business. Take the payment next: you see how it is shared before anything is submitted.")
				: __("Some businesses could not prepare an invoice. Fix the problem shown and review again, or go back to the cart.")}</div>
			${preview.expires_at ? `<div class="spos-muted">${__("This review expires at {0}.", [S.datetime(preview.expires_at)])}</div>` : ""}`);
		// The customer was not ready on a business: set it up again (or let the cashier confirm who it is) and review again.
		d.fields_dict.body.$wrapper.on("click", ".spos-fix-customer", async (e) => {
			const site = $(e.currentTarget).attr("data-site");
			const again = () => {
				left = true;
				d.hide();
				this.open_preview(txn, true);
			};
			const r = await this.prepare_customer();
			const row = r && (r.rows || []).find((x) => x.site_connection === site);
			if (!row) return;
			if (row.state === "choose") return this.confirm_customer(site, again);
			if (["linked", "created"].includes(row.state)) return again();
			frappe.show_alert({ message: S.esc(row.message || __("The customer is not ready on this business yet.")), indicator: "orange" }, 8);
		});

		const request_id = frappe.utils.get_random(16);
		if (preview.ready) {
			const currencies = Object.keys(preview.totals_by_currency || {});
			const refs = preview.sites.map((s) => `${S.site_badge(s.site_name, s.site_connection)} <span class="spos-muted">${S.esc(s.remote_invoice || "")}</span>`).join(" ");
			let payments = preview.payments;
			d.set_primary_action(__("Take payment"), async () => {
				const status = await S.counter.tender_dialog({
					title: __("Payment · {0}", [txn]), existing: payments, submit_label: __("Confirm and create invoices"),
					total: preview.totals_by_currency[currencies[0]], currency: currencies[0],
					intro: `<div class="spos-pay-tools">${refs}</div>`,
					due_text: (due) => __("{0} stays due. {1} owes it to the businesses shown above.", [due, `<b>${S.esc(preview.customer_name || preview.customer || "")}</b>`]),
					check_references: { method: "checkout.duplicate_references", args: { transaction: txn } },
					quote: (rows) => S.call("checkout.preview_payment", { transaction: txn, payments: rows }),
					save: async (rows) => {
						payments = (await S.call("checkout.record_payments", { transaction: txn, payments: rows }, { freeze: true })).tenders;
					},
					submit: async (rows, due_amount) => {
						confirming = true;
						payments = JSON.parse(rows);
						try {
							return await S.call("checkout.confirm_checkout", { transaction: txn, preview_hash: preview.preview_hash, request_id, payments: rows, due_amount }, { freeze: true });
						} catch (e) {
							confirming = false;
							if (!d.display) to_cart(); // closed while confirming, and the confirmation was refused
							throw e;
						}
					},
				});
				if (!status) return;
				left = true;
				d.hide();
				this.after_confirm(txn, status);
			});
		} else {
			d.set_primary_action(__("Review again"), () => {
				left = true;
				d.hide();
				this.open_preview(txn, true);
			});
		}
		d.set_secondary_action_label(__("Back to cart"));
		d.set_secondary_action(() => d.hide()); // onhide returns to the cart
		d.show();
	}

	after_confirm(txn, status) {
		localStorage.removeItem(this.storage_key());
		this.lines = [];
		this.txn = null;
		this.bill_discount = null;
		this.customer = null;
		this.$body.find(".spos-cust-sites").empty();
		this.render_cart();
		this.show_status(txn, status);
		this.load_counter(false); // the drawer figures include the new cash
	}

	show_status(txn, status) {
		const S = this.S;
		const d = new frappe.ui.Dialog({ title: __("Checkout {0}", [txn]), size: "large", fields: [{ fieldtype: "HTML", fieldname: "body" }] });
		const final = ["Completed", "Partially Completed", "Failed", "Cancelled"];
		let timer = null;
		const opened = Date.now();
		const on_rt = (data) => data && data.name === txn && poll();
		const stop = () => {
			clearInterval(timer);
			frappe.realtime.off("sanvidhi_pos_transaction", on_rt);
		};
		// What the cashier may see about a Payment Entry: no errors and no retries (those are for managers).
		const POSTING = {
			Posted: [__("Posted"), "green"], Posting: [__("Posting…"), "blue"], "Not Posted": [__("Posting…"), "blue"],
			"Outcome Unknown": [__("Will be checked again"), "orange"], Failed: [__("Needs a manager"), "red"],
			"Verification Failed": [__("Needs a manager"), "red"], Off: [__("Not sent to ERPNext"), "gray"],
		};
		const posting_pill = (p, pending) => {
			const [label, color] = p.posting === "Not Posted" && !pending ? [__("Will be retried"), "orange"] : POSTING[p.posting] || [S.esc(p.posting), "gray"];
			return `<span class="indicator-pill ${color}">${label}</span>`;
		};
		const pay_rows = (b, pending) => (b.payments || []).length ? `<table class="spos-table spos-status-pay"><tbody>${b.payments.map((p) => `<tr>
				<td>${S.esc(p.mode_of_payment)}</td><td class="text-right">${S.money(p.amount, b.currency)}</td>
				<td>${posting_pill(p, pending)}${p.payment_entry ? ` <span class="spos-refs">${S.esc(p.payment_entry)}</span>` : ""}</td></tr>`).join("")}</tbody></table>` : "";
		const render = (st) => {
			const sites = (st.batches || []).map((b) => `<div class="spos-status-site">
				<div>${S.site_badge(b.site_name, b.site_connection)} <b>${S.esc(b.remote_invoice || "")}</b>
					${b.last_error ? `<div class="spos-error-text">${S.esc(b.last_error)}</div>` : ""}
					${b.status === "Submitted" && b.collected != null ? `<div class="spos-muted">${__("Paid {0} · still due {1}", [S.money(b.collected, b.currency), S.money(b.remaining_due, b.currency)])}</div>` : ""}
					${b.status === "Submitted" ? pay_rows(b, st.posting_pending) : ""}</div>
				<div class="text-right">${S.indicator(b.status)}<div>${S.money(b.rounded_total || b.grand_total, b.currency)}</div></div></div>`).join("");
			const msg = {
				Processing: __("Submitting invoices on each business…"),
				Completed: __("All invoices were created."),
				"Partially Completed": __("Some invoices were created and some failed. A manager can retry the failed part from Invoice Recovery without duplicating the successful invoices."),
				Failed: __("No invoice could be submitted on any business."),
			}[st.status] || "";
			const balances = st.balances || [];
			const pay = balances.length && balances.every((b) => b.currency === balances[0].currency) ? `<h6>${__("Payment")}</h6>${S.counter.allocation_html({
				currency: balances[0].currency, total: balances.reduce((a, b) => a + flt(b.total), 0), collected: balances.reduce((a, b) => a + flt(b.collected), 0),
				remaining_due: balances.reduce((a, b) => a + flt(b.remaining), 0),
				businesses: balances.map((b) => ({ ...b, amount: b.total, allocated: b.collected })),
			})}` : "";
			const posting_note = st.posting_pending && final.includes(st.status)
				? `<div class="spos-muted" style="margin-bottom:10px">${__("Recording the payments on each business…")}</div>` : "";
			d.fields_dict.body.$wrapper.html(`<div style="margin-bottom:10px">${S.indicator(st.status)} <span class="spos-muted">${S.esc(msg)}</span></div>${posting_note}${sites}${pay}`);
			// keep watching while the payments are being posted, for at most two minutes (the rest runs in the background)
			if (final.includes(st.status) && (!st.posting_pending || Date.now() - opened > 120000)) {
				stop();
				if (st.status !== "Failed" && st.status !== "Cancelled") {
					d.set_primary_action(__("Receipt"), () => S.show_receipt(txn));
				} else {
					d.set_primary_action(__("Open transaction"), () => {
						d.hide();
						frappe.set_route("spos-transactions", txn);
					});
				}
			}
		};
		const poll = async () => {
			try {
				render(await S.get("checkout.get_status", { transaction: txn }));
			} catch (e) {
				stop();
			}
		};
		frappe.realtime.on("sanvidhi_pos_transaction", on_rt);
		timer = setInterval(poll, 2500);
		d.onhide = () => {
			stop();
			this.focus_search();
		};
		render(status);
		d.show();
	}

	// ------------------------------------------------------------------ cash counter

	terminal_key() {
		return `sanvidhi_pos:terminal:${frappe.session.user}:${this.profile ? this.profile.name : ""}`;
	}

	async pick_terminal() {
		const terminals = this.profile.terminals || [];
		const saved = localStorage.getItem(this.terminal_key());
		this.terminal = terminals.find((t) => t.name === (this.terminal && this.terminal.name)) || terminals.find((t) => t.name === saved) || null;
		if (!this.terminal && terminals.length === 1) this.terminal = terminals[0];
		if (!this.terminal && terminals.length > 1) this.terminal = await this.choose_terminal(false);
		this.profile.terminal = this.terminal ? this.terminal.name : null;
		if (this.terminal) localStorage.setItem(this.terminal_key(), this.terminal.name);
		await this.load_counter(true);
	}

	choose_terminal(allow_cancel) {
		const terminals = this.profile.terminals || [];
		if (!terminals.length) {
			frappe.msgprint(__("POS Profile {0} has no POS counter. A manager can add one under POS Counters.", [this.profile.name]));
			return Promise.resolve(null);
		}
		return new Promise((resolve) => {
			const d = new frappe.ui.Dialog({
				title: __("Select POS Counter"),
				fields: [{ fieldtype: "Select", fieldname: "terminal", label: __("POS Counter"), reqd: 1,
					options: terminals.map((t) => ({ value: t.name, label: t.terminal_name + (t.location ? ` · ${t.location}` : "") })) }],
				primary_action_label: __("Use POS Counter"),
				primary_action: async ({ terminal }) => {
					const chosen = terminals.find((t) => t.name === terminal);
					resolve(chosen); // before hide(): onhide resolves with null
					d.hide();
					if (allow_cancel) {
						this.terminal = chosen;
						this.profile.terminal = chosen.name;
						localStorage.setItem(this.terminal_key(), chosen.name);
						await this.load_counter(true);
					}
				},
			});
			if (!allow_cancel) d.$wrapper.find(".modal-header .btn-modal-close").hide();
			d.onhide = () => resolve(null);
			d.show();
		});
	}

	async load_counter(prompt) {
		const S = this.S;
		const $bar = this.$body.find(".spos-counter-bar");
		this.counter = null;
		if (!this.terminal) {
			$bar.html(this.profile.require_counter_session
				? `<span class="spos-error-text">${__("This profile needs a POS counter with an open counter session. No POS counter is set up.")}</span>`
				: `<span class="spos-muted">${__("No POS counter selected · cash is not tracked in a drawer")}</span>`);
			return;
		}
		try {
			this.counter = await S.get("counters.get_terminal_session", { terminal: this.terminal.name });
		} catch (e) {
			$bar.html(`<span class="spos-error-text">${__("Counter status unavailable.")}</span>`);
			return;
		}
		this.render_counter();
		if (prompt && this.counter.requires_session && !this.counter.session) this.open_counter();
	}

	render_counter() {
		const S = this.S;
		const c = this.counter;
		const name = S.esc(this.terminal.terminal_name);
		const $bar = this.$body.find(".spos-counter-bar");
		if (!c.session) {
			$bar.html(`<div class="spos-counter-info">${frappe.utils.icon("lock", "sm")} <span class="spos-counter-label"><a data-counter="terminal" title="${name}">${name}</a></span>
					${c.requires_session ? S.indicator("Closed") : `<span class="spos-muted">${__("No session (optional)")}</span>`}</div>
				<div class="spos-counter-actions"><button class="btn btn-primary" data-counter="open">${__("Open Counter")}</button></div>`);
			return;
		}
		const sum = c.session.summary;
		$bar.html(`<div class="spos-counter-info">${frappe.utils.icon("wallet", "sm")} <span class="spos-counter-label"><a data-counter="terminal" title="${name}">${name}</a></span> ${S.indicator("Open")}</div>
			<div class="spos-counter-cash spos-muted">${__("Expected cash")}: <b>${S.money(sum.expected_cash, sum.currency)}</b></div>
			<div class="spos-counter-actions">
				<button class="btn btn-default" data-counter="in">${__("Cash In")}</button>
				<button class="btn btn-default" data-counter="out">${__("Cash Out")}</button>
				<button class="btn btn-default" data-counter="details">${__("Details")}</button>
				<button class="btn btn-default" data-counter="close">${__("Close")}</button>
			</div>`);
	}

	async ensure_counter() {
		if (!this.terminal) {
			if (this.profile && this.profile.require_counter_session) {
				frappe.msgprint(__("Select a POS counter and open it before checking out."));
				return false;
			}
			return true;
		}
		if (!this.counter) await this.load_counter(false);
		if (this.counter && this.counter.requires_session && !this.counter.session) {
			await this.open_counter();
			return !!(this.counter && this.counter.session);
		}
		return true;
	}

	async open_counter() {
		if (!this.terminal) return this.choose_terminal(true);
		if (this.counter && this.counter.session) return frappe.show_alert({ message: __("The counter is already open."), indicator: "blue" });
		if (this.counter && (this.counter.other_open_sessions || []).length && !this.counter.terminal.allow_multiple_sessions) {
			return frappe.msgprint(__("{0} already has an open counter session ({1}). It must be closed first.", [this.S.esc(this.terminal.terminal_name),
				this.counter.other_open_sessions.map((s) => `${this.S.esc(s.name)} · ${this.S.esc(s.cashier)}`).join(", ")]));
		}
		const r = await this.S.counter.open_dialog(this.terminal.name, this.terminal.terminal_name, (this.counter && this.counter.currency) || frappe.boot.sysdefaults.currency);
		if (r) await this.load_counter(false);
	}

	async cash_movement(type) {
		if (!this.counter || !this.counter.session) return frappe.msgprint(__("Open the counter first."));
		const r = await this.S.counter.movement_dialog(this.counter.session, type);
		if (r) await this.load_counter(false);
	}

	async close_counter() {
		if (!this.counter || !this.counter.session) return frappe.msgprint(__("The counter is not open."));
		await this.load_counter(false);
		const name = this.counter.session && this.counter.session.session.name;
		const r = name ? await this.S.counter.close_dialog(this.counter.session) : null;
		if (r) {
			await this.load_counter(false);
			this.S.counter.show_session(name);
		}
	}

	async counter_details() {
		if (!this.counter || !this.counter.session) return frappe.msgprint(__("The counter is not open."));
		this.S.counter.show_session(this.counter.session.session.name, () => this.load_counter(false));
	}
}
