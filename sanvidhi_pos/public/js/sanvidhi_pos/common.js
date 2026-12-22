// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Shared helpers for the Sanvidhi POS Desk pages. Loaded with frappe.require (no build step).
// Everything that came from a business site (item names, customer names, errors) is untrusted:
// it is always passed through `esc` before it is put into HTML.

(function () {
	if (window.spos && window.spos.loaded) return;

	const API = "sanvidhi_pos.api.";
	const esc = (v) => frappe.utils.escape_html(v == null ? "" : String(v));

	const STATUS_COLORS = {
		Draft: "gray",
		Pending: "orange",
		Processing: "blue",
		Completed: "green",
		"Partially Completed": "orange",
		Failed: "red",
		Cancelled: "gray",
		"Return Pending": "purple",
		Submitted: "green",
		Submitting: "blue",
		"Draft Created": "blue",
		Discarded: "gray",
		Connected: "green",
		Open: "green",
		On: "green",
		Closed: "gray",
		"Pending Review": "orange",
		Reviewed: "green",
		"Not Tested": "gray",
		Recorded: "blue",
		Settled: "green",
		"Partly Settled": "blue",
		"Not Recorded": "gray",
		"Not Posted": "gray",
		Posting: "blue",
		Posted: "green",
		"Outcome Unknown": "orange",
		"Verification Failed": "red",
		Reversed: "gray",
		Collected: "green",
		Unpaid: "red",
		"Partly Paid": "orange",
		Confirmed: "green",
		"Recovery Required": "red",
		Reconciled: "green",
		"Reconciliation Required": "red",
	};

	function call(method, args, opts = {}) {
		return new Promise((resolve, reject) => {
			frappe.call({
				method: API + method,
				args: args || {},
				type: opts.type || "POST",
				freeze: !!opts.freeze,
				freeze_message: opts.freeze_message,
				silent: !!opts.silent,
				callback: (r) => resolve(r.message),
				error: (r) => reject(r),
			});
		});
	}

	const get = (method, args, opts = {}) => call(method, args, { ...opts, type: "GET" });

	function money(value, currency) {
		if (value == null || value === "") return "—";
		return esc(format_currency(value, currency || undefined));
	}

	function indicator(status) {
		const color = STATUS_COLORS[status] || "gray";
		return `<span class="indicator-pill ${color} spos-pill">${esc(__(status || ""))}</span>`;
	}

	function site_badge(site_name, code) {
		const hue = [...(code || site_name || "")].reduce((a, c) => (a * 31 + c.charCodeAt(0)) % 360, 7);
		return `<span class="spos-site-badge" style="--spos-hue:${hue}" title="${esc(site_name)}">${esc(site_name || code)}</span>`;
	}

	function datetime(value) {
		return value ? esc(frappe.datetime.str_to_user(value)) : "";
	}

	// Relative time ("3 hours ago") as escaped text, with the full date and time as a tooltip.
	// Frappe's comment_when() returns HTML and must never be passed through esc().
	function when(value, empty = "—") {
		if (!value) return esc(empty);
		const pretty = frappe.datetime.prettyDate ? frappe.datetime.prettyDate(value) : frappe.datetime.str_to_user(value);
		return `<span title="${esc(frappe.datetime.str_to_user(value))}">${esc(pretty)}</span>`;
	}

	// A value or a dash.
	function text(value) {
		return value == null || value === "" ? "—" : esc(value);
	}

	// An empty state, optionally with one recovery action: {label, route} (route is a Desk path such as "spos-terminal").
	function empty_state(message, icon = "search", action = null) {
		const btn = action && action.route
			? `<a class="btn btn-default btn-sm spos-empty-action" href="${esc(desk_url(action.route))}">${esc(action.label)}</a>` : "";
		return `<div class="spos-empty">${frappe.utils.icon(icon, "lg")}<div>${esc(message)}</div>${btn}</div>`;
	}

	// ------------------------------------------------------------------ design-system components
	// Role groups, the same as sanvidhi_pos/utils/permissions.py. They only decide what is *shown*;
	// every action is authorised again on the server.
	const ROLES = {
		admin: ["Sanvidhi POS Administrator", "System Manager"],
		manage: ["Sanvidhi POS Administrator", "Sanvidhi POS Manager", "System Manager"],
		sell: ["Sanvidhi POS Administrator", "Sanvidhi POS Manager", "Sanvidhi POS Cashier", "System Manager"],
		oversee: ["Sanvidhi POS Administrator", "Sanvidhi POS Manager", "Sanvidhi POS Auditor", "System Manager"],
		view: ["Sanvidhi POS Administrator", "Sanvidhi POS Manager", "Sanvidhi POS Cashier", "Sanvidhi POS Auditor", "System Manager"],
	};
	// always a boolean: frappe.user.has_role returns undefined (not false) when no role matches
	const can = (group) => frappe.session.user === "Administrator" || !!frappe.user.has_role(ROLES[group] || group);

	// "spos-transactions", "List/Sanvidhi POS Terminal", "query-report/Daily Sales Summary" -> "/desk/..."
	function desk_url(route, query) {
		const parts = String(route).split("/");
		let path;
		if (parts[0] === "List") path = frappe.router.slug(parts[1]);
		else if (parts[0] === "Form") path = `${frappe.router.slug(parts[1])}/${encodeURIComponent(parts[2] || "")}`;
		else path = parts.map((p) => encodeURIComponent(p)).join("/");
		const qs = query ? "?" + new URLSearchParams(query).toString() : "";
		return `/desk/${path}${qs}`;
	}

	// Context strip under Frappe's page head: brand line on the left, context (already-escaped HTML) on the right.
	// The page title and the page's buttons stay in Frappe's own page head, as on every other Desk page.
	function page_head({ title, subtitle, logo = false, context = "" }) {
		return `<div class="spos-page-head">
			<div class="spos-page-brand">
				${logo ? `<img src="/assets/sanvidhi_pos/images/sanvidhi-pos-logo.svg" alt="">` : ""}
				<div><h2>${esc(title)}</h2>${subtitle ? `<p>${esc(subtitle)}</p>` : ""}</div>
			</div>
			${context ? `<div class="spos-page-context">${context}</div>` : ""}
		</div>`;
	}

	function section(title, body, link = null) {
		const right = link ? `<a class="spos-link" href="${esc(desk_url(link.route, link.query))}">${esc(link.label)}</a>` : "";
		return `<section class="spos-section"><h3 class="spos-section-title"><span>${esc(title)}</span>${right}</h3>${body}</section>`;
	}

	// KPI card. value_html is already escaped/formatted. state: "alert" | "warn" | "ok" | "".
	// Rows: [icon] label / value + status pill / context line. The state is also written as a word in the
	// pill (state_label), so it is never shown by colour alone.
	function kpi_card({ label, value_html, sub = "", icon = "", state = "", state_label = "", route = null, query = null }) {
		const tag = route ? "a" : "div";
		const href = route ? ` href="${esc(desk_url(route, query))}"` : "";
		const attention = state === "alert" || state === "warn";
		const pill = state_label
			? `<span class="spos-kpi-state is-${esc(state || "neutral")}">${attention ? frappe.utils.icon("triangle-alert", "xs") : ""}${esc(state_label)}</span>` : "";
		return `<${tag} class="spos-card spos-kpi ${state ? "is-" + state : ""}"${href} data-kpi="${esc(label)}">
			<div class="spos-kpi-top">${icon ? `<span class="spos-kpi-icon">${frappe.utils.icon(icon, "sm")}</span>` : ""}
				<span class="spos-kpi-label" title="${esc(label)}">${esc(label)}</span></div>
			<div class="spos-kpi-main"><div class="spos-kpi-value" title="${esc(strip_html(value_html))}">${value_html}</div>${pill}</div>
			<div class="spos-kpi-sub" title="${esc(sub)}">${esc(sub)}</div>
		</${tag}>`;
	}

	// Quick-access tile with an optional count (shown only when > 0).
	function tile({ label, route, icon = "list", count = null, count_state = "", title = "" }) {
		const badge = count ? `<span class="spos-count ${count_state ? "is-" + count_state : ""}" aria-label="${esc(__("{0} pending", [count]))}">${esc(count)}</span>` : "";
		return `<a class="spos-tile" href="${esc(desk_url(route))}" title="${esc(title || label)}" data-tile="${esc(label)}">
			<span class="spos-tile-icon">${frappe.utils.icon(icon, "sm")}</span><span class="spos-tile-label">${esc(label)}</span>${badge}</a>`;
	}

	// A card of links: {title, icon, links: [{label, route, query?, count?}]}. Empty groups are dropped.
	function link_group({ title, icon = "folder-normal", links }) {
		if (!links.length) return "";
		return `<div class="spos-card spos-group"><h6>${frappe.utils.icon(icon, "sm")}<span>${esc(title)}</span></h6><ul>
			${links.map((l) => `<li><a href="${esc(desk_url(l.route, l.query))}"><span>${esc(l.label)}</span>${l.count ? `<span class="spos-count">${esc(l.count)}</span>` : ""}</a></li>`).join("")}
		</ul></div>`;
	}

	// A card with a title row (optional count badge and tools on the right) and a body.
	function panel({ title = "", body = "", tools = "", count = null, count_state = "info", cls = "" }) {
		const head = title || tools
			? `<header><h5>${title}${count != null && count !== "" ? ` <span class="spos-count is-${count_state}">${esc(count)}</span>` : ""}</h5>
				${tools ? `<div class="spos-panel-tools">${tools}</div>` : ""}</header>`
			: "";
		return `<section class="spos-card spos-panel ${cls}">${head}${body}</section>`;
	}

	// One table builder for every page. cols: [{label, cls, width}]; rows: arrays of cell HTML (already escaped).
	// Each cell carries its column label. A stackable table never scrolls sideways: when it does not fit its own
	// box (a side panel, a tablet, a phone) each row becomes a block of "label  value" lines (see fit_table).
	// min: a minimum width, used only by fixed-layout tables (which otherwise always "fit" by truncating).
	function table({ cols, rows, row_attr = () => "", min = 0, stack = true, fixed = false, cls = "" }) {
		const widths = cols.some((c) => c.width) ? `<colgroup>${cols.map((c) => `<col${c.width ? ` style="width:${c.width}"` : ""}>`).join("")}</colgroup>` : "";
		const head = `<thead><tr>${cols.map((c) => `<th class="${c.cls || ""}">${c.label ? esc(c.label) : ""}</th>`).join("")}</tr></thead>`;
		const body = rows.map((r, i) => `<tr ${row_attr(i)}>${r.map((cell, j) => `<td class="${(cols[j] && cols[j].cls) || ""}" data-label="${esc((cols[j] && cols[j].label) || "")}"><span class="spos-cell">${cell == null ? "" : cell}</span></td>`).join("")}</tr>`).join("");
		const classes = ["spos-table", stack ? "spos-stack-sm" : "", fixed ? "spos-table-fixed" : "", cls].filter(Boolean).join(" ");
		return `<div class="spos-table-wrap"><table class="${classes}"${min ? ` style="--spos-min:${Number(min)}px"` : ""}>${widths}${head}<tbody>${body}</tbody></table></div>`;
	}

	// Measure each stackable table against its box whenever the box changes width: table if it fits, stacked rows if not.
	function fit_table(wrap) {
		const t = wrap.querySelector(":scope > table.spos-stack-sm");
		if (!t) return;
		wrap.classList.remove("is-stacked");
		if (t.scrollWidth > wrap.clientWidth + 1) wrap.classList.add("is-stacked");
	}
	// Quick Access tiles and workspace groups fill the width with no empty slot in the last row:
	// all cards in one row when they fit (minimum 104 / 240px each); otherwise the widest column count that
	// divides them evenly (9 tiles -> 3 x 3, 8 -> 4 x 2); failing that, rows as even as possible (7 -> 4 + 3).
	function fit_tiles(grid) {
		const n = grid.children.length;
		if (!n) return;
		const gap = parseFloat(getComputedStyle(grid).columnGap) || 12;
		const min = grid.classList.contains("spos-groups") ? 240 : 104;
		const max_cols = Math.max(1, Math.floor((grid.clientWidth + gap) / (min + gap)));
		let cols = Math.min(n, max_cols);
		if (cols < n) {
			let even = 0;
			for (let c = cols; c >= 2 && !even; c--) if (n % c === 0) even = c;
			cols = even || Math.ceil(n / Math.ceil(n / max_cols));
		}
		grid.style.gridTemplateColumns = `repeat(${cols}, minmax(0, 1fr))`;
	}
	if (!window.spos_table_fitter && window.ResizeObserver && window.MutationObserver) {
		const widths = new WeakMap();
		const fit = (el) => (el.classList.contains("spos-table-wrap") ? fit_table(el) : fit_tiles(el));
		const ro = new ResizeObserver((entries) => entries.forEach((e) => {
			const w = Math.round(e.contentRect.width);
			if (widths.get(e.target) === w) return; // height changes (stacking itself) do not re-measure
			widths.set(e.target, w);
			fit(e.target);
		}));
		const watch = () => document.querySelectorAll(".spos-table-wrap:not([data-fit]), .spos-tiles:not([data-fit]), .spos-groups:not([data-fit])").forEach((w) => {
			w.dataset.fit = "1";
			fit(w);
			ro.observe(w);
		});
		window.spos_table_fitter = new MutationObserver(watch);
		window.spos_table_fitter.observe(document.body, { childList: true, subtree: true });
		watch();
	}

	function receipt_html(r) {
		const businesses = (r.businesses || [])
			.map(
				(b) => `
			<div class="spos-r-business">
				<div class="spos-r-bhead">
					<div><b>${esc(b.company)}</b><div class="spos-r-muted">${esc(b.site_name)}</div></div>
					<div class="text-right">${esc(r.is_return ? __("Credit Note") : __("Invoice"))}<br><b>${esc(b.invoice)}</b></div>
				</div>
				<table class="spos-r-table">
					<thead><tr><th>${__("Item")}</th><th class="text-right">${__("Qty")}</th><th class="text-right">${__("Rate")}</th><th class="text-right">${__("Amount")}</th></tr></thead>
					<tbody>${(b.items || [])
						.map(
							(i) => `<tr><td>${esc(i.item_name || i.item_code)}<div class="spos-r-muted">${esc(i.item_code)}${
								i.price_list_rate != null && flt(i.price_list_rate) > flt(i.rate) ? " · " + (((i.schemes || []).length && !i.discount_type)
									? __("Price {0}, scheme {1}", [money(i.price_list_rate, b.currency), money(flt(i.price_list_rate) - flt(i.rate), b.currency) + "/" + __("unit")])
									: __("Price {0}, discount {1}", [money(i.price_list_rate, b.currency),
										i.discount_type === "Amount" ? money(i.discount_value, b.currency) : money(flt(i.price_list_rate) - flt(i.rate), b.currency) + "/" + __("unit")])) : ""}${
								(i.schemes || []).length ? " · " + __("Scheme: {0}", [i.schemes.map((s) => esc(s.title)).join(", ")]) : ""}</div></td>
							<td class="text-right">${esc(i.qty)} ${esc(i.uom || "")}</td>
							<td class="text-right">${money(i.rate, b.currency)}</td>
							<td class="text-right">${money(i.amount, b.currency)}</td></tr>`
						)
						.join("")}${(b.free_items || [])
						.map(
							(f) => `<tr><td>${esc(f.item_name || f.item_code)} <b>(${__("Free")})</b><div class="spos-r-muted">${esc(f.item_code)}${
								(f.schemes || []).length ? " · " + __("Scheme: {0}", [f.schemes.map((s) => esc(s.title)).join(", ")]) : ""}</div></td>
							<td class="text-right">${esc(flt(f.qty))} ${esc(f.uom || "")}</td>
							<td class="text-right">${money(f.rate, b.currency)}</td>
							<td class="text-right">${money(f.amount, b.currency)}</td></tr>`
						)
						.join("")}</tbody>
				</table>
				<div class="spos-r-totals">
					${flt(b.item_discount_total) || flt(b.bill_discount_amount) || flt(b.scheme_item_discount_total) || flt(b.scheme_discount_amount)
						? `<div><span>${__("Original subtotal")}</span><span>${money(b.gross_total, b.currency)}</span></div>` : ""}
					${flt(b.scheme_item_discount_total) ? `<div><span>${__("Scheme discounts")}</span><span>− ${money(Math.abs(flt(b.scheme_item_discount_total)), b.currency)}</span></div>` : ""}
					${flt(b.item_discount_total) ? `<div><span>${__("Item discounts")}</span><span>− ${money(Math.abs(flt(b.item_discount_total)), b.currency)}</span></div>` : ""}
					${flt(b.scheme_discount_amount) ? `<div><span>${__("Bill scheme")}${(b.bill_schemes || []).length ? " (" + b.bill_schemes.map((s) => esc(s.title)).join(", ") + ")" : ""}</span><span>− ${money(Math.abs(flt(b.scheme_discount_amount)), b.currency)}</span></div>` : ""}
					${flt(b.bill_discount_amount) ? `<div><span>${__("Bill discount")}</span><span>− ${money(Math.abs(flt(b.bill_discount_amount)), b.currency)}</span></div>` : ""}
					<div><span>${__("Net Total")}</span><span>${money(b.net_total, b.currency)}</span></div>
					${(b.taxes || [])
						.map((t) => `<div><span>${esc(t.description)}</span><span>${money(t.tax_amount, b.currency)}</span></div>`)
						.join("")}
					<div class="spos-r-grand"><span>${__("Total ({0})", [esc(b.company)])}</span><span>${money(b.rounded_total || b.grand_total, b.currency)}</span></div>
					${!r.is_return && b.collected != null ? `<div><span>${__("Paid now")}</span><span>${money(b.collected, b.currency)}</span></div>` : ""}
					${!r.is_return && flt(b.remaining_due) > 0 ? `<div><span>${__("Still due")}</span><span>${money(b.remaining_due, b.currency)}</span></div>` : ""}
					${(b.payment_entries || [])
						.map((e) => `<div class="spos-r-muted"><span>${__("Payment Entry {0} · {1}", [esc(e.payment_entry), esc(e.mode_of_payment)])}</span><span>${money(e.amount, b.currency)}</span></div>`)
						.join("")}
				</div>
			</div>`
			)
			.join("");
		const pending = (r.pending || []).length
			? `<div class="spos-r-pending"><b>${__("Not yet invoiced")}</b>: ${(r.pending || []).map((p) => esc(p.site_name)).join(", ")}</div>`
			: "";
		const first_currency = Object.keys(r.totals_by_currency || {})[0];
		const totals = (flt(r.scheme_savings) ? `<div><span>${__("Scheme savings")}</span><span>${money(r.scheme_savings, first_currency)}</span></div>` : "")
			+ (flt(r.discount_total) ? `<div><span>${__("You saved")}</span><span>${money(r.discount_total, first_currency)}</span></div>` : "")
			+ Object.entries(r.totals_by_currency || {})
				.map(([cur, amt]) => `<div class="spos-r-grand"><span>${__("Amount Payable")} (${esc(cur)})</span><span>${money(amt, cur)}</span></div>`)
				.join("");
		const one_currency = Object.keys(r.totals_by_currency || {}).length === 1 ? Object.keys(r.totals_by_currency)[0] : undefined;
		const payments = (r.payments || []).length || flt(r.due)
			? `<div class="spos-r-payments">${(r.payments || [])
					.map((p) => `<div><span>${esc(p.mode_of_payment)}${p.reference_no ? " · " + esc(p.reference_no) : ""}</span><span>${money(p.amount, one_currency)}</span></div>`)
					.join("")}${flt(r.due) ? `<div class="spos-r-grand"><span>${__("Remaining due")}</span><span>${money(r.due, one_currency)}</span></div>` : ""}
					<div class="spos-r-muted">${__("Payment recorded at the counter.")}</div></div>`
			: "";
		return `
		<div class="spos-receipt">
			<div class="spos-r-brand">
				<div class="spos-r-name">${esc(r.brand || "Sanvidhi POS")}</div>
				<div class="spos-r-tag">${esc(r.tagline || "")}</div>
			</div>
			<div class="spos-r-meta">
				<div><span>${r.is_return ? __("Return") : __("Transaction")}</span><b>${esc(r.transaction)}</b></div>
				${r.return_against ? `<div><span>${__("Against")}</span><b>${esc(r.return_against)}</b></div>` : ""}
				<div><span>${__("Date")}</span><span>${datetime(r.posting_datetime)}</span></div>
				<div><span>${__("Customer")}</span><span>${esc(r.customer_name || __("Walk-in"))}</span></div>
				${r.customer_address ? `<div><span>${__("Address")}</span><span class="spos-r-address">${esc(r.customer_address)}</span></div>` : ""}
				<div><span>${__("Cashier")}</span><span>${esc(r.cashier_name || r.cashier || "")}</span></div>
			</div>
			${businesses}
			${pending}
			<div class="spos-r-summary">${totals}</div>
			${payments}
			<div class="spos-r-notes">${(r.notes || []).map((n) => `<p>${esc(n)}</p>`).join("")}</div>
		</div>`;
	}

	function show_receipt(transaction) {
		return get("transactions.get_receipt", { transaction }).then((r) => {
			const d = new frappe.ui.Dialog({
				title: r.is_return ? __("Return Receipt") : __("Receipt"),
				size: "large",
				fields: [{ fieldtype: "HTML", fieldname: "body" }],
				primary_action_label: __("Print"),
				primary_action: () => print_receipt(r),
			});
			d.fields_dict.body.$wrapper.html(receipt_html(r));
			d.show();
			return d;
		});
	}

	function print_receipt(r) {
		print_html(r.transaction, receipt_html(r));
	}

	// The slip a customer gets for dues paid later.
	function due_receipt_html(v) {
		const t = v.doc;
		const by_site = {};
		v.invoices.filter((i) => flt(i.allocated)).forEach((i) => (by_site[i.site_name] = by_site[i.site_name] || []).push(i));
		return `<div class="spos-receipt">
			<div class="spos-r-brand"><div class="spos-r-name">Sanvidhi POS</div><div class="spos-r-tag">${__("Payment of dues")}${t.status === "Reversed" ? ` · ${__("REVERSED")}` : ""}</div></div>
			<div class="spos-r-meta"><div><span>${__("Receipt")}</span><b>${esc(t.name)}</b></div>
				<div><span>${__("Date")}</span><span>${datetime(t.posting_datetime)}</span></div>
				<div><span>${__("Customer")}</span><span>${esc(t.customer_name)}</span></div>
				<div><span>${__("Cashier")}</span><span>${esc(v.cashier_name)}</span></div></div>
			${Object.entries(by_site).map(([site, rows]) => `<div class="spos-r-business"><b>${esc(site)}</b>
				<table class="spos-r-table"><thead><tr><th>${__("Invoice")}</th><th class="text-right">${__("Paid")}</th><th class="text-right">${__("Still due")}</th></tr></thead>
				<tbody>${rows.map((i) => `<tr><td>${esc(i.remote_invoice)}</td><td class="text-right">${money(i.allocated, t.currency)}</td><td class="text-right">${money(i.remaining, t.currency)}</td></tr>`).join("")}</tbody></table></div>`).join("")}
			<div class="spos-r-summary"><div class="spos-r-grand"><span>${__("Received")}</span><span>${money(t.amount, t.currency)}</span></div>
				<div><span>${__("Remaining due")}</span><span>${money(t.remaining_due, t.currency)}</span></div></div>
			<div class="spos-r-payments">${v.tenders.map((p) => `<div><span>${esc(p.mode_of_payment)}${p.reference_no ? " · " + esc(p.reference_no) : ""}</span><span>${money(p.amount, t.currency)}</span></div>`).join("")}</div>
			<div class="spos-r-notes"><p>${__("Each business credits its share to the invoices listed above.")}</p></div></div>`;
	}

	function print_html(title, html) {
		const w = window.open("", "_blank", "noopener=no,width=420,height=700");
		if (!w) {
			frappe.msgprint(__("Allow pop-ups to print the receipt."));
			return;
		}
		const css = `body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:12px;color:#111;margin:12px}
			.text-right{text-align:right}.spos-r-brand{text-align:center;border-bottom:1px dashed #999;padding-bottom:8px;margin-bottom:8px}
			.spos-r-name{font-size:18px;font-weight:700}.spos-r-tag{font-size:11px;color:#555}
			.spos-r-meta div,.spos-r-totals div,.spos-r-summary div,.spos-r-payments div{display:flex;justify-content:space-between;gap:8px}
			.spos-r-business{border-top:1px dashed #999;margin-top:8px;padding-top:8px}.spos-r-bhead{display:flex;justify-content:space-between}
			.spos-r-table{width:100%;border-collapse:collapse;margin:6px 0}.spos-r-table th,.spos-r-table td{padding:2px 0;vertical-align:top}
			.spos-r-table th{border-bottom:1px solid #ccc;font-weight:600}.spos-r-muted{color:#666;font-size:10px}
			.spos-r-grand{font-weight:700;border-top:1px solid #ccc;padding-top:3px}.spos-r-summary{border-top:2px solid #111;margin-top:8px;padding-top:6px}
			.spos-r-notes{border-top:1px dashed #999;margin-top:8px;font-size:10px;color:#444}.spos-r-pending{color:#a15c00;margin-top:6px}`;
		w.document.write(`<!doctype html><html><head><meta charset="utf-8"><title>${esc(title)}</title><style>${css}</style></head>
			<body>${html}<script>window.onload=function(){window.print()}<\/script></body></html>`);
		w.document.close();
	}

	function nav_buttons(page, current) {
		const links = [
			["sanvidhi-pos-home", __("Home")],
			["spos-terminal", __("POS Counter")],
			["spos-dues", __("Collect Dues")],
			["spos-transactions", __("Transactions")],
			["spos-recovery", __("Recovery")],
			["spos-returns", __("Returns")],
			["spos-products", __("Products")],
			["spos-customers", __("Customers")],
			["spos-counters", __("POS Counter Management")],
			["List/Sanvidhi Site Connection", __("Site Connections")],
		];
		links
			.filter(([route]) => route !== current)
			.forEach(([route, label]) => page.add_inner_button(label, () => frappe.set_route(...route.split("/")), __("Go to")));
	}

	// Customer set-up states, in the cashier's words. Customer IDs on the businesses are never shown.
	const CUSTOMER_STATE = {
		linked: [__("Ready"), "green"],
		created: [__("Ready"), "green"],
		walk_in: [__("Walk-in"), "green"],
		choose: [__("Confirm customer"), "orange"],
		unknown: [__("Pending"), "orange"],
		creating: [__("In progress"), "orange"],
		failed: [__("Not ready"), "red"],
		unavailable: [__("Not reachable"), "red"],
		denied: [__("No permission"), "red"],
		off: [__("Not allowed"), "gray"],
		not_configured: [__("Not configured"), "gray"],
		missing: [__("Not set up"), "gray"],
		pending: [__("Pending"), "orange"],
		disabled: [__("Disabled there"), "red"],
	};
	const customer_state = (state) => CUSTOMER_STATE[state] || [state, "gray"];

	// Create or find a customer on every business of the profile (the customer pages). Shows what is left to do;
	// nothing is merged. The POS counter sets a customer up per cart instead (customers.prepare_customer).
	async function ensure_customer(customer, pos_profile) {
		const rows = await call("customers.ensure_customer", { customer, pos_profile }, { freeze: true, freeze_message: __("Setting up the customer on each business…") });
		const open = rows.filter((r) => !["linked", "created"].includes(r.state));
		if (!open.length) {
			frappe.show_alert({ message: __("The customer is set up on every business."), indicator: "green" });
			return rows;
		}
		frappe.msgprint({
			title: __("Customer is not ready on every business"),
			indicator: "orange",
			message: `${rows.map((r) => { const [label, color] = customer_state(r.state); return `<div class="spos-status-site"><div>${site_badge(r.site_name, r.site_connection)}
				${r.message ? `<div class="spos-muted">${esc(r.message)}</div>` : ""}</div><span class="indicator-pill ${color} spos-pill">${esc(label)}</span></div>`; }).join("")}
				<div class="spos-note">${__("Repeating the setup only does what is missing. Nothing is merged or overwritten.")}</div>`,
		});
		return rows;
	}

	window.spos = {
		loaded: true,
		call,
		get,
		esc,
		money,
		indicator,
		site_badge,
		datetime,
		when,
		text,
		empty_state,
		ROLES,
		can,
		desk_url,
		page_head,
		section,
		kpi_card,
		tile,
		link_group,
		panel,
		table,
		receipt_html,
		show_receipt,
		print_receipt,
		print_html,
		due_receipt_html,
		ensure_customer,
		customer_state,
		nav_buttons,
		ASSETS: ["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"],
	};
})();
