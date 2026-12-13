// Copyright (c) 2026, AGRI SMART FARM SOLUTIONS LLP and contributors
// For license information, please see license.txt
//
// Invoice Recovery: every business invoice operation that failed or is stuck, and the transactions
// that are not fully completed. A retry only touches the failed businesses and reuses each one's
// original idempotency key, so an invoice that was in fact created is found, never duplicated.

frappe.pages["spos-recovery"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Invoice Recovery"), single_column: true });
	$(wrapper).find(".layout-main-section").addClass("spos-page");
	frappe.breadcrumbs.add("Sanvidhi POS");
	frappe.require(["/assets/sanvidhi_pos/js/sanvidhi_pos/common.js", "/assets/sanvidhi_pos/css/sanvidhi_pos.css"], () => {
		wrapper.view = new SposRecovery(page);
	});
};

frappe.pages["spos-recovery"].on_page_show = function (wrapper) {
	wrapper.view && wrapper.view.load();
};

class SposRecovery {
	constructor(page) {
		this.page = page;
		this.S = window.spos;
		this.S.nav_buttons(page, "spos-recovery");
		page.set_secondary_action(__("Refresh"), () => this.load());
		this.$body = $(`<div>
			<div class="spos-note">${__("Retrying never creates a second invoice: each business is first asked whether the invoice already exists (by its idempotency key) and only the missing part is completed.")}</div>
			<div class="spos-card" style="margin-top:12px"><h5>${__("Transactions needing attention")}</h5><div class="spos-txns"></div></div>
			<div class="spos-card" style="margin-top:12px"><h5>${__("Failed or in-progress invoice operations")}</h5><div class="spos-batches"></div></div>
		</div>`).appendTo(page.main);
		this.$body.on("click", ".spos-retry", (e) => this.retry($(e.currentTarget).attr("data-name")));
		this.$body.on("click", "tr[data-txn] td:not(.spos-actions-cell)", (e) => frappe.set_route("spos-transactions", $(e.currentTarget).closest("tr").attr("data-txn")));
		this.load();
	}

	async load() {
		const S = this.S;
		const r = await S.get("transactions.recovery_queue");
		this.$body.find(".spos-txns").html(
			r.transactions.length
				? `<table class="spos-table"><thead><tr><th>${__("Transaction")}</th><th>${__("Date")}</th><th>${__("Customer")}</th><th>${__("Invoices created")}</th><th>${__("Problem")}</th><th>${__("Status")}</th><th></th></tr></thead><tbody>
					${r.transactions.map((t) => `<tr class="spos-click" data-txn="${S.esc(t.name)}"><td><b>${S.esc(t.name)}</b>${t.is_return ? ` <span class="spos-muted">${__("return")}</span>` : ""}</td>
						<td>${S.datetime(t.posting_datetime)}</td><td>${S.esc(t.customer_name || __("Walk-in"))}</td>
						<td>${S.esc(t.invoice_references || "—")}</td><td class="spos-error-text">${S.esc(t.last_error || "")}</td><td>${S.indicator(t.status)}</td>
						<td class="text-right spos-actions-cell">${r.can_retry && t.status !== "Processing" ? `<button class="btn btn-xs btn-primary spos-retry" data-name="${S.esc(t.name)}">${__("Retry failed")}</button>` : ""}</td></tr>`).join("")}
					</tbody></table>`
				: S.empty_state(__("Nothing to recover. Every transaction is complete."), "check")
		);
		this.$body.find(".spos-batches").html(
			r.batches.length
				? `<table class="spos-table"><thead><tr><th>${__("Batch")}</th><th>${__("Business")}</th><th>${__("Type")}</th><th>${__("Remote invoice")}</th><th>${__("Error")}</th>
					<th class="text-right">${__("Attempts")}</th><th>${__("Next automatic retry")}</th><th>${__("Status")}</th></tr></thead><tbody>
					${r.batches.map((b) => `<tr class="spos-click" data-txn="${S.esc(b.transaction)}"><td>${S.esc(b.name)}</td><td>${S.esc(b.site_connection)}</td><td>${S.esc(__(b.batch_type))}</td>
						<td>${S.esc(b.remote_invoice || "")}</td><td class="spos-error-text">${S.esc(b.error_type ? b.error_type + ": " : "")}${S.esc(b.last_error || "")}</td>
						<td class="text-right">${S.esc(b.attempts || 0)} / ${S.esc(b.max_attempts || 0)}</td><td>${b.next_retry_on ? S.datetime(b.next_retry_on) : `<span class="spos-muted">${__("manual")}</span>`}</td>
						<td>${S.indicator(b.status)}</td></tr>`).join("")}</tbody></table>`
				: S.empty_state(__("No failed invoice operations."), "check")
		);
	}

	retry(name) {
		frappe.confirm(__("Retry only the failed businesses of {0}? Successful invoices are not touched.", [this.S.esc(name)]), async () => {
			const st = await this.S.call("transactions.retry_failed", { transaction: name }, { freeze: true, freeze_message: __("Retrying…") });
			frappe.show_alert({ message: __("{0} is now {1}.", [this.S.esc(name), __(st.status)]), indicator: st.status === "Completed" ? "green" : "orange" });
			this.load();
		});
	}
}
