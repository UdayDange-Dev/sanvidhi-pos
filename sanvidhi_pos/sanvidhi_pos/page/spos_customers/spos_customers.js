// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Customer Management: a local customer and how it is identified on each business site.
// Mappings are made only by explicit action (link an existing remote customer, or create one when
// the business allows it and no likely duplicate exists). Nothing is merged automatically.
// Managers also get the Synchronization view: counts, each business's automatic sync, what needs a decision
// (with the last synchronized, POS and business values of a conflict), and every customer's state per business.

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
		if (this.S.can("manage")) {
			this.sync_btn = page.set_secondary_action(__("Synchronization"), () => this.toggle_sync());
		}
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

	// ------------------------------------------------------------------ synchronization (managers)

	toggle_sync(show = !this.sync_open) {
		this.sync_open = show;
		this.$body.toggle(!show);
		if (!this.$sync) {
			this.$sync = $(`<div class="spos-stack spos-sync">
				<div class="spos-kpi-grid spos-sync-kpis"></div>
				<div class="spos-sync-sites"></div>
				<div class="spos-sync-reviews"></div>
				<section class="spos-card spos-panel"><header><h5>${__("Customers on each business")}</h5>
					<div class="spos-panel-tools"><button type="button" class="btn btn-default btn-sm spos-sync-selected" disabled>${__("Sync Selected")}</button></div></header>
					<div class="spos-toolbar"><input type="search" class="form-control spos-q spos-sync-q" placeholder="${__("Name or mobile")}" aria-label="${__("Search customers")}">
						<select class="form-control spos-field spos-sync-filter" aria-label="${__("Show")}">
							<option value="all">${__("All customers")}</option><option value="attention">${__("Needs attention")}</option><option value="conflict">${__("Conflicts")}</option>
						</select></div>
					<div class="spos-sync-list"></div><div class="spos-sync-more"></div></section>
			</div>`).appendTo(this.page.main);
			const $s = this.$sync;
			$s.find(".spos-sync-q").on("input", frappe.utils.debounce(() => this.load_sync_customers(), 300));
			$s.find(".spos-sync-filter").on("change", () => this.load_sync_customers());
			$s.on("change", ".spos-sync-pick", () => $s.find(".spos-sync-selected").prop("disabled", !$s.find(".spos-sync-pick:checked").length));
			$s.find(".spos-sync-selected").on("click", () => this.sync_selected());
			$s.on("click", ".spos-sync-history", (e) => this.history($(e.currentTarget).attr("data-customer")));
			$s.on("click", ".spos-sync-import", (e) => this.run_import($(e.currentTarget).attr("data-site") || null));
			$s.on("click", ".spos-sync-retry", (e) => this.retry_failed($(e.currentTarget).attr("data-site") || null));
			$s.on("click", ".spos-sync-bulk", (e) => this.bulk_push($(e.currentTarget).attr("data-site"), $(e.currentTarget).attr("data-name")));
			$s.on("click", ".spos-sync-more-btn", () => this.load_sync_customers(true));
			$s.on("click", ".spos-review-pick", (e) => this.resolve_review($(e.currentTarget).attr("data-event"), $(e.currentTarget).attr("data-choice")));
			$s.on("click", ".spos-conflict-pick", (e) => {
				const $b = $(e.currentTarget);
				this.resolve_conflict($b.attr("data-mapping"), $b.attr("data-field"), $b.attr("data-choice"));
			});
			$s.on("click", ".spos-verify", (e) => this.verify($(e.currentTarget).attr("data-customer"), $(e.currentTarget).attr("data-site")));
		}
		this.$sync.toggle(show);
		if (this.sync_btn) this.sync_btn.text(show ? __("Customers") : __("Synchronization"));
		if (show) this.load_sync();
	}

	async load_sync() {
		const S = this.S;
		const [o, r] = await Promise.all([S.get("customer_sync.get_overview"), S.get("customer_sync.get_reviews")]);
		const review = o.verify + o.conflicts;
		this.$sync.find(".spos-sync-kpis").html([
			S.kpi_card({ label: __("Unified customers"), value_html: S.esc(o.customers), icon: "customer", sub: __("{0} linked on a business", [o.mapped]) }),
			S.kpi_card({ label: __("Pending"), value_html: S.esc(o.pending), icon: "refresh", state: o.pending ? "warn" : "", state_label: o.pending ? __("Waiting") : "",
				sub: o.unavailable ? __("{0} business not reachable", [o.unavailable]) : __("Being set up on a business") }),
			S.kpi_card({ label: __("Failed"), value_html: S.esc(o.failed), icon: "triangle-alert", state: o.failed ? "alert" : "", state_label: o.failed ? __("Retry") : "",
				sub: __("Retries used up") }),
			S.kpi_card({ label: __("Needs review"), value_html: S.esc(review), icon: "users", state: review ? "warn" : "", state_label: review ? __("Decide") : "",
				sub: o.last_sync ? __("Last checked {0}", [frappe.datetime.prettyDate(o.last_sync)]) : __("Not checked yet") }),
		].join(""));
		this.$sync.find(".spos-sync-sites").html(S.panel({
			title: __("Businesses"),
			tools: `<button type="button" class="btn btn-default btn-sm spos-sync-import">${__("Sync All Customers")}</button>
				<button type="button" class="btn btn-default btn-sm spos-sync-retry">${__("Retry Failed")}</button>`,
			body: o.sites.length ? S.table({
				cols: [{ label: __("Business") }, { label: __("Automatic sync") }, { label: __("Linked") }, { label: __("Last check") }, { label: __("Last run") }, { label: "", cls: "text-right" }],
				min: 720,
				rows: o.sites.map((s) => [
					S.site_badge(s.site_name, s.site_connection),
					s.auto ? `<span class="indicator-pill green">${__("On")}</span> <span class="spos-muted">${__("since {0}", [S.datetime(s.since)])}</span>` : `<span class="indicator-pill gray">${__("Off")}</span>`,
					S.esc(s.linked) + (s.unavailable ? ` <span class="indicator-pill red">${__("{0} not reachable", [s.unavailable])}</span>` : ""),
					S.when(s.last_check),
					s.last_run ? `${S.indicator(s.last_run.status)} <span class="spos-muted">${S.esc(__(s.last_run.run_type))} · ${__("{0} read", [s.last_run.scanned])}</span>` : "—",
					`<button class="btn btn-xs btn-default spos-sync-import" data-site="${S.esc(s.site_connection)}">${__("Sync Customers")}</button>
					${s.allow_create ? `<button class="btn btn-xs btn-default spos-sync-bulk" data-site="${S.esc(s.site_connection)}" data-name="${S.esc(s.site_name)}">${__("Bulk sync")}</button>` : ""}`,
				]),
			}) : S.empty_state(__("No business has customer lookup switched on."), "integration"),
		}));
		this.render_reviews(r);
		this.load_sync_customers();
	}

	render_reviews(r) {
		const S = this.S;
		const items = [];
		for (const e of r.events) {
			items.push(`<div class="spos-review" data-event="${S.esc(e.name)}"><div><b>${S.esc(e.remote_customer)}</b> ${S.site_badge(e.site_name, e.site_connection)} ${S.indicator(e.status)}
				<div class="spos-muted">${S.esc(e.last_error || "")}</div></div>
				<div class="spos-review-actions">${e.status === "Needs Verification"
					? e.candidates.map((c) => `<button class="btn btn-xs btn-default spos-review-pick" data-event="${S.esc(e.name)}" data-choice="${S.esc(c.customer)}">${__("Same as {0}", [S.esc(c.customer_name)])} <span class="spos-muted">${S.esc(c.mobile || "")}</span></button>`).join("")
						+ `<button class="btn btn-xs btn-default spos-review-pick" data-event="${S.esc(e.name)}" data-choice="__new__">${__("New POS customer")}</button>`
					: `<button class="btn btn-xs btn-default spos-sync-retry" data-site="${S.esc(e.site_connection)}">${__("Retry")}</button>`}
					<button class="btn btn-xs btn-default spos-review-pick" data-event="${S.esc(e.name)}" data-choice="__ignore__">${__("Leave unlinked")}</button></div></div>`);
		}
		for (const c of r.conflicts) {
			for (const f of c.fields) {
				const label = { customer_name: __("Name"), mobile: __("Mobile"), email: __("Email") }[f.field] || f.field;
				const actions = f.field === "customer_name"
					? `<button class="btn btn-xs btn-default spos-conflict-pick" data-mapping="${S.esc(c.mapping)}" data-field="${S.esc(f.field)}" data-choice="pos">${__("Keep POS value")}</button>
						<button class="btn btn-xs btn-default spos-conflict-pick" data-mapping="${S.esc(c.mapping)}" data-field="${S.esc(f.field)}" data-choice="business">${__("Use business value")}</button>`
					: `<button class="btn btn-xs btn-default spos-conflict-pick" data-mapping="${S.esc(c.mapping)}" data-field="${S.esc(f.field)}" data-choice="acknowledge">${__("Acknowledge")}</button>`;
				items.push(`<div class="spos-review"><div><b>${S.esc(c.customer_name)}</b> ${S.site_badge(c.site_name, c.site_connection)} <span class="indicator-pill orange">${S.esc(label)}</span>
					<table class="spos-table spos-conflict"><tbody>
						<tr><td class="spos-muted">${__("Last synchronized")}</td><td>${S.text(f.last)}</td></tr>
						<tr><td class="spos-muted">${__("POS (before / now)")}</td><td>${S.text(f.pos)}</td></tr>
						<tr><td class="spos-muted">${__("Business (after)")}</td><td>${S.text(f.business)}</td></tr></tbody></table>
					${f.field === "customer_name" ? "" : `<div class="spos-muted">${__("Contacts are never changed by the POS. Change the contact in ERPNext if needed.")}</div>`}</div>
					<div class="spos-review-actions">${actions}</div></div>`);
			}
		}
		for (const m of r.mappings) {
			items.push(`<div class="spos-review"><div><b>${S.esc(m.customer_name)}</b> ${S.site_badge(m.site_name, m.site_connection)} ${S.indicator(m.status)}
				<div class="spos-muted">${S.esc(m.last_error || "")}</div></div>
				<div class="spos-review-actions"><button class="btn btn-xs btn-default spos-verify" data-customer="${S.esc(m.customer)}" data-site="${S.esc(m.site_connection)}">${__("Verify")}</button>
					<button class="btn btn-xs btn-default spos-sync-history" data-customer="${S.esc(m.customer)}">${__("History")}</button></div></div>`);
		}
		this.$sync.find(".spos-sync-reviews").html(S.panel({
			title: __("Needs review"), count: items.length, count_state: items.length ? "warn" : "info",
			body: items.length ? `<div class="spos-review-list">${items.join("")}</div>` : S.empty_state(__("Nothing to decide."), "check"),
		}));
	}

	async load_sync_customers(more = false) {
		const S = this.S;
		const $s = this.$sync;
		this.sync_rows = more ? this.sync_rows || [] : [];
		const r = await S.get("customer_sync.get_customers", { query: $s.find(".spos-sync-q").val(), status: $s.find(".spos-sync-filter").val(),
			start: this.sync_rows.length, page_length: 20 });
		this.sync_rows = this.sync_rows.concat(r.rows);
		const STATE = { Linked: "green", Conflict: "orange", Pending: "orange", Creating: "orange", "Outcome Unknown": "orange", "Needs Verification": "orange",
			Failed: "red", Unavailable: "red", "No Permission": "red", Disabled: "red" };
		const OVERALL = { Linked: "green", "Partly linked": "blue", Pending: "orange", "Needs review": "orange", Failed: "red", "Not linked": "gray" };
		const pill = (status) => status ? `<span class="indicator-pill ${STATE[status] || "gray"}">${S.esc(__(status))}</span>` : `<span class="spos-muted">${__("Not linked")}</span>`;
		const sites = this.sync_rows.length ? this.sync_rows[0].sites : [];
		$s.find(".spos-sync-list").html(this.sync_rows.length ? S.table({
			cols: [{ label: "", width: "36px" }, { label: __("Customer") }, { label: __("Mobile") }, ...sites.map((x) => ({ label: x.site_name })),
				{ label: __("Last synced") }, { label: __("Overall") }, { label: "", cls: "text-right" }],
			min: 760,
			rows: this.sync_rows.map((c) => [
				`<input type="checkbox" class="spos-sync-pick" value="${S.esc(c.customer)}" aria-label="${__("Select {0}", [S.esc(c.customer_name)])}">`,
				`<b>${S.esc(c.customer_name)}</b>`,
				S.text(c.mobile),
				...c.sites.map((x) => pill(x.status)),
				S.when(c.last_synced),
				`<span class="indicator-pill ${OVERALL[c.overall] || "gray"}">${S.esc(__(c.overall))}</span>`,
				`<button class="btn btn-xs btn-default spos-sync-history" data-customer="${S.esc(c.customer)}">${__("History")}</button>
				<a class="btn btn-xs btn-default" href="/desk/customer/${encodeURIComponent(c.customer)}">${__("Open")}</a>`,
			]),
		}) : S.empty_state(__("No customers found."), "customer"));
		$s.find(".spos-sync-more").html(r.has_more ? `<button type="button" class="btn btn-default btn-sm spos-sync-more-btn">${__("Show more")}</button>` : "");
		$s.find(".spos-sync-selected").prop("disabled", true);
	}

	async run_import(site) {
		const r = await this.S.call("customer_sync.sync_customers", { site_connection: site }, { freeze: true });
		if (r.runs.length) frappe.show_alert({ message: __("Customer sync started ({0} businesses). It runs in the background.", [r.runs.length]), indicator: "blue" }, 6);
		if ((r.already_running || []).length) frappe.show_alert({ message: __("Customer sync is already running for {0}. Wait for it to finish.", [r.already_running.map((a) => this.S.esc(a.site)).join(", ")]), indicator: "orange" }, 6);
		setTimeout(() => this.sync_open && this.load_sync(), 1500);
	}

	async retry_failed(site) {
		const r = await this.S.call("customer_sync.retry_failed", { site_connection: site }, { freeze: true });
		frappe.show_alert({ message: __("{0} items queued again.", [r.queued]), indicator: "blue" }, 5);
		this.load_sync();
	}

	bulk_push(site, name) {
		const S = this.S;
		const d = new frappe.ui.Dialog({
			title: __("Bulk sync to {0}", [S.esc(name)]),
			fields: [
				{ fieldtype: "HTML", options: `<div class="spos-note">${__("Every POS customer with a mobile number that is not yet on {0} will be found there, or created when nobody there could be the same person. This writes to that business. Type the business code to confirm.", [S.esc(name)])}</div>` },
				{ fieldtype: "Data", fieldname: "confirm", label: __("Business code"), reqd: 1 },
			],
			primary_action_label: __("Start bulk sync"),
			primary_action: async (v) => {
				const r = await S.call("customer_sync.bulk_push", { site_connection: site, confirm: v.confirm }, { freeze: true });
				d.hide();
				frappe.show_alert({ message: __("{0} customers queued.", [r.queued]), indicator: "blue" }, 6);
				this.load_sync();
			},
		});
		d.show();
	}

	async sync_selected() {
		const names = this.$sync.find(".spos-sync-pick:checked").map((_, el) => el.value).get();
		const r = await this.S.call("customer_sync.sync_selected", { customers: names }, { freeze: true });
		const skipped = r.without_mobile.length ? " " + __("{0} without a mobile number or with no business taking part were skipped.", [r.without_mobile.length]) : "";
		frappe.show_alert({ message: __("{0} customers queued.", [names.length - r.without_mobile.length]) + skipped, indicator: "blue" }, 6);
		this.load_sync();
	}

	async resolve_review(event, choice) {
		await this.S.call("customer_sync.resolve_review", { event, choice }, { freeze: true });
		this.load_sync();
	}

	async resolve_conflict(mapping, field, choice) {
		await this.S.call("customer_sync.resolve_conflict", { mapping, field, choice }, { freeze: true });
		this.load_sync();
	}

	async verify(customer, site) {
		const r = await this.S.call("customer_sync.verify_mapping", { customer, site_connection: site }, { freeze: true });
		const [label, color] = this.S.customer_state(r.state);
		frappe.show_alert({ message: `${this.S.esc(r.site_name)}: ${this.S.esc(label)}${r.message ? " · " + this.S.esc(r.message) : ""}`, indicator: color }, 7);
		this.load_sync();
	}

	async history(customer) {
		const S = this.S;
		const h = await S.get("customer_sync.get_history", { customer });
		const vals = (v) => ["customer_name", "mobile", "email"].map((k) => S.text(v && v[k])).join(" · ");
		const d = new frappe.ui.Dialog({ title: __("Sync history: {0}", [S.esc(h.customer_name)]), size: "large", fields: [{ fieldtype: "HTML", fieldname: "body" }] });
		d.fields_dict.body.$wrapper.html(`
			${S.section(__("Businesses"), h.mappings.length ? S.table({
				cols: [{ label: __("Business") }, { label: __("Status") }, { label: __("Customer there") }, { label: __("Last synchronized values") }, { label: __("Last synced") }],
				rows: h.mappings.map((m) => [S.esc(m.site_connection), S.indicator(m.status), S.text(m.remote_customer), vals(m.synced_values), S.when(m.last_synced_on)]),
			}) : S.empty_state(__("Not linked on any business."), "integration"))}
			${S.section(__("Activity"), h.logs.length ? S.table({
				cols: [{ label: __("When") }, { label: __("What") }, { label: __("Business") }, { label: __("Details") }],
				rows: h.logs.map((l) => [S.when(l.creation), `${S.esc(l.operation)} ${S.indicator(l.status)}`, S.text(l.site_connection), S.text(l.message)]),
			}) : S.empty_state(__("No activity recorded."), "list"))}`);
		d.show();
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
			await S.call("customers.link_remote_customer", { customer: this.customer.name, site_connection: site, token: rows[Number($(e.currentTarget).attr("data-i"))].token }, { freeze: true });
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
