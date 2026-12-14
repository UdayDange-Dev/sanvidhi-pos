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
		this.$body = $(`<div class="spos-stack">
			<div class="spos-note">${__("Retrying never creates a second invoice: each business is first asked whether the invoice already exists (by its idempotency key) and only the missing part is completed.")}</div>
			<div class="spos-txns"></div>
			<div class="spos-batches"></div>
		</div>`).appendTo(page.main);
		this.$body.on("click", ".spos-retry", (e) => this.retry($(e.currentTarget).attr("data-name")));
		this.$body.on("click", "tr[data-txn] td:not(.spos-actions-cell)", (e) => frappe.set_route("spos-transactions", $(e.currentTarget).closest("tr").attr("data-txn")));
		this.$body.on("keydown", "tr[data-txn]", (e) => e.key === "Enter" && frappe.set_route("spos-transactions", $(e.currentTarget).attr("data-txn")));
		this.load();
	}

	async load() {
		const S = this.S;
		if (this.loading) return;
		this.loading = true;
		let r;
		try {
			r = await S.get("transactions.recovery_queue");
		} finally {
			this.loading = false;
		}
		const txns = r.transactions;
		this.$body.find(".spos-txns").html(S.panel({
			title: __("Transactions needing attention"), count: txns.length, count_state: txns.length ? "alert" : "info",
			body: txns.length
				? S.table({
					cols: [{ label: __("Transaction") }, { label: __("Date") }, { label: __("Customer") }, { label: __("Invoices created") },
						{ label: __("Problem") }, { label: __("Status") }, { label: "", cls: "text-right spos-actions-cell" }],
					min: 740,
					row_attr: (i) => `class="spos-click" tabindex="0" data-txn="${S.esc(txns[i].name)}"`,
					rows: txns.map((t) => [
						`<b>${S.esc(t.name)}</b>${t.is_return ? ` <span class="spos-muted">${__("return")}</span>` : ""}`,
						S.datetime(t.posting_datetime),
						S.esc(t.customer_name || __("Walk-in")),
						S.esc(t.invoice_references || "—"),
						`<span class="spos-error-text">${S.esc(t.last_error || "—")}</span>`,
						S.indicator(t.status),
						r.can_retry && t.status !== "Processing" ? `<button class="btn btn-xs btn-primary spos-retry" data-name="${S.esc(t.name)}">${__("Retry failed")}</button>` : "",
					]),
				})
				: S.empty_state(__("Nothing to recover. Every transaction is complete."), "check"),
		}));
		const batches = r.batches;
		this.$body.find(".spos-batches").html(S.panel({
			title: __("Failed or in-progress invoice operations"), count: batches.length, count_state: batches.length ? "alert" : "info",
			body: batches.length
				? S.table({
					cols: [{ label: __("Batch") }, { label: __("Business") }, { label: __("Type") }, { label: __("Remote invoice") }, { label: __("Error") },
						{ label: __("Attempts"), cls: "text-right" }, { label: __("Next automatic retry") }, { label: __("Status") }],
					min: 960,
					row_attr: (i) => `class="spos-click" tabindex="0" data-txn="${S.esc(batches[i].transaction)}"`,
					rows: batches.map((b) => [
						`<b>${S.esc(b.name)}</b>`,
						S.site_badge(b.site_connection, b.site_connection),
						S.esc(__(b.batch_type)),
						S.esc(b.remote_invoice || "—"),
						`<span class="spos-error-text">${S.esc(b.error_type ? b.error_type + ": " : "")}${S.esc(b.last_error || "—")}</span>`,
						`${S.esc(b.attempts || 0)} / ${S.esc(b.max_attempts || 0)}`,
						b.next_retry_on ? S.datetime(b.next_retry_on) : `<span class="spos-muted">${__("manual")}</span>`,
						S.indicator(b.status),
					]),
				})
				: S.empty_state(__("No failed invoice operations."), "check"),
		}));
	}

	retry(name) {
		frappe.confirm(__("Retry only the failed businesses of {0}? Successful invoices are not touched.", [this.S.esc(name)]), async () => {
			const st = await this.S.call("transactions.retry_failed", { transaction: name }, { freeze: true, freeze_message: __("Retrying…") });
			frappe.show_alert({ message: __("{0} is now {1}.", [this.S.esc(name), __(st.status)]), indicator: st.status === "Completed" ? "green" : "orange" });
			this.load();
		});
	}
}
