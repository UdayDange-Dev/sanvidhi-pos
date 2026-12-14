// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Cash counter dialogs and views, shared by the POS Counter and POS Counter Management pages.
// Physical drawer tracking only: nothing here creates payments or settles money between businesses.
// Every figure shown comes from the server; the browser never computes the expected cash.

(function () {
	if (window.spos && window.spos.counter) return;
	const S = window.spos;
	const esc = S.esc;

	function m(value, currency) {
		return S.money(value || 0, currency);
	}

	function variance_html(value, currency) {
		const v = flt(value);
		const cls = Math.abs(v) < 0.005 ? "spos-variance-zero" : v < 0 ? "spos-variance-neg" : "spos-variance-pos";
		const label = Math.abs(v) < 0.005 ? __("Balanced") : v < 0 ? __("Short") : __("Over");
		return `<span class="${cls}">${m(v, currency)} · ${esc(label)}</span>`;
	}

	function figures_html(sum, session) {
		const cur = sum.currency;
		const tile = (label, value, cls = "") => `<div class="spos-figure ${cls}"><div class="spos-figure-label">${esc(label)}</div><div class="spos-figure-value">${value}</div></div>`;
		const tiles = [
			tile(__("Opening Cash"), m(sum.opening_cash, cur)),
			tile(__("Cash Sales"), m(sum.cash_sales, cur)),
			tile(__("Cash In"), m(sum.cash_in, cur)),
			tile(__("Cash Out"), m(sum.cash_out, cur)),
			tile(__("Cash Refunds"), m(sum.cash_refunds, cur)),
		];
		if (flt(sum.adjustments)) tiles.push(tile(__("Adjustments"), m(sum.adjustments, cur)));
		tiles.push(tile(__("Expected Cash"), m(sum.expected_cash, cur), "is-total"));
		if (session && session.status === "Closed") {
			tiles.push(tile(__("Counted Cash"), m(session.counted_cash, cur)));
			tiles.push(tile(__("Variance"), variance_html(session.variance, cur), Math.abs(flt(session.variance)) < 0.005 ? "is-ok" : "is-alert"));
			if (flt(sum.post_close_adjustments)) {
				tiles.push(tile(__("Adjusted After Closing"), m(sum.post_close_adjustments, cur)));
				tiles.push(tile(__("Variance After Adjustments"), variance_html(session.adjusted_variance, cur)));
			}
		}
		return `<div class="spos-figures">${tiles.join("")}</div>
			<div class="spos-note">${__("Non-cash payments (UPI, card, bank…) on this counter: {0}. They are not drawer cash.", [m(sum.non_cash_total, cur)])}</div>`;
	}

	function session_html(v) {
		const s = v.session;
		const sum = v.summary;
		const cur = sum.currency || s.currency;
		const warn = [];
		(sum.uncounted || []).forEach((u) => warn.push(__("{0} {1} on {2} ({3}) is not counted.", [m(u.amount, cur), u.is_return ? __("refund") : __("cash"), esc(u.transaction), esc(__(u.status))])));
		if ((sum.blocking_transactions || []).length) warn.push(__("Checkouts still in progress: {0}. Finish or cancel them before closing.", [sum.blocking_transactions.map(esc).join(", ")]));
		const moves = (v.movements || []).length
			? `<div class="spos-table-wrap"><table class="spos-table spos-table-fixed spos-min-560"><colgroup><col style="width:16%"><col style="width:16%"><col style="width:14%"><col><col style="width:18%"></colgroup>
				<thead><tr><th>${__("When")}</th><th>${__("Type")}</th><th class="text-right">${__("Amount")}</th><th>${__("Reason / Reference")}</th><th>${__("By")}</th></tr></thead><tbody>
				${v.movements.map((mv) => `<tr><td class="spos-muted">${S.when(mv.posting_datetime)}</td>
					<td>${esc(__(mv.movement_type))}${mv.after_closing ? `<div class="spos-muted">${__("after closing")}</div>` : ""}</td>
					<td class="text-right">${m(mv.movement_type === "Cash Out" ? -mv.amount : mv.amount, cur)}</td>
					<td class="spos-ellipsis" title="${esc(mv.notes || "")}">${esc(mv.reason)}${mv.reference_no ? ` <span class="spos-muted">· ${esc(mv.reference_no)}</span>` : ""}</td>
					<td class="spos-ellipsis">${esc(frappe.user.full_name(mv.recorded_by))}${mv.approved_by && mv.approved_by !== mv.recorded_by ? `<div class="spos-muted">${__("approved by {0}", [esc(frappe.user.full_name(mv.approved_by))])}</div>` : ""}</td></tr>`).join("")}
				</tbody></table></div>`
			: `<div class="spos-muted">${__("No cash in or cash out recorded.")}</div>`;
		const pays = (v.payments || []).length
			? `<div class="spos-table-wrap"><table class="spos-table spos-table-fixed spos-min-560"><colgroup><col style="width:22%"><col style="width:18%"><col style="width:20%"><col style="width:18%"><col style="width:22%"></colgroup>
				<thead><tr><th>${__("Transaction")}</th><th>${__("Mode")}</th><th>${__("Business")}</th><th class="text-right">${__("Amount")}</th><th class="text-right">${__("Status")}</th></tr></thead><tbody>
				${v.payments.map((p) => `<tr class="spos-click" data-txn="${esc(p.transaction)}"><td><b>${esc(p.transaction)}</b>${p.is_return ? `<div class="spos-muted">${__("Refund")}</div>` : ""}</td>
					<td>${esc(p.mode_of_payment)}${p.is_cash ? "" : `<div class="spos-muted">${__("not drawer cash")}</div>`}</td>
					<td>${p.intended_site ? S.site_badge(p.intended_site, p.intended_site) : `<span class="spos-muted">${__("Not allocated")}</span>`}</td>
					<td class="text-right">${m(p.is_return ? -p.amount : p.amount, cur)}</td><td class="text-right">${S.indicator(p.status)}</td></tr>`).join("")}
				</tbody></table></div>`
			: `<div class="spos-muted">${__("No payments recorded on this counter yet.")}</div>`;
		const biz = (sum.cash_by_business || []).length
			? `<div class="spos-table-wrap"><table class="spos-table"><thead><tr><th>${__("Business")}</th><th class="text-right">${__("Cash Sales")}</th><th class="text-right">${__("Cash Refunds")}</th><th class="text-right">${__("Net Cash")}</th></tr></thead><tbody>
				${sum.cash_by_business.map((b) => `<tr><td>${b.site_connection ? S.site_badge(b.site_name || b.site_connection, b.site_connection) : `<span class="spos-muted">${__("Not allocated to a business")}</span>`}</td>
					<td class="text-right">${m(b.cash_sales, cur)}</td><td class="text-right">${m(b.cash_refunds, cur)}</td><td class="text-right">${m(b.net_cash, cur)}</td></tr>`).join("")}</tbody></table></div>
				<div class="spos-note">${__("A payment's business is the one the cashier chose when recording it. Nothing is split between businesses automatically; settlement is not performed.")}</div>`
			: "";
		const meta = `<div class="spos-kv" style="margin-bottom:12px">
			<span>${__("POS Counter")}</span><span>${esc(v.terminal_name || s.terminal)}</span>
			<span>${__("Cashier")}</span><span>${esc(v.cashier_name || s.cashier)}</span>
			<span>${__("Status")}</span><span>${S.indicator(s.status)}${s.review_status ? " " + S.indicator(s.review_status) : ""}</span>
			<span>${__("Opened")}</span><span>${S.datetime(s.opening_datetime) || "—"}</span>
			${s.closing_datetime ? `<span>${__("Closed")}</span><span>${S.datetime(s.closing_datetime)} · ${esc(frappe.user.full_name(s.closed_by))}</span>` : ""}
			${s.opening_notes ? `<span>${__("Opening notes")}</span><span>${esc(s.opening_notes)}</span>` : ""}
			${s.closing_notes ? `<span>${__("Closing notes")}</span><span>${esc(s.closing_notes)}</span>` : ""}
			${s.reviewed_by ? `<span>${__("Reviewed")}</span><span>${esc(frappe.user.full_name(s.reviewed_by))} · ${S.datetime(s.reviewed_on)}</span>` : ""}
			${s.review_notes ? `<span>${__("Review notes")}</span><span>${esc(s.review_notes)}</span>` : ""}
		</div>`;
		return `${meta}${figures_html(sum, s)}
			${warn.length ? `<div class="alert alert-warning" style="margin-top:10px">${warn.map((w) => `<div>${w}</div>`).join("")}</div>` : ""}
			<h6 style="margin-top:16px">${__("Cash Movements")}</h6>${moves}
			<h6 style="margin-top:16px">${__("Payments on this Counter")}</h6>${pays}
			${biz ? `<h6 style="margin-top:16px">${__("Cash by Business")}</h6>${biz}` : ""}`;
	}

	function open_dialog(terminal, terminal_name, currency) {
		return new Promise((resolve) => {
			const d = new frappe.ui.Dialog({
				title: __("Open Counter · {0}", [terminal_name || terminal]),
				fields: [
					{ fieldtype: "HTML", fieldname: "info" },
					{ fieldtype: "Currency", fieldname: "opening_cash", label: __("Opening Cash (Float)"), options: currency, reqd: 1, default: 0 },
					{ fieldtype: "Small Text", fieldname: "opening_notes", label: __("Opening Notes") },
				],
				primary_action_label: __("Open Counter"),
				primary_action: async (v) => {
					try {
						const r = await S.call("counters.open_counter", { terminal, opening_cash: v.opening_cash, opening_notes: v.opening_notes }, { freeze: true });
						resolve(r);
						d.hide();
						frappe.show_alert({ message: __("Counter opened."), indicator: "green" });
					} catch (e) {
						/* the server message is already shown */
					}
				},
			});
			d.fields_dict.info.$wrapper.html(`<div class="spos-note">${__("Count the cash in the drawer and enter it as the opening float. Cashier: {0}. Time: now.", [esc(frappe.session.user_fullname)])}</div>`);
			d.onhide = () => resolve(null);
			d.show();
		});
	}

	function movement_dialog(view, movement_type) {
		const cur = view.summary.currency || view.session.currency;
		const out = movement_type === "Cash Out";
		const adj = movement_type === "Adjustment";
		const reasons = out
			? ["Petty cash expense", "Cash removed for bank deposit", "Approved cash withdrawal", "Change given to another counter", "Other"]
			: adj
			? ["Counting correction", "Unrecorded sale cash", "Unrecorded payout", "Other"]
			: ["Float replenishment", "Additional change added", "Cash received (approved non-sale)", "Other"];
		return new Promise((resolve) => {
			const d = new frappe.ui.Dialog({
				title: __("{0} · {1}", [__(movement_type), view.session.name]),
				fields: [
					{ fieldtype: "HTML", fieldname: "info" },
					{ fieldtype: "Currency", fieldname: "amount", label: adj ? __("Amount (+ adds to, − removes from expected cash)") : __("Amount"), options: cur, reqd: 1 },
					{ fieldtype: "Autocomplete", fieldname: "reason", label: __("Reason"), options: reasons, reqd: 1 },
					{ fieldtype: "Data", fieldname: "reference_no", label: __("Reference (voucher, deposit slip…)") },
					{ fieldtype: "Small Text", fieldname: "notes", label: __("Notes") },
				],
				primary_action_label: __("Record"),
				primary_action: async (v) => {
					try {
						const r = await S.call("counters.record_cash_movement", {
							counter_session: view.session.name, movement_type, amount: v.amount, reason: v.reason, reference_no: v.reference_no, notes: v.notes,
						}, { freeze: true });
						resolve(r);
						d.hide();
						frappe.show_alert({ message: __("{0} recorded.", [__(movement_type)]), indicator: "green" });
					} catch (e) {
						/* shown by frappe */
					}
				},
			});
			const notes = [__("Expected cash now: {0}.", [m(view.summary.expected_cash, cur)])];
			if (out && !view.is_manager) notes.push(view.cash_out_limit ? __("Cashiers may take out up to {0} at a time; more needs a POS Manager.", [m(view.cash_out_limit, cur)]) : __("Cash out needs a POS Manager."));
			if (adj) notes.push(__("Adjustments are corrections by a manager. They never change the original records and stay in the audit history."));
			d.fields_dict.info.$wrapper.html(`<div class="spos-note">${notes.join(" ")}</div>`);
			d.onhide = () => resolve(null);
			d.show();
		});
	}

	function close_dialog(view) {
		const cur = view.summary.currency || view.session.currency;
		return new Promise((resolve) => {
			const d = new frappe.ui.Dialog({
				title: __("Close Counter · {0}", [view.session.name]),
				size: "large",
				fields: [
					{ fieldtype: "HTML", fieldname: "summary" },
					{ fieldtype: "Currency", fieldname: "counted_cash", label: __("Actual Counted Cash"), options: cur, reqd: 1 },
					{ fieldtype: "HTML", fieldname: "variance" },
					{ fieldtype: "Small Text", fieldname: "closing_notes", label: __("Closing Notes"), description: __("Required when the counted cash differs from the expected cash.") },
				],
				primary_action_label: __("Close Counter"),
				primary_action: async (v) => {
					try {
						const r = await S.call("counters.close_counter", { counter_session: view.session.name, counted_cash: v.counted_cash, closing_notes: v.closing_notes }, { freeze: true });
						resolve(r);
						d.hide();
						frappe.show_alert({ message: __("Counter closed."), indicator: "green" });
					} catch (e) {
						/* shown by frappe */
					}
				},
			});
			d.fields_dict.summary.$wrapper.html(figures_html(view.summary, view.session));
			const show_variance = () => {
				const counted = d.get_value("counted_cash");
				if (counted === undefined || counted === null || counted === "") return d.fields_dict.variance.$wrapper.empty();
				const variance = flt(counted) - flt(view.summary.expected_cash);
				d.fields_dict.variance.$wrapper.html(`<div class="spos-note">${__("Variance (counted − expected)")}: ${variance_html(variance, cur)} <span class="spos-muted">${__("final figure is calculated by the server")}</span></div>`);
			};
			d.fields_dict.counted_cash.$input.on("input change", show_variance);
			d.onhide = () => resolve(null);
			d.show();
		});
	}

	function review_dialog(view) {
		return new Promise((resolve) => {
			const d = new frappe.ui.Dialog({
				title: __("Review {0}", [view.session.name]),
				fields: [{ fieldtype: "Small Text", fieldname: "review_notes", label: __("Review Notes") }],
				primary_action_label: __("Mark Reviewed"),
				primary_action: async (v) => {
					try {
						const r = await S.call("counters.review_session", { counter_session: view.session.name, review_notes: v.review_notes }, { freeze: true });
						resolve(r);
						d.hide();
					} catch (e) {
						/* shown by frappe */
					}
				},
			});
			d.onhide = () => resolve(null);
			d.show();
		});
	}

	// Record what the customer paid (sale) or what was paid back (return). Informational: no Payment
	// Entry, no settlement. Cash rows go into the cashier's open counter drawer (decided by the server).
	async function payment_dialog({ transaction, is_return, amount, sites, existing }) {
		const modes = await S.get("counters.payment_modes");
		if (!modes.length) {
			frappe.msgprint(__("No Mode of Payment is enabled."));
			return null;
		}
		const cash = modes.filter((x) => x.is_cash).map((x) => x.name);
		const site_opts = [""].concat((sites || []).map((s) => s.site_connection));
		const site_label = Object.fromEntries((sites || []).map((s) => [s.site_connection, s.site_name || s.site_connection]));
		const rows = (existing || []).length
			? existing.map((p) => ({ mode_of_payment: p.mode_of_payment, amount: p.amount, intended_site: p.intended_site || "", reference_no: p.reference_no }))
			: [{ mode_of_payment: cash[0] || modes[0].name, amount: Math.abs(flt(amount)), intended_site: (sites || []).length === 1 ? sites[0].site_connection : "" }];
		return new Promise((resolve) => {
			const d = new frappe.ui.Dialog({
				title: is_return ? __("Record refund · {0}", [transaction]) : __("Record payment · {0}", [transaction]),
				size: "large",
				fields: [
					{ fieldtype: "HTML", fieldname: "note" },
					{
						fieldtype: "Table", fieldname: "payments", label: is_return ? __("Refunds paid") : __("Payments received"), in_place_edit: true, data: rows,
						fields: [
							{ fieldtype: "Select", fieldname: "mode_of_payment", label: __("Mode"), options: modes.map((x) => x.name).join("\n"), in_list_view: 1, reqd: 1, columns: 3 },
							{ fieldtype: "Currency", fieldname: "amount", label: __("Amount"), in_list_view: 1, reqd: 1, columns: 2 },
							{ fieldtype: "Select", fieldname: "intended_site", label: __("Business"), options: site_opts.join("\n"), in_list_view: 1, columns: 3 },
							{ fieldtype: "Data", fieldname: "reference_no", label: __("Reference"), in_list_view: 1, columns: 2 },
						],
					},
				],
				primary_action_label: __("Record"),
				primary_action: async (v) => {
					try {
						await S.call("checkout.record_payments", { transaction, payments: JSON.stringify(v.payments || []) }, { freeze: true });
						resolve(true);
						d.hide();
						frappe.show_alert({ message: is_return ? __("Refund recorded.") : __("Payment recorded (not settled)."), indicator: "blue" });
					} catch (e) {
						/* shown by frappe */
					}
				},
			});
			const biz = (sites || []).map((s) => esc(site_label[s.site_connection])).join(", ");
			d.fields_dict.note.$wrapper.html(`<div class="spos-note">
				${__("Drawer cash modes: {0}. Other modes (UPI, card, bank) are recorded but never counted as drawer cash.", [cash.length ? cash.map(esc).join(", ") : __("none configured")])}<br>
				${__("Business is optional: choose it only when this money is for one business ({0}). Nothing is split or settled between businesses.", [biz || "—"])}
				${is_return ? "<br>" + __("Cash refunds are taken from your open counter drawer and cannot exceed the credit note total.") : ""}</div>`);
			d.onhide = () => resolve(null);
			d.show();
		});
	}

	// Full session view in a dialog, with the actions the server allows.
	async function show_session(name, on_change) {
		let view = await S.get("counters.get_session", { counter_session: name });
		const d = new frappe.ui.Dialog({ title: __("Counter Session {0}", [name]), size: "extra-large", fields: [{ fieldtype: "HTML", fieldname: "body" }] });
		const render = () => {
			d.fields_dict.body.$wrapper.html(session_html(view));
			d.fields_dict.body.$wrapper.find("[data-txn]").on("click", (e) => {
				d.hide();
				frappe.set_route("spos-transactions", $(e.currentTarget).attr("data-txn"));
			});
			const $f = d.$wrapper.find(".modal-footer");
			$f.find(".spos-dyn").remove();
			const btn = (label, cls, fn) => $(`<button class="btn btn-sm ${cls} spos-dyn">${esc(label)}</button>`).prependTo($f).on("click", fn);
			const after = async (r) => {
				if (!r) return;
				view = await S.get("counters.get_session", { counter_session: name });
				render();
				on_change && on_change(view);
			};
			if (view.can_review) btn(__("Mark Reviewed"), "btn-primary", async () => after(await review_dialog(view)));
			if (view.can_adjust) btn(__("Adjustment"), "btn-default", async () => after(await movement_dialog(view, "Adjustment")));
			if (view.can_act) {
				btn(__("Close Counter"), "btn-primary", async () => after(await close_dialog(view)));
				btn(__("Cash Out"), "btn-default", async () => after(await movement_dialog(view, "Cash Out")));
				btn(__("Cash In"), "btn-default", async () => after(await movement_dialog(view, "Cash In")));
			}
			$f.toggle(!!$f.find(".spos-dyn").length);
		};
		d.show();
		render();
		return d;
	}

	S.counter = { figures_html, session_html, open_dialog, movement_dialog, close_dialog, review_dialog, show_session, variance_html, payment_dialog };
})();
