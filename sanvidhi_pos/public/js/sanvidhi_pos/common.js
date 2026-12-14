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
	};

	function call(method, args, opts = {}) {
		return new Promise((resolve, reject) => {
			frappe.call({
				method: API + method,
				args: args || {},
				type: opts.type || "POST",
				freeze: !!opts.freeze,
				freeze_message: opts.freeze_message,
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

	function empty_state(message, icon = "search") {
		return `<div class="spos-empty">${frappe.utils.icon(icon, "lg")}<div>${esc(message)}</div></div>`;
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
							(i) => `<tr><td>${esc(i.item_name || i.item_code)}<div class="spos-r-muted">${esc(i.item_code)}</div></td>
							<td class="text-right">${esc(i.qty)} ${esc(i.uom || "")}</td>
							<td class="text-right">${money(i.rate, b.currency)}</td>
							<td class="text-right">${money(i.amount, b.currency)}</td></tr>`
						)
						.join("")}</tbody>
				</table>
				<div class="spos-r-totals">
					<div><span>${__("Net Total")}</span><span>${money(b.net_total, b.currency)}</span></div>
					${(b.taxes || [])
						.map((t) => `<div><span>${esc(t.description)}</span><span>${money(t.tax_amount, b.currency)}</span></div>`)
						.join("")}
					<div class="spos-r-grand"><span>${__("Total ({0})", [esc(b.company)])}</span><span>${money(b.rounded_total || b.grand_total, b.currency)}</span></div>
				</div>
			</div>`
			)
			.join("");
		const pending = (r.pending || []).length
			? `<div class="spos-r-pending"><b>${__("Not yet invoiced")}</b>: ${(r.pending || []).map((p) => esc(p.site_name)).join(", ")}</div>`
			: "";
		const totals = Object.entries(r.totals_by_currency || {})
			.map(([cur, amt]) => `<div class="spos-r-grand"><span>${__("Amount Payable")} (${esc(cur)})</span><span>${money(amt, cur)}</span></div>`)
			.join("");
		const payments = (r.payments || []).length
			? `<div class="spos-r-payments">${(r.payments || [])
					.map((p) => `<div><span>${esc(p.mode_of_payment)}${p.reference_no ? " · " + esc(p.reference_no) : ""}</span><span>${money(p.amount)}</span></div>`)
					.join("")}<div class="spos-r-muted">${__("Payment recorded at the counter. Settlement between businesses is not performed by Sanvidhi POS.")}</div></div>`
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
		w.document.write(`<!doctype html><html><head><meta charset="utf-8"><title>${esc(r.transaction)}</title><style>${css}</style></head>
			<body>${receipt_html(r)}<script>window.onload=function(){window.print()}<\/script></body></html>`);
		w.document.close();
	}

	function nav_buttons(page, current) {
		const links = [
			["sanvidhi-pos-home", __("Home")],
			["spos-terminal", __("POS Counter")],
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
		receipt_html,
		show_receipt,
		print_receipt,
		nav_buttons,
		ASSETS: ["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"],
	};
})();
