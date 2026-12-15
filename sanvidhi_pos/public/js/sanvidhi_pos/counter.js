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
				e.preventDefault();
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

	S.counter = { figures_html, session_html, open_dialog, movement_dialog, close_dialog, review_dialog, show_session, variance_html, payment_dialog, count_grid, count_table };
})();
