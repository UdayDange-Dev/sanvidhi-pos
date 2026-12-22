// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Cash counter dialogs and views, shared by the POS Counter and POS Counter Management pages.
// Physical drawer tracking, and the payment dialogs for sales, dues and refunds.
// Every figure shown comes from the server: the expected cash, and how a payment is shared between businesses.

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
		const label = Math.abs(v) < 0.005 ? __("Cash Matched") : v < 0 ? __("Cash Short") : __("Cash Excess");
		return `<span class="${cls}">${m(v, currency)} · ${esc(label)}</span>`;
	}

	// ------------------------------------------------------------------ denomination counting
	// The browser shows running totals for the cashier; the server recalculates every total.

	const den_key = (r) => `${r.currency_type}:${flt(r.denomination)}`;
	const den_label = (r) => `₹${format_number(r.denomination, null, flt(r.denomination) % 1 ? 2 : 0)}`;

	function load_denominations(list) {
		return list && list.length ? Promise.resolve(list) : S.get("counters.cash_denominations");
	}

	function count_grid($wrapper, denominations, currency, on_change) {
		const rows = denominations.map((r) => ({ ...r, quantity: 0 }));
		const section = (type, title) => {
			const items = rows.filter((r) => r.currency_type === type);
			if (!items.length) return "";
			return `<div class="spos-count-section"><div class="spos-count-title">${esc(title)}</div>
				${items.map((r) => `<div class="spos-count-row" data-key="${esc(den_key(r))}">
					<div class="spos-count-den"><span class="spos-count-badge is-${type.toLowerCase()}">${esc(__(type))}</span><b>${esc(den_label(r))}</b></div>
					<div class="spos-count-qty">
						<button type="button" class="btn btn-default spos-count-step" data-step="-1" aria-label="${esc(__("Less"))}">−</button>
						<input type="text" inputmode="numeric" pattern="[0-9]*" autocomplete="off" class="form-control spos-count-input" value="0"
							aria-label="${esc(__("Quantity of {0} {1}", [den_label(r), __(type)]))}">
						<button type="button" class="btn btn-default spos-count-step" data-step="1" aria-label="${esc(__("More"))}">+</button>
					</div>
					<div class="spos-count-amount">${m(0, currency)}</div>
				</div>`).join("")}</div>`;
		};
		$wrapper.html(`<div class="spos-count">
			<div class="spos-count-grid">${section("Note", __("Notes"))}${section("Coin", __("Coins"))}</div>
			<div class="spos-count-foot">
				<button type="button" class="btn btn-default btn-sm spos-count-clear">${__("Clear")}</button>
				<div class="spos-count-total"><span>${__("Total counted")}</span><b class="spos-count-total-value">${m(0, currency)}</b></div>
			</div>
			<div class="spos-count-error spos-error-text"></div></div>`);

		const parse = (text) => (/^\d{1,6}$/.test(String(text).trim()) ? parseInt(String(text).trim(), 10) : null);
		// counted: at least one note or coin was entered. Until then 0 means "not counted yet", not an empty drawer.
		const state = { valid: true, total: 0, counted: false };
		const refresh = () => {
			let total = 0;
			let bad = [];
			rows.forEach((r) => {
				const $row = $wrapper.find(`.spos-count-row[data-key="${den_key(r)}"]`);
				const raw = $row.find(".spos-count-input").val();
				const qty = raw === "" ? 0 : parse(raw);
				$row.toggleClass("has-error", qty === null);
				if (qty === null) bad.push(den_label(r));
				r.quantity = qty || 0;
				const amount = flt(r.denomination) * r.quantity;
				total += amount;
				$row.find(".spos-count-amount").html(m(amount, currency));
				$row.toggleClass("is-filled", r.quantity > 0);
			});
			state.valid = !bad.length;
			state.total = flt(total, 2);
			state.counted = rows.some((r) => r.quantity > 0);
			$wrapper.find(".spos-count-total-value").html(m(state.total, currency));
			$wrapper.find(".spos-count-error").text(bad.length ? __("Enter whole numbers only (0 or more) for: {0}", [bad.join(", ")]) : "");
			on_change && on_change(state);
		};
		$wrapper.on("input", ".spos-count-input", refresh);
		$wrapper.on("focus", ".spos-count-input", (e) => e.currentTarget.select());
		$wrapper.on("click", ".spos-count-step", (e) => {
			const $input = $(e.currentTarget).closest(".spos-count-qty").find(".spos-count-input");
			const qty = parse($input.val()) || 0;
			$input.val(Math.max(0, qty + parseInt($(e.currentTarget).attr("data-step"), 10)));
			refresh();
		});
		$wrapper.on("click", ".spos-count-clear", () => {
			$wrapper.find(".spos-count-input").val(0);
			refresh();
		});
		refresh();
		return {
			state,
			rows: () => rows.map((r) => ({ currency_type: r.currency_type, denomination: r.denomination, quantity: r.quantity })),
			focus: () => $wrapper.find(".spos-count-input").first().trigger("focus"),
		};
	}

	function count_table(rows, currency, title) {
		if (!(rows || []).length) return "";
		const counted = rows.filter((r) => r.quantity);
		const total = rows.reduce((a, r) => a + flt(r.amount), 0);
		return `<div class="spos-count-view"><h6>${esc(title)}</h6>
			<div class="spos-table-wrap"><table class="spos-table spos-table-fixed"><colgroup><col style="width:38%"><col style="width:22%"><col style="width:40%"></colgroup>
			<thead><tr><th>${__("Denomination")}</th><th class="text-right">${__("Quantity")}</th><th class="text-right">${__("Amount")}</th></tr></thead><tbody>
			${(counted.length ? counted : []).map((r) => `<tr><td><span class="spos-count-badge is-${esc(r.currency_type.toLowerCase())}">${esc(__(r.currency_type))}</span> ${esc(den_label(r))}</td>
				<td class="text-right">${esc(r.quantity)}</td><td class="text-right">${m(r.amount, currency)}</td></tr>`).join("")}
			${counted.length ? "" : `<tr><td colspan="3" class="spos-muted">${__("No cash (all quantities zero).")}</td></tr>`}
			</tbody><tfoot><tr><th>${__("Total")}</th><th></th><th class="text-right">${m(total, currency)}</th></tr></tfoot></table></div></div>`;
	}

	function figures_html(sum, session) {
		const cur = sum.currency;
		const tile = (label, value, cls = "") => `<div class="spos-figure ${cls}"><div class="spos-figure-label">${esc(label)}</div><div class="spos-figure-value">${value}</div></div>`;
		const tiles = [
			tile(__("Opening Cash"), m(sum.opening_cash, cur)),
			tile(__("Cash Sales"), m(sum.cash_sales, cur)),
			tile(__("Cash From Dues"), m(sum.cash_dues, cur)),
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

	// Checkouts that keep the counter open, each a link to its transaction, where it can be finished or cancelled.
	function blocking_html(sum) {
		const rows = sum.blocking_checkouts || (sum.blocking_transactions || []).map((name) => ({ name }));
		if (!rows.length) return "";
		return `<div><b>${__("The counter cannot be closed while a checkout is in progress.")}</b></div>
			${rows.map((b) => `<div><a href="#" data-txn="${esc(b.name)}" style="text-decoration:underline">${esc(b.name)}</a>${b.status ? ` · ${esc(__(b.status))}` : ""}${b.last_error ? ` · ${esc(b.last_error)}` : ""}</div>`).join("")}
			<div>${__("Open it to return it to the cart or cancel it. A checkout that is Processing finishes by itself.")}</div>`;
	}

	function session_html(v) {
		const s = v.session;
		const sum = v.summary;
		const cur = sum.currency || s.currency;
		const warn = [];
		(sum.uncounted || []).forEach((u) => warn.push(__("{0} {1} on {2} ({3}) is not counted.", [m(u.amount, cur), u.is_return ? __("refund") : __("cash"), esc(u.transaction), esc(__(u.status))])));
		if (flt(sum.late_cash)) warn.push(__("{0} cash of checkouts completed after this closing is not in these figures. Record an adjustment if it is in the drawer.", [m(sum.late_cash, cur)]));
		const blocking = blocking_html(sum);
		if (blocking) warn.push(blocking);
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
				${v.payments.map((p) => `<tr class="spos-click" ${p.is_due ? `data-due="${esc(p.transaction)}"` : `data-txn="${esc(p.transaction)}"`}><td><b>${esc(p.transaction)}</b>${p.is_due ? `<div class="spos-muted">${__("Dues")}</div>` : ""}${p.is_return ? `<div class="spos-muted">${__("Refund")}</div>` : ""}</td>
					<td>${esc(p.mode_of_payment)}${p.is_cash ? "" : `<div class="spos-muted">${__("not drawer cash")}</div>`}</td>
					<td>${p.intended_site ? S.site_badge(p.intended_site, p.intended_site) : `<span class="spos-muted">${__("Not allocated")}</span>`}</td>
					<td class="text-right">${m(p.is_return ? -p.amount : p.amount, cur)}</td><td class="text-right">${S.indicator(p.status)}</td></tr>`).join("")}
				</tbody></table></div>`
			: `<div class="spos-muted">${__("No payments recorded on this counter yet.")}</div>`;
		const biz = (sum.cash_by_business || []).length
			? `<div class="spos-table-wrap"><table class="spos-table"><thead><tr><th>${__("Business")}</th><th class="text-right">${__("Cash Sales")}</th><th class="text-right">${__("From Dues")}</th><th class="text-right">${__("Cash Refunds")}</th><th class="text-right">${__("Net Cash")}</th></tr></thead><tbody>
				${sum.cash_by_business.map((b) => `<tr><td>${b.site_connection ? S.site_badge(b.site_name || b.site_connection, b.site_connection) : `<span class="spos-muted">${__("Not allocated to a business")}</span>`}</td>
					<td class="text-right">${m(b.cash_sales, cur)}</td><td class="text-right">${m(b.cash_dues, cur)}</td><td class="text-right">${m(b.cash_refunds, cur)}</td><td class="text-right">${m(b.net_cash, cur)}</td></tr>`).join("")}</tbody></table></div>
				<div class="spos-note">${__("The server shares each payment between the businesses in proportion to what they are owed. All of the cash is in this drawer, whichever business it is for; no money is moved between businesses here.")}</div>`
			: "";
		const meta = `<div class="spos-kv" style="margin-bottom:12px">
			<span>${__("POS Counter")}</span><span>${esc(v.terminal_name || s.terminal)}</span>
			<span>${__("Cashier")}</span><span>${esc(v.cashier_name || s.cashier)}</span>
			<span>${__("Status")}</span><span>${S.indicator(s.status)}${s.review_status ? " " + S.indicator(s.review_status) : ""}</span>
			<span>${__("Opened")}</span><span>${S.datetime(s.opening_datetime) || "—"}</span>
			${s.closing_datetime ? `<span>${__("Closed")}</span><span>${S.datetime(s.closing_datetime)} · ${esc(frappe.user.full_name(s.closed_by))}</span>` : ""}
			${s.opening_notes ? `<span>${__("Opening notes")}</span><span>${esc(s.opening_notes)}</span>` : ""}
			${s.variance_status ? `<span>${__("Cash result")}</span><span>${variance_html(s.variance, cur)}</span>` : ""}
			${s.closing_notes ? `<span>${__("Closing notes")}</span><span>${esc(s.closing_notes)}</span>` : ""}
			${s.reviewed_by ? `<span>${__("Reviewed")}</span><span>${esc(frappe.user.full_name(s.reviewed_by))} · ${S.datetime(s.reviewed_on)}</span>` : ""}
			${s.review_notes ? `<span>${__("Review notes")}</span><span>${esc(s.review_notes)}</span>` : ""}
		</div>`;
		const counts = (v.opening_denominations || []).length || (v.closing_denominations || []).length
			? `<div class="spos-count-views">${count_table(v.opening_denominations, cur, __("Opening Count"))}${count_table(v.closing_denominations, cur, __("Closing Count"))}</div>`
			: "";
		return `${meta}${figures_html(sum, s)}${counts}
			${warn.length ? `<div class="alert alert-warning" style="margin-top:10px">${warn.map((w) => `<div>${w}</div>`).join("")}</div>` : ""}
			<h6 style="margin-top:16px">${__("Cash Movements")}</h6>${moves}
			<h6 style="margin-top:16px">${__("Payments on this Counter")}</h6>${pays}
			${biz ? `<h6 style="margin-top:16px">${__("Cash by Business")}</h6>${biz}` : ""}`;
	}

	async function open_dialog(terminal, terminal_name, currency, denominations) {
		const list = await load_denominations(denominations);
		return new Promise((resolve) => {
			let grid;
			const d = new frappe.ui.Dialog({
				title: __("Open Counter · {0}", [terminal_name || terminal]),
				size: "large",
				fields: [
					{ fieldtype: "HTML", fieldname: "info" },
					{ fieldtype: "HTML", fieldname: "count" },
					{ fieldtype: "Small Text", fieldname: "opening_notes", label: __("Opening Notes") },
				],
				primary_action_label: __("Open Counter"),
				primary_action: (v) => {
					if (!grid.state.valid) return frappe.msgprint(__("Correct the quantities first. Only whole numbers (0 or more) are accepted."));
					frappe.confirm(__("Open {0} with opening cash {1}?", [esc(terminal_name || terminal), m(grid.state.total, currency)]), async () => {
						try {
							const r = await S.call("counters.open_counter", {
								terminal, denominations: grid.rows(), opening_cash: grid.state.total, opening_notes: v.opening_notes,
							}, { freeze: true });
							resolve(r);
							d.hide();
							frappe.show_alert({ message: __("Counter opened with {0}.", [m(r.summary.opening_cash, currency)]), indicator: "green" });
						} catch (e) {
							/* the server message is already shown */
						}
					});
				},
			});
			d.fields_dict.info.$wrapper.html(`<div class="spos-note">${__("Count every note and coin in the drawer. The total becomes the opening cash. Cashier: {0}.", [esc(frappe.session.user_fullname)])}</div>`);
			grid = count_grid(d.fields_dict.count.$wrapper, list, currency, (st) => d.get_primary_btn().prop("disabled", !st.valid));
			d.$wrapper.addClass("spos-count-dialog");
			d.onhide = () => resolve(null);
			d.show();
			setTimeout(() => grid.focus(), 300);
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

	function closing_summary_html(sum, counted, currency) {
		const row = (label, value, cls = "") => `<tr class="${cls}"><td>${esc(label)}</td><td class="text-right">${value}</td></tr>`;
		const variance = counted === null ? null : flt(counted - flt(sum.expected_cash), 2);
		return `<div class="spos-table-wrap"><table class="spos-table spos-close-summary"><thead><tr><th>${__("Description")}</th><th class="text-right">${__("Amount")}</th></tr></thead><tbody>
			${row(__("Opening Cash"), m(sum.opening_cash, currency))}
			${row(__("Cash Sales"), "+ " + m(sum.cash_sales, currency))}
			${flt(sum.cash_dues) ? row(__("Cash From Dues"), "+ " + m(sum.cash_dues, currency)) : ""}
			${row(__("Cash In"), "+ " + m(sum.cash_in, currency))}
			${row(__("Cash Out"), "− " + m(sum.cash_out, currency))}
			${row(__("Cash Refunds"), "− " + m(sum.cash_refunds, currency))}
			${flt(sum.adjustments) ? row(__("Manager Adjustments"), m(sum.adjustments, currency)) : ""}
			${row(__("Expected Cash"), `<b>${m(sum.expected_cash, currency)}</b>`, "is-total")}
			${row(__("Actual Counted Cash"), counted === null ? `<span class="spos-muted">${__("Not counted yet")}</span>` : `<b>${m(counted, currency)}</b>`, "is-total")}
			${row(__("Difference"), variance === null ? "—" : variance_html(variance, currency), "is-total")}
			</tbody></table></div>
			<div class="spos-note">${__("Non-cash payments (UPI, card, bank…) of {0} are not drawer cash and are not part of the expected cash.", [m(sum.non_cash_total, currency)])}</div>`;
	}

	async function close_dialog(view) {
		const name = view.session.name;
		const load = () => S.get("counters.get_session", { counter_session: name });
		let list;
		try {
			// The page may have been open for hours: start from the figures of this moment.
			view = await load();
			list = await load_denominations(view.denominations);
		} catch (e) {
			return null; // shown by frappe
		}
		if (view.session.status !== "Open") {
			frappe.msgprint(__("Counter session {0} is already closed.", [esc(name)]));
			return view;
		}
		const cur = view.summary.currency || view.session.currency;
		return new Promise((resolve) => {
			let grid;
			const d = new frappe.ui.Dialog({
				title: __("Close Counter · {0}", [name]),
				size: "extra-large",
				fields: [
					{ fieldtype: "HTML", fieldname: "warn" },
					{ fieldtype: "HTML", fieldname: "count" },
					{ fieldtype: "Column Break" },
					{ fieldtype: "HTML", fieldname: "summary" },
					{ fieldtype: "Small Text", fieldname: "closing_notes", label: __("Closing Notes"), description: __("Required when the counted cash differs from the expected cash.") },
				],
				primary_action_label: __("Close Counter"),
				primary_action: (v) => {
					const st = grid.state;
					if (is_blocked()) return;
					if (!st.valid) return frappe.msgprint(__("Correct the quantities first. Only whole numbers (0 or more) are accepted."));
					const variance = flt(st.total - flt(view.summary.expected_cash), 2);
					const differs = Math.abs(variance) >= 0.005;
					if (differs && !(v.closing_notes || "").trim()) {
						return frappe.msgprint(st.counted
							? __("The counted cash differs from the expected cash ({0}). Add a closing note explaining the difference.", [variance_html(variance, cur)])
							: __("The drawer has not been counted yet. Enter how many of each note and coin it holds. If it really is empty, say why in Closing Notes."));
					}
					const ask = st.counted
						? __("Close the counter with counted cash {0}?", [m(st.total, cur)])
						: __("No note or coin was entered. Close the counter as an empty drawer ({0})?", [m(0, cur)]);
					frappe.confirm(differs ? `${ask}<br>${__("Recorded difference: {0}", [variance_html(variance, cur)])}` : ask, async () => {
						try {
							const r = await S.call("counters.close_counter", {
								counter_session: name, denominations: grid.rows(), counted_cash: st.total, expected_cash: view.summary.expected_cash, closing_notes: v.closing_notes,
							}, { freeze: true });
							resolve(r);
							d.hide();
							frappe.show_alert({ message: __("Counter closed: {0}.", [__(r.session.variance_status)]), indicator: r.session.variance_status === "Cash Matched" ? "green" : "orange" });
						} catch (e) {
							recheck(); // refused (already shown): show what changed, keep the count
						}
					});
				},
			});
			const is_blocked = () => (view.summary.blocking_transactions || []).length > 0;
			const render_warn = () => {
				const blocking = blocking_html(view.summary);
				d.fields_dict.warn.$wrapper.html(`${blocking
					? `<div class="alert alert-warning">${blocking}<button type="button" class="btn btn-default btn-xs spos-recheck" style="margin-top:8px">${__("Check again")}</button></div>` : ""}
					<div class="spos-note">${__("Count every note and coin now in the drawer. Do not include UPI, card or other digital payments.")}</div>`);
			};
			const update = (st) => {
				d.get_primary_btn().prop("disabled", !st.valid || is_blocked());
				d.fields_dict.summary.$wrapper.html(closing_summary_html(view.summary, st.valid && st.counted ? st.total : null, cur));
			};
			const recheck = async () => {
				try {
					view = await load();
				} catch (e) {
					return; // shown by frappe
				}
				if (view.session.status !== "Open") {
					resolve(view);
					return d.hide();
				}
				render_warn();
				update(grid.state);
			};
			d.fields_dict.warn.$wrapper.on("click", ".spos-recheck", recheck);
			d.fields_dict.warn.$wrapper.on("click", "[data-txn]", (e) => {
				e.preventDefault();
				const txn = $(e.currentTarget).attr("data-txn");
				$(".modal.show").modal("hide"); // also the session view this dialog may have been opened from
				frappe.set_route("spos-transactions", txn);
			});
			render_warn();
			grid = count_grid(d.fields_dict.count.$wrapper, list, cur, update);
			d.$wrapper.addClass("spos-count-dialog");
			d.onhide = () => resolve(null);
			d.show();
			setTimeout(() => grid.focus(), 300);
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

	// ------------------------------------------------------------------ payments: shared parts

	async function load_methods() {
		const methods = await S.get("counters.payment_modes");
		if (!methods.length) frappe.msgprint(__("No payment method is enabled. An administrator can enable them under POS Settings."));
		return methods;
	}

	const pay_status = (is_return) => [["Recorded", is_return ? __("Paid out") : __("Received")], ["Pending", __("Pending")], ["Failed", __("Failed")]];

	function pay_row_html(r, methods, is_return, with_status = true) {
		const method = methods.find((x) => x.name === r.mode) || {};
		return `<div class="spos-pay-row ${r.status === "Failed" ? "is-failed" : ""} ${with_status ? "" : "no-status"}" data-id="${r.id}">
			<select class="form-control" data-f="mode" aria-label="${esc(__("Payment method"))}">${r.mode ? "" : `<option value="">${esc(r.old_mode || __("Choose…"))}</option>`}
				${methods.map((x) => `<option value="${esc(x.name)}" ${x.name === r.mode ? "selected" : ""}>${esc(__(x.name))}</option>`).join("")}</select>
			<input class="form-control text-right" type="number" inputmode="decimal" min="0" step="0.01" data-f="amount" value="${esc(r.amount)}" aria-label="${esc(__("Amount"))}">
			<input class="form-control" type="text" data-f="ref" maxlength="140" value="${esc(r.ref)}" aria-label="${esc(__("Transaction ID"))}"
				placeholder="${esc(method.is_cash ? __("Reference") : method.require_reference ? __("Transaction ID") : __("Transaction ID (optional)"))}">
			${with_status ? `<select class="form-control" data-f="status" aria-label="${esc(__("Status"))}">${pay_status(is_return).map(([v, l]) => `<option value="${v}" ${v === r.status ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>` : ""}
			<button type="button" class="btn btn-default spos-pay-remove" aria-label="${esc(__("Remove payment"))}">×</button></div>`;
	}

	// What can be said about the entered rows without the server.
	function pay_problem(rows, methods) {
		for (const r of rows) {
			const method = methods.find((x) => x.name === r.mode) || {};
			if (!r.mode) return __("Choose a payment method for {0}.", [esc(r.old_mode)]);
			if (!(flt(r.amount) > 0)) return __("Every payment needs an amount greater than zero.");
			if (r.status === "Recorded" && method.require_reference && !r.ref.trim()) return __("Enter the transaction ID of the {0} payment.", [esc(r.mode)]);
		}
		return "";
	}

	const pay_payload = (rows) => JSON.stringify(rows.map((r) => ({ mode_of_payment: r.mode, amount: flt(r.amount, 3), reference_no: r.ref.trim(), status: r.status, ...(r.site ? { intended_site: r.site } : {}) })));

	function pay_row_events($w, rows, { on_type, on_render }) {
		const of = (e) => rows.find((r) => r.id === cint($(e.currentTarget).closest(".spos-pay-row").attr("data-id")));
		$w.on("input change", ".spos-pay-row [data-f]", (e) => {
			const r = of(e);
			const f = $(e.currentTarget).attr("data-f");
			if (String(r[f]) === e.currentTarget.value) return;
			r[f] = e.currentTarget.value;
			if (f === "mode" || f === "status") on_render(); // placeholder and style depend on them
			else on_type();
		});
		$w.on("click", ".spos-pay-remove", (e) => {
			rows.splice(rows.indexOf(of(e)), 1);
			on_render();
		});
	}

	async function reference_ok(method, args) {
		const used = await S.get(method, args);
		if (!used.length) return true;
		return new Promise((done) => frappe.confirm(
			`${__("This transaction ID was already recorded:")}<br>${used.map((u) => `${esc(u.mode_of_payment)} ${esc(u.reference_no)}${u.transaction ? " · " + esc(u.transaction) : ""}`).join("<br>")}<br>${__("Use it again?")}`,
			() => done(true), () => done(false)));
	}

	// How the server shares a payment: one row per business (and per invoice, for dues), with a total row.
	function allocation_html(q) {
		const cur = q.currency;
		const rows = [];
		const line = (label, amount, got, left, cls) => rows.push({ cls, cells: [label, m(amount, cur), m(got, cur), m(left, cur)] });
		q.businesses.forEach((b) => {
			line(S.site_badge(b.site_name, b.site_connection), b.amount, b.allocated, b.remaining, "");
			const invoices = b.invoices || [];
			if (invoices.length > 1 || (invoices.length && q.show_invoices)) {
				invoices.forEach((i) => line(`<span class="spos-alloc-invoice">${esc(i.invoice)}${i.posting_date ? ` <span class="spos-muted">${esc(frappe.datetime.str_to_user(i.posting_date))}</span>` : ""}</span>`, i.due, i.allocated, i.remaining, "is-invoice"));
			}
		});
		line(`<b>${__("Total")}</b>`, q.total, flt(q.collected) - flt(q.excess), q.remaining_due, "is-total");
		return excluded_html(q.excluded) + S.table({
			cols: [{ label: __("Business") }, { label: q.amount_label || __("Invoice"), cls: "text-right" }, { label: __("Collected"), cls: "text-right" }, { label: __("Remaining due"), cls: "text-right" }],
			cls: "spos-alloc", row_attr: (i) => `class="${rows[i].cls}"`, rows: rows.map((r) => r.cells),
		});
	}

	// What a manager left out of a collection, with the reason. Rows of the preview and of a saved collection.
	function excluded_html(rows) {
		if (!rows || !rows.length) return "";
		return `<div class="alert alert-warning spos-excluded"><b>${__("Left out of this collection")}</b>${rows.map((x) => {
			const known = x.known != null ? x.known : x.outstanding_known;
			return `<div>${S.site_badge(x.site_name, x.site_connection)} ${esc(x.invoice || x.remote_invoice || __("whole business"))} · ${known ? __("{0} open", [m(x.outstanding, x.currency)]) : __("amount not known")}
				<div class="spos-muted">${esc(x.reason)}${x.excluded_by ? ` · ${esc(x.excluded_by)}` : ""}</div></div>`;
		}).join("")}</div>`;
	}

	// What a customer pays, as entered at the counter, for a sale or for dues. The server shows how it is shared
	// between the businesses; the browser never calculates that. Resolves with what `submit` returned, or null.
	//   quote(rows): the server's allocation {currency, total, collected, excess, remaining_due, pending, businesses}
	//   submit(rows, due): sends it; throw to keep the dialog open    save(rows): optional, keeps it for later
	async function tender_dialog({ title, existing, total, currency, quote, submit, submit_label, save, allow_due = true, due_text, check_references, with_status = true, intro = "" }) {
		const methods = await load_methods();
		if (!methods.length) return null;
		let seq = 0;
		const row = (v = {}) => ({ id: ++seq, mode: methods[0].name, amount: 0, ref: "", status: "Recorded", ...v });
		const rows = (existing || []).map((p) => row({ mode: (methods.find((x) => x.name === p.mode_of_payment) || {}).name || "", old_mode: p.mode_of_payment,
			amount: flt(p.amount), ref: p.reference_no || "", status: p.status || "Recorded" }));
		if (!rows.length) rows.push(row({ amount: flt(total, 2) }));
		let shown = null; // the allocation on screen
		let shown_for = null; // and the entries it belongs to
		let request = 0;
		let due_confirmed = null; // the amount the cashier accepted as due
		let failed = "";

		const problem = () => {
			const p = pay_problem(rows, methods);
			if (p) return p;
			if (failed) return failed;
			if (!shown || shown_for !== pay_payload(rows)) return "…";
			if (flt(shown.excess) > 0) return __("{0} more than the total. Give it back as change and enter only what is kept.", [m(shown.excess, currency)]);
			if (flt(shown.pending) > 0) return __("A payment is still pending. Mark it received or failed.");
			if (shown.needs_customer) return __("Select a customer before leaving an amount due. A walk-in sale must be paid in full.");
			if (!allow_due && !flt(shown.collected)) return __("Enter what the customer paid.");
			if (allow_due && flt(shown.remaining_due) > 0 && due_confirmed !== flt(shown.remaining_due, 3)) return __("Confirm the remaining due.");
			return "";
		};

		return new Promise((resolve) => {
			const d = new frappe.ui.Dialog({
				title, size: "large",
				fields: [{ fieldtype: "HTML", fieldname: "body" }],
				primary_action_label: submit_label,
				primary_action: async () => {
					if (problem()) return;
					const payload = pay_payload(rows);
					const due = flt(shown.remaining_due, 3);
					const $btn = d.get_primary_btn().prop("disabled", true);
					try {
						if (check_references && !(await reference_ok(check_references.method, { ...check_references.args, payments: payload }))) return;
						const r = await submit(payload, due);
						resolve(r === undefined ? true : r);
						d.hide();
					} catch (e) {
						/* shown by frappe */
					} finally {
						$btn.prop("disabled", !!problem());
					}
				},
			});
			if (save) {
				d.set_secondary_action_label(__("Save for later"));
				d.set_secondary_action(async () => {
					try {
						await save(pay_payload(rows));
						frappe.show_alert({ message: __("Payments saved. The sale is not confirmed yet."), indicator: "blue" });
						d.hide();
					} catch (e) {
						/* shown by frappe */
					}
				});
			}
			const $w = d.fields_dict.body.$wrapper;
			$w.html(`${intro}<div class="spos-pay-head"><span>${__("Total to pay")}</span><b>${m(total, currency)}</b></div>
				<h6>${__("What the customer pays")}</h6>
				<div class="spos-pay-rows"></div>
				<div class="spos-pay-tools"><button type="button" class="btn btn-default btn-sm spos-pay-add">${__("Add payment")}</button></div>
				<h6>${__("How it is shared")}</h6>
				<div class="spos-pay-alloc" aria-live="polite"></div>
				<div class="spos-pay-due"></div>
				<div class="spos-pay-problem spos-error-text" aria-live="polite"></div>
				<div class="spos-note">${__("Shared in proportion to what each business is owed. Only Cash goes into your counter drawer; an amount left due is not a payment.")}</div>`);

			const refresh = () => {
				const p = problem();
				const stale = p === "…";
				$w.find(".spos-pay-alloc").toggleClass("is-stale", stale);
				$w.find(".spos-pay-problem").html(stale ? "" : p);
				d.get_primary_btn().prop("disabled", !!p);
			};
			const render_quote = () => {
				$w.find(".spos-pay-alloc").html(allocation_html(shown));
				const due = flt(shown.remaining_due, 3);
				if (due_confirmed !== due) due_confirmed = null;
				$w.find(".spos-pay-due").html(allow_due && due > 0 && !shown.needs_customer && !flt(shown.excess)
					? `<label class="spos-pay-confirm"><input type="checkbox" ${due_confirmed === due ? "checked" : ""}> <span>${due_text ? due_text(m(due, currency)) : __("{0} stays due.", [m(due, currency)])}</span></label>` : "");
			};
			const ask = async () => {
				const payload = pay_payload(rows);
				const mine = ++request;
				try {
					const q = await quote(payload);
					if (mine !== request) return; // a newer entry is being calculated
					shown = q;
					shown_for = payload;
					failed = "";
					render_quote();
				} catch (e) {
					if (mine !== request) return;
					failed = __("The allocation could not be calculated.");
				}
				refresh();
			};
			const ask_soon = frappe.utils.debounce(ask, 250);
			const changed = (now) => {
				failed = "";
				refresh();
				if (!pay_problem(rows, methods)) (now ? ask : ask_soon)();
			};
			const render = () => {
				$w.find(".spos-pay-rows").html(rows.map((r) => pay_row_html(r, methods, false, with_status)).join("") || `<div class="spos-muted">${__("No payment now.")}</div>`);
				changed(true);
			};
			pay_row_events($w, rows, { on_type: () => changed(false), on_render: render });
			$w.on("click", ".spos-pay-add", () => {
				const entered = rows.filter((r) => r.status !== "Failed").reduce((a, r) => a + flt(r.amount), 0);
				rows.push(row({ amount: Math.max(flt(flt(total) - entered, 2), 0) }));
				render();
			});
			$w.on("change", ".spos-pay-confirm input", (e) => {
				due_confirmed = e.currentTarget.checked ? flt(shown.remaining_due, 3) : null;
				refresh();
			});
			d.$wrapper.addClass("spos-pay-dialog");
			d.onhide = () => {
				request++;
				resolve(null);
			};
			d.show();
			render();
		});
	}

	// Refunds of a return: each business pays back its own money, at most what it received and no longer needs.
	//   due: [{site_connection, site_name, amount (refundable), credit, currency}]   existing: saved refunds
	async function refund_dialog({ transaction, due, existing, submit }) {
		const methods = await load_methods();
		if (!methods.length) return null;
		let seq = 0;
		const row = (site, v = {}) => ({ id: ++seq, site, mode: methods[0].name, amount: 0, ref: "", status: "Recorded", ...v });
		const rows = (existing || []).filter((p) => due.some((x) => x.site_connection === p.intended_site)).map((p) => row(p.intended_site, {
			mode: (methods.find((x) => x.name === p.mode_of_payment) || {}).name || "", old_mode: p.mode_of_payment, amount: flt(p.amount), ref: p.reference_no || "", status: p.status || "Recorded" }));
		if (!rows.length) due.filter((x) => flt(x.amount) > 0).forEach((x) => rows.push(row(x.site_connection, { amount: flt(x.amount, 2) })));
		const paid = (site) => flt(rows.filter((r) => r.site === site && r.status === "Recorded").reduce((a, r) => a + flt(r.amount), 0), 2);
		const problem = () => {
			const p = pay_problem(rows, methods);
			if (p) return p;
			if (!rows.length) return __("Nothing to refund.");
			if (rows.some((r) => r.status === "Pending")) return __("A payment is still pending. Mark it received or failed.");
			const over = due.find((x) => paid(x.site_connection) > flt(x.amount) + 0.004);
			return over ? __("{0}: {1} too much.", [esc(over.site_name), m(paid(over.site_connection) - flt(over.amount), over.currency)]) : "";
		};
		return new Promise((resolve) => {
			const d = new frappe.ui.Dialog({
				title: __("Refund · {0}", [transaction]), size: "large",
				fields: [{ fieldtype: "HTML", fieldname: "body" }],
				primary_action_label: __("Record refund"),
				primary_action: async () => {
					if (problem()) return;
					const $btn = d.get_primary_btn().prop("disabled", true);
					try {
						if (!(await reference_ok("checkout.duplicate_references", { transaction, payments: pay_payload(rows) }))) return;
						resolve((await submit(pay_payload(rows))) || true);
						d.hide();
					} catch (e) {
						/* shown by frappe */
					} finally {
						$btn.prop("disabled", !!problem());
					}
				},
			});
			const $w = d.fields_dict.body.$wrapper;
			const refresh = () => {
				due.forEach((x) => {
					const left = flt(flt(x.amount) - paid(x.site_connection), 2);
					$w.find(`[data-left="${x.site_connection}"]`).html(left < -0.004 ? `<span class="spos-variance-neg">${__("{0} too much", [m(-left, x.currency)])}</span>` : __("{0} left", [m(left, x.currency)]));
				});
				const p = problem();
				$w.find(".spos-pay-problem").html(p);
				d.get_primary_btn().prop("disabled", !!p);
			};
			const render = () => {
				$w.html(`${due.map((x) => `<div class="spos-preview-site"><div class="spos-preview-head"><div>${S.site_badge(x.site_name, x.site_connection)}
						<div class="spos-muted">${__("Credit note {0}", [m(x.credit, x.currency)])}</div></div>
						<div class="text-right"><span class="spos-muted">${__("Can be refunded")}</span> <b>${m(x.amount, x.currency)}</b><div class="spos-muted" data-left="${esc(x.site_connection)}"></div></div></div>
					${rows.filter((r) => r.site === x.site_connection).map((r) => pay_row_html(r, methods, true)).join("")}
					${flt(x.amount) > 0 ? `<button type="button" class="btn btn-default btn-xs spos-pay-add" data-site="${esc(x.site_connection)}">${__("Add refund")}</button>`
						: `<div class="spos-note">${__("The credit note lowered what the customer owes. No money is paid back.")}</div>`}</div>`).join("")}
					<div class="spos-pay-problem spos-error-text" aria-live="polite"></div>
					<div class="spos-note">${__("Only money that was received and is no longer owed can be paid back. Only cash refunds are taken from your open counter drawer.")}</div>`);
				refresh();
			};
			pay_row_events($w, rows, { on_type: refresh, on_render: render });
			$w.on("click", ".spos-pay-add", (e) => {
				const x = due.find((y) => y.site_connection === $(e.currentTarget).attr("data-site"));
				rows.push(row(x.site_connection, { amount: Math.max(flt(flt(x.amount) - paid(x.site_connection), 2), 0) }));
				render();
			});
			d.$wrapper.addClass("spos-pay-dialog");
			d.onhide = () => resolve(null);
			d.show();
			render();
		});
	}

	// Recorded payments with their Payment Entry, used by the transaction, the due collection and the recovery page.
	const PARENT = { sale: "Sanvidhi POS Transaction", due: "Sanvidhi Due Collection" };

	function payments_html(payments, { currency, names = {}, sign = 1, can_manage = false, can_settle = false }) {
		if (!payments.length) return `<div class="spos-muted">${__("No payment recorded.")}</div>`;
		const rows = [...payments].sort((a, b) => (a.status === "Reversed") - (b.status === "Reversed"));
		return S.table({
			cols: [{ label: __("Method") }, { label: __("Business / invoice") }, { label: __("Amount"), cls: "text-right" }, { label: __("Status") }],
			row_attr: (i) => `class="${rows[i].status === "Reversed" ? "is-reversed" : ""}"`,
			rows: rows.map((p) => {
				const counted = !["Reversed", "Pending", "Failed"].includes(p.status);
				const posting = p.remote_payment_entry ? `${S.indicator(p.posting_status === "Posting" ? "Posted" : p.posting_status)} <span class="spos-muted">${esc(p.remote_payment_entry)}</span>${
						p.posting_verified_on ? `<div class="spos-muted">${__("Verified on the business · {0} still due there", [m(p.remote_outstanding_after, currency)])}</div>` : ""}`
					: p.posting_due || p.posting_status !== "Not Posted" ? S.indicator(p.posting_status) : counted ? `<span class="spos-muted">${__("Not posted to ERPNext")}</span>` : "";
				const actions = [];
				if (can_settle && p.status === "Recorded") actions.push(`<button type="button" class="btn btn-default btn-xs spos-settle" data-payment="${esc(p.name)}">${__("Mark as settled")}</button>`);
				if (can_manage && counted) actions.push(posting_actions(p));
				return [
					`${esc(p.mode_of_payment)}<div class="spos-muted">${esc([p.is_cash ? __("Drawer cash") : "", p.reference_no, p.counter_session].filter(Boolean).join(" · ")) || __("Not drawer cash")}</div>`,
					p.intended_site ? `${S.site_badge(names[p.intended_site] || p.intended_site, p.intended_site)}<div class="spos-muted">${esc(p.remote_invoice || (counted ? __("Waiting for the invoice") : ""))}</div>` : `<span class="spos-muted">${__("Not allocated")}</span>`,
					`${m(sign * p.amount, currency)}${p.outstanding_before != null && counted && p.allocation_method ? `<div class="spos-muted">${__("{0} → {1} due", [`<span class="spos-nowrap">${m(p.outstanding_before, currency)}</span>`, `<span class="spos-nowrap">${m(p.outstanding_after, currency)}</span>`])}</div>` : ""}`,
					`${S.indicator(p.status)}${p.settled_on ? `<div class="spos-muted">${esc(frappe.datetime.str_to_user(p.settled_on))} · ${esc(p.settlement_reference || "")}</div>` : ""}
						<div>${posting}</div>${p.posting_error ? `<div class="spos-error-text">${esc(p.posting_error)}</div>` : ""}<div class="spos-pay-actions">${actions.join("")}</div>`,
				];
			}),
		});
	}

	function posting_actions(p) {
		const open = ["Not Posted", "Failed", "Outcome Unknown"].includes(p.posting_status);
		return [
			open && p.posting_due ? `<button type="button" class="btn btn-default btn-xs spos-post-retry" data-payment="${esc(p.name)}">${__("Post again")}</button>` : "",
			// a mismatched entry is only read and checked again; a new one is made only after it was cancelled on the business
			p.posting_status === "Verification Failed" ? `<button type="button" class="btn btn-default btn-xs spos-post-retry" data-payment="${esc(p.name)}">${__("Check again")}</button>` : "",
			open ? `<button type="button" class="btn btn-default btn-xs spos-post-link" data-payment="${esc(p.name)}">${__("Link Payment Entry")}</button>` : "",
			p.intended_site && p.remote_invoice ? `<button type="button" class="btn btn-default btn-xs spos-review-payments" data-site="${esc(p.intended_site)}" data-invoice="${esc(p.remote_invoice)}">${__("Review payments")}</button>` : "",
		].join("");
	}

	// Compare the POS payments of one invoice with the entries on its business site. A manager links an entry, states that
	// it is other money, or undoes a link; the server verifies each on the site. Calls on_change once if anything changed.
	async function review_payments(site, invoice, on_change) {
		let r;
		try {
			r = await S.call("dues.review_payments", { site_connection: site, invoice }, { freeze: true, freeze_message: __("Reading the payments from the business site…") });
		} catch (e) {
			return; // shown by frappe
		}
		let changed = false;
		const d = new frappe.ui.Dialog({ title: __("Review payments · {0}", [r.invoice]), size: "extra-large", fields: [{ fieldtype: "HTML", fieldname: "body" }] });
		const $w = d.fields_dict.body.$wrapper;
		const cur = () => r.currency;
		const open = (p) => p.posting_status !== "Posted" && p.posting_status !== "Posting";
		const ask = (title, info, label, fields, method, args) => {
			const q = new frappe.ui.Dialog({
				title, fields: [{ fieldtype: "HTML", fieldname: "info" }, ...fields, { fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1, description: __("How do you know? This is kept with your name.") }],
				primary_action_label: label,
				primary_action: async (v) => {
					try {
						const out = await S.call(method, args(v), { freeze: true });
						changed = true;
						q.hide();
						if (out.review) {
							r = out.review;
							render();
						} else {
							frappe.show_alert({ message: __("Saved. The site could not be read again."), indicator: "orange" });
							d.hide();
						}
					} catch (e) {
						/* shown by frappe */
					}
				},
			});
			q.fields_dict.info.$wrapper.html(info);
			q.show();
		};
		const signs = (c) => c.signs.map((s) => {
			const p = r.payments.find((x) => x.payment === s.payment) || {};
			const same = [s.key && __("POS key (this is the payment)"), s.source && __("POS number"), s.reference && __("reference"), s.amount && __("amount"), s.method && __("method"), s.date && __("date")].filter(Boolean);
			return `<div class="spos-muted">${esc(p.parent)} ${m(p.amount, cur())}: ${same.length ? __("same {0}", [same.join(", ")]) : __("nothing in common")}</div>`;
		}).join("");
		const render = () => {
			const row = (label, value) => `<div><span>${label}</span><span>${value}</span></div>`;
			$w.html(`<div class="spos-stack">
				<div class="alert ${r.required ? "alert-warning" : "alert-success"}">${r.required ? `<b>${__("Reconciliation required.")}</b> ${esc(r.problem)} ${__("Until this is decided, nothing is collected or posted for this invoice.")}` : __("The payments of this invoice are identified.")}</div>
				<div class="spos-kv-list">
					${row(__("Business"), S.site_badge(r.site_name, r.site_connection))}
					${row(__("Invoice total"), m(r.total, cur()))}
					${row(__("Outstanding on the site"), `<b>${m(r.site_outstanding, cur())}</b>`)}
					${row(__("Received at the POS, not posted"), m(r.unposted, cur()))}
					${flt(r.refund_unposted) ? row(__("Refunded at the POS, not posted"), m(r.refund_unposted, cur())) : ""}
					${row(__("On the site, not identified"), m(flt(r.unexplained) + flt(r.open_refund), cur()))}
					${row(__("Due"), r.required ? __("not known") : `<b>${m(r.due, cur())}</b>`)}
				</div>
				<div><h6>${__("Payments at the POS")}</h6>${r.payments.length ? S.table({
					cols: [{ label: __("Sale or collection") }, { label: __("Method") }, { label: __("Amount"), cls: "text-right" }, { label: __("Payment Entry") }, { label: "", cls: "text-right spos-actions-cell" }],
					rows: r.payments.map((p, i) => [`<b>${esc(p.parent)}</b><div class="spos-muted">${S.datetime(p.recorded_on)}</div>`, `${esc(p.mode_of_payment)}<div class="spos-muted">${esc(p.reference_no || "")}</div>`,
						`${p.refund ? "−" : ""}${m(p.amount, cur())}`, `${S.indicator(p.posting_status)} <span class="spos-muted">${esc(p.remote_payment_entry || "")}</span>${p.missing ? `<div class="spos-error-text">${__("No longer pays this invoice on the site")}</div>` : ""}`,
						p.posting_status === "Posted" ? `<button type="button" class="btn btn-default btn-xs spos-release" data-i="${i}">${__("Undo link")}</button>` : ""]),
				}) : `<div class="spos-muted">${__("None.")}</div>`}</div>
				<div><h6>${__("Payment Entries on the site that nobody has identified")}</h6>${r.candidates.length ? S.table({
					cols: [{ label: __("Payment Entry") }, { label: __("Date / method") }, { label: __("Amount"), cls: "text-right" }, { label: __("In common with the POS") }, { label: "", cls: "text-right spos-actions-cell" }],
					rows: r.candidates.map((c, i) => [`<b>${esc(c.voucher)}</b><div class="spos-muted">${esc(c.document)}</div>`, `${esc(frappe.datetime.str_to_user(c.posting_date))}<div class="spos-muted">${esc([c.mode_of_payment, c.reference_no].filter(Boolean).join(" · "))}</div>`,
						m(c.left, cur()), signs(c) || `<span class="spos-muted">—</span>`,
						`<div class="spos-pay-actions">${r.payments.some((p) => open(p) && p.document === c.document) ? `<button type="button" class="btn btn-default btn-xs spos-same" data-i="${i}">${__("It is this payment")}</button>` : ""}
							<button type="button" class="btn btn-default btn-xs spos-separate" data-i="${i}">${__("It is other money")}</button></div>`]),
				}) + `<div class="spos-note">${__("The same amount, date or method does not prove that it is the same money. Check the receipt, the bank or the customer.")}</div>` : `<div class="spos-muted">${__("None.")}</div>`}</div>
				${flt(r.not_an_entry) ? `<div><h6>${__("Other difference")}</h6><div>${__("{0} was paid without a Payment Entry, for example by a Journal Entry.", [m(r.not_an_entry, cur())])}
					<button type="button" class="btn btn-default btn-xs spos-journal">${__("Name the Journal Entry")}</button></div></div>` : ""}
				${r.decisions.length ? `<div><h6>${__("Decisions")}</h6>${S.table({
					cols: [{ label: __("Decision") }, { label: __("Voucher") }, { label: __("Amount"), cls: "text-right" }, { label: __("Reason") }, { label: __("By") }],
					rows: r.decisions.map((x) => [esc(__(x.action)), `${esc(x.voucher || "—")}<div class="spos-muted">${esc(x.payment_parent || "")}</div>`, m(x.amount, cur()), esc(x.reason), `${esc(frappe.user.full_name(x.decided_by))}<div class="spos-muted">${S.datetime(x.decided_on)}</div>`]),
				})}</div>` : ""}
				<div class="spos-note">${__("Nothing is changed on the business site. A wrong entry is corrected there, in ERPNext.")}</div></div>`);
		};
		const base = { site_connection: r.site_connection, invoice: r.invoice };
		const at = (list, e) => list[cint($(e.currentTarget).attr("data-i"))];
		$w.on("click", ".spos-same", (e) => {
			const c = at(r.candidates, e);
			const options = r.payments.filter((p) => open(p) && p.document === c.document);
			const key = c.signs.find((s) => s.key);
			ask(__("Link {0}", [c.voucher]), `<div class="spos-note">${__("The POS payment was entered in ERPNext as this Payment Entry. It is counted once.")}</div>`, __("Check and link"),
				[{ fieldtype: "Select", fieldname: "payment", label: __("POS payment"), reqd: 1, default: key ? key.payment : options.length === 1 ? options[0].payment : "",
					options: options.map((p) => ({ value: p.payment, label: `${p.parent} · ${p.mode_of_payment} · ${format_currency(p.amount, cur())}` })) }],
				"dues.link_payment_entry", (v) => {
					const p = options.find((x) => x.payment === v.payment);
					return { parenttype: p.parenttype, parent: p.parent, payment: p.payment, payment_entry: c.voucher, reason: v.reason };
				});
		});
		$w.on("click", ".spos-separate", (e) => {
			const c = at(r.candidates, e);
			ask(__("{0} is other money", [c.voucher]), `<div class="spos-note">${__("{0} was paid in addition to what the POS received. Both lower what the customer owes.", [m(c.left, cur())])}</div>`, __("Confirm"), [],
				"dues.confirm_independent", (v) => ({ ...base, voucher_type: "Payment Entry", voucher: c.voucher, reason: v.reason }));
		});
		$w.on("click", ".spos-journal", () => ask(__("Other money in a Journal Entry"), `<div class="spos-note">${__("The entry is checked on the site: submitted, and paying this invoice.")}</div>`, __("Check and confirm"),
			[{ fieldtype: "Data", fieldname: "voucher", label: __("Journal Entry on the business site"), reqd: 1 }], "dues.confirm_independent", (v) => ({ ...base, voucher_type: "Journal Entry", voucher: v.voucher, reason: v.reason })));
		$w.on("click", ".spos-release", (e) => {
			const p = at(r.payments, e);
			ask(__("Undo the link to {0}", [p.remote_payment_entry]), `<div class="spos-note">${__("For an entry that was cancelled on the site, or linked by mistake. An entry made by the POS that is still valid stays linked.")}</div>`, __("Undo link"), [],
				"dues.release_payment_entry", (v) => ({ parenttype: p.parenttype, parent: p.parent, payment: p.payment, reason: v.reason }));
		});
		d.onhide = () => changed && on_change && on_change();
		d.$wrapper.addClass("spos-review-dialog");
		d.show();
		render();
	}

	// Binds the posting buttons. find(payment name) -> {parenttype, parent, label}
	function bind_posting($el, find, done) {
		$el.on("click", ".spos-review-payments", (e) => {
			e.stopPropagation();
			review_payments($(e.currentTarget).attr("data-site"), $(e.currentTarget).attr("data-invoice"), done);
		});
		$el.on("click", ".spos-post-retry", async (e) => {
			e.stopPropagation();
			const payment = $(e.currentTarget).attr("data-payment");
			const p = find(payment);
			try {
				const r = await S.call("dues.retry_posting", { parenttype: p.parenttype, parent: p.parent, payment }, { freeze: true, freeze_message: __("Asking the business site first…") });
				frappe.show_alert({ message: __("Posting: {0}", [__(r.posting_status)]), indicator: r.posting_status === "Posted" ? "green" : "orange" });
			} catch (err) {
				/* shown by frappe */
			}
			done();
		});
		$el.on("click", ".spos-post-link", (e) => {
			e.stopPropagation();
			const payment = $(e.currentTarget).attr("data-payment");
			const p = find(payment);
			const d = new frappe.ui.Dialog({
				title: __("Link Payment Entry"),
				fields: [
					{ fieldtype: "HTML", fieldname: "info" },
					{ fieldtype: "Data", fieldname: "payment_entry", label: __("Payment Entry on the business site"), reqd: 1 },
					{ fieldtype: "Small Text", fieldname: "reason", label: __("Reason"), reqd: 1, description: __("How do you know that this is the same money?") },
				],
				primary_action_label: __("Check and link"),
				primary_action: async (v) => {
					try {
						await S.call("dues.link_payment_entry", { parenttype: p.parenttype, parent: p.parent, payment, payment_entry: v.payment_entry, reason: v.reason }, { freeze: true });
						d.hide();
						frappe.show_alert({ message: __("Payment Entry linked."), indicator: "green" });
						done();
					} catch (err) {
						/* shown by frappe */
					}
				},
			});
			d.fields_dict.info.$wrapper.html(`<p><b>${p.label}</b></p><div class="spos-note">${__("For a payment that was entered by hand in the business's ERPNext. The entry is checked there: submitted, same customer and invoice, and enough allocated. Nothing is changed on the site.")}</div>`);
			d.show();
		});
	}

	// A manager confirms that one payment reached the business.
	function settle_dialog(transaction, payment, currency, is_due = false) {
		return new Promise((resolve) => {
			const d = new frappe.ui.Dialog({
				title: __("Mark as settled"),
				fields: [
					{ fieldtype: "HTML", fieldname: "info" },
					{ fieldtype: "Data", fieldname: "reference", label: payment.is_cash ? __("Deposit slip or note (optional)") : __("Bank or settlement report reference"), reqd: payment.is_cash ? 0 : 1 },
					{ fieldtype: "Date", fieldname: "settled_on", label: __("Settled on"), default: frappe.datetime.get_today(), reqd: 1 },
				],
				primary_action_label: __("Mark as settled"),
				primary_action: async (v) => {
					try {
						resolve(await S.call(is_due ? "dues.settle_payment" : "transactions.settle_payment", { [is_due ? "name" : "transaction"]: transaction, payment: payment.name, reference: v.reference, settled_on: v.settled_on }, { freeze: true }));
						d.hide();
					} catch (e) {
						/* shown by frappe */
					}
				},
			});
			d.fields_dict.info.$wrapper.html(`<p><b>${esc(__(payment.mode_of_payment))} · ${m(payment.amount, currency)}</b></p><div class="spos-note">${payment.is_cash
				? __("Cash can be settled after its counter session is closed with a count and reviewed ({0}).", [esc(payment.counter_session || "—")])
				: __("Confirm only after you have seen this money in the bank or settlement report.")} ${__("This cannot be undone here, and nothing is sent to the business site.")}</div>`);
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
				e.preventDefault();
				d.hide();
				frappe.set_route("spos-transactions", $(e.currentTarget).attr("data-txn"));
			});
			d.fields_dict.body.$wrapper.find("[data-due]").on("click", (e) => {
				d.hide();
				frappe.set_route("spos-dues", "collection", $(e.currentTarget).attr("data-due"));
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

	S.counter = { figures_html, session_html, open_dialog, movement_dialog, close_dialog, review_dialog, show_session, variance_html, tender_dialog, refund_dialog, payments_html, posting_actions, bind_posting, review_payments, excluded_html, allocation_html, PARENT, settle_dialog, count_grid, count_table };
})();
