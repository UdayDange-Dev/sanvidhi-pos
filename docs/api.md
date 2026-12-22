# API reference

All endpoints are Frappe whitelisted methods on the POS site:
`/api/method/sanvidhi_pos.api.<module>.<function>`. They use the caller's Frappe session (Desk, with CSRF
token) or token auth. GET endpoints read; POST endpoints change state (Frappe rejects other methods).

Every endpoint checks roles **on the server** (see [configuration.md](configuration.md#roles)) and, where
relevant, POS profile membership and transaction ownership (a cashier can only act on their own
transactions). No endpoint returns credentials. Errors from business sites are returned as safe messages.

Role groups: **SELL** = Administrator, Manager, Cashier, System Manager · **MANAGE** = Administrator, Manager,
System Manager · **VIEW** = SELL + Auditor.

**Paged lists.** List endpoints take `start` (rows to skip) and `page_length` (clamped to a maximum, 200 unless
noted) and return `{rows, has_more}`; fetch the next page with `start` = rows received so far. Filters and search
apply on the server before paging, and every list has a stable order (newest first, then name), so pages never
overlap or skip a row.

## `api.pos`

| Endpoint | Method | Roles | Purpose |
|---|---|---|---|
| `get_pos_context(pos_profile?, terminal?)` | GET | SELL | Profiles the user may use; for the chosen profile its sites, rules, item groups, held carts. |
| `get_dashboard()` | GET | VIEW | Today's local transaction metrics, batch outcomes, site health, recent transactions and invoices (cashiers: their own). |
| `list_sites()` | GET | VIEW | Site connections with status (no credentials). |

## `api.connections`

| Endpoint | Method | Roles | Purpose |
|---|---|---|---|
| `test_connection(site_connection)` | POST | MANAGE | Run the 9 checks; creates nothing remotely. Returns `{ok, checks:[{key,label,ok,warning,message}]}`. |
| `sync_products(site_connection, background=1)` | POST | MANAGE | Refresh the product cache (queued by default). |

## `api.products`

| Endpoint | Method | Roles | Purpose |
|---|---|---|---|
| `search_products(pos_profile, query?, site?, item_group?, start=0, page_length=40, in_stock_only=0)` | GET | SELL + profile | Search cached products of the profile's sites. Matches name, code, barcode, description. |
| `browse_products(query?, site?, item_group?, start=0, page_length=50, in_stock_only=0)` | GET | VIEW | Product browser across visible sites. |
| `scan_barcode(pos_profile, barcode)` | GET | SELL + profile | Products with that barcode (may be several sites). |
| `item_groups(pos_profile?)` | GET | VIEW | Item groups present in the cache. |
| `refresh_items(pos_profile, lines)` | POST | SELL + profile | Re-read current price and stock from the business sites for the given lines. |

## `api.customers`

| Endpoint | Method | Roles | Purpose |
|---|---|---|---|
| `search_customers(query?, limit=20)` | GET | SELL | Local customers. |
| `create_customer(customer_name, mobile_no, email_id?, address?)` | POST | SELL | Create a local customer (no remote effect). Mobile number required and normalised; `address` is kept on this site only (`spos_address`). A number already used by a customer with a compatible name returns that customer with `existing: true`; used under another name, it is refused. 30/min. |
| `find_customers(query, pos_profile?)` | GET | SELL + profile | One result per person from this site and the profile's businesses, by name or mobile number in any format: `{query, results: [{key, customer, customer_name, mobile_no, address, sites: [{site_connection, site_name, state}], sources}], sites: [{site_connection, site_name, status, message}]}`. `state`: linked, found, missing, unknown, verify. A customer found only on businesses has `customer: null` and `sources: [{site_connection, token}]` (selection tokens, never IDs), with the mobile number masked unless that number was searched. 120/min. |
| `select_customer(sources, pos_profile?)` | POST | SELL + profile | Select a customer found only on businesses, by the `sources` tokens of `find_customers` (a bare ID is refused): returns this site's customer (found by mobile number or created) and links each business that had exactly one match. 30/min. |
| `prepare_customer(transaction)` | POST | SELL + owner | Set the cart's customer up on exactly the businesses in the cart: `{customer, ready, rows: [{site_connection, site_name, state, message, candidates: [{customer_name, mobile_no (masked), token}]}]}`. Without a customer, each business's walk-in customer is read there: `walk_in` only when it exists and is enabled, else not_configured, unavailable, denied or off. A business that confirmed the customer in the last 2 minutes is not read again. No business IDs; `detail` for managers only. 60/min. |
| `resolve_customer_match(transaction, site_connection, choice)` | POST | SELL + owner | A person resolves Needs Verification for a business in the cart: `choice` is a candidate's `token` from `prepare_customer` (bound to this user, profile, cart, customer and business; 10 minutes) or `__new__` (create). Replacing a different Linked customer is for managers. 30/min. |
| `get_customer_sites(customer, pos_profile?)` | GET | VIEW | Mapping status of the customer on each site (`mapped`, `status`). Business customer IDs only for managers. |
| `search_remote_customers(site_connection, query?, pos_profile?)` | GET | **Manager** + site access | Search customers on a business site for the manual link tool; each row has a `token`. |
| `link_remote_customer(customer, site_connection, remote_customer?, pos_profile?, token?)` | POST | **Manager** + site access | Map to an existing remote customer, chosen by `token` from `search_remote_customers` (or its ID); verified remotely. |
| `create_remote_customer(customer, site_connection, pos_profile?)` | POST | **Manager** + site access | Create the customer on the business site (if allowed) and map it, unless it may exist there (then: the candidates). |
| `ensure_customer(customer, pos_profile?, transaction?)` | POST | SELL + profile | Link or create the customer: with `transaction`, on the businesses in that cart only (the customer must be the cart's); without, on every business of the profile. One result per business (`state`: linked, created, choose, unknown, creating, failed, unavailable, off, not_configured); repeating it does only what is missing. Likely duplicates are offered, never merged. See [customers.md](customers.md). |

## `api.customer_sync`

Unified customer master and synchronisation (see [customer-sync.md](customer-sync.md)). Every endpoint except the webhook is for **managers**, checked on the server; mobile numbers in lists are masked.

| Method | HTTP | Who | What |
|---|---|---|---|
| `get_overview()` | GET | Manager | Counts (unified, linked, pending, failed, needs review, conflicts, unavailable), last check, and per business: automatic sync, last checks, last run. |
| `get_customers(query?, status?, start?, page_length?)` | GET | Manager | Unified customers with masked mobile, status on each business, last synced and overall state. `status`: all, attention, conflict. Paged (at most 100). |
| `get_reviews(limit?)` | GET | Manager | Unmatched business customers with candidates (masked), failed or dead changes, conflicts with last synchronized / POS / business values, and failed, disabled or unverified links. |
| `get_history(customer)` | GET | Manager | One customer's links with last synchronized values and conflicts, its sync events and activity log. |
| `get_runs(site_connection?, limit?)` | GET | Manager | Import and check runs with their counts. |
| `sync_customers(site_connection?)` | POST | Manager | **Sync Customers**: import every customer of one or all businesses into the POS (read-only on the businesses; nothing is pushed). Background. 10/min. |
| `bulk_push(site_connection, confirm)` | POST | Manager | Historical sync: queue every POS customer with a mobile number not yet on this business. `confirm` must be the business's site code; the business must allow creating customers. 5/min. |
| `sync_selected(customers)` | POST | Manager | Queue the chosen customers (at most 100) for every business with automatic sync. Customers without a mobile number are skipped. 20/min. |
| `retry_failed(site_connection?)` | POST | Manager | Exhausted pushes and dead events start again. 10/min. |
| `verify_mapping(customer, site_connection)` | POST | Manager | Read the customer's link on one business now; never creates anything. |
| `resolve_review(event, choice)` | POST | Manager | `choice`: one of the listed candidate POS customers, `__new__` (import as a new POS customer) or `__ignore__` (leave unlinked). Logged with the user. |
| `resolve_conflict(mapping, field, choice)` | POST | Manager | `customer_name`: `pos` (sent to the business) or `business` (taken into the POS and sent on). `mobile`, `email`: `acknowledge` (Contacts are never changed). Logged with the user. |
| `customer_webhook()` | POST | Business site (no login) | A customer was created or changed on a business. Accepted only with a valid HMAC-SHA256 signature from that business's secret, a `sent_at` within 5 minutes, and a signature never seen before; any refusal is HTTP 403 `{"ok": false}`. Queues the customer to be read from that business. 300/min. |

## `api.checkout`

| Endpoint | Method | Roles | Purpose |
|---|---|---|---|
| `save_cart(pos_profile, items, customer?, terminal?, transaction?, bill_discount?)` | POST | SELL + profile | Create/update the Draft transaction. `items`: `[{site_connection, item_code, qty, uom?, discount_type?, discount_value?, discount_reason?}]` (`discount_percentage` alone is still accepted). `bill_discount`: `{discount_type, discount_value, reason}`; `{}` removes it, omitted keeps it. Discount amounts are calculated by the server; see [discounts.md](discounts.md). |
| `get_cart(transaction)` | GET | SELL + owner | The cart. |
| `held_carts(pos_profile)` | GET | SELL + profile | The user's Draft carts. |
| `discard_cart(transaction)` | POST | SELL + owner | Cancel a Draft. |
| `prepare_checkout(transaction)` | POST | SELL + owner | Create/refresh remote drafts; returns the preview with `preview_hash`, `ready`, per-site totals, warnings, errors. |
| `get_preview(transaction)` | GET | SELL + owner | The current preview. |
| `confirm_checkout(transaction, preview_hash, request_id?, payments?, due_amount?)` | POST | SELL + owner | Accept the preview with its payments and start submission. The server shares the payments; `due_amount` is what the cashier accepted as due and must equal what is left. Without `payments`, the saved ones are used. Idempotent per `request_id`. |
| `preview_payment(transaction, payments)` | POST | SELL + owner | How the payments would be shared: `{total, collected, excess, remaining_due, pending, needs_customer, businesses}`. Saves nothing. |
| `back_to_cart(transaction)` | POST | SELL + owner | Leave the preview; remote drafts are deleted. |
| `cancel_transaction(transaction)` | POST | SELL + owner | Cancel a Draft/Pending transaction (deletes remote drafts). Submitted invoices are never cancelled. |
| `get_status(transaction)` | GET | VIEW + access | Status of the transaction and every batch. Per batch also `collected`, `remaining_due` and `payments` (`mode_of_payment`, `amount`, `posting`: a posting status or `Off`, `payment_entry` once Posted; no posting errors). `posting_pending`: a posting started by this checkout is still running. |
| `record_payments(transaction, payments, due_amount?)` | POST | SELL + owner | Save the payments of a review, correct those of a sale (managers; old rows become Reversed), or record the refunds of a completed return. `[{mode_of_payment, amount, reference_no?, status?}]`, `status` Recorded, Pending or Failed; refunds also need `intended_site`. |
| `duplicate_references(transaction, payments)` | GET | SELL + owner | Transaction IDs already recorded for the same method (warning only). |

## `api.transactions`

| Endpoint | Method | Roles | Purpose |
|---|---|---|---|
| `search_transactions(query?, status?, from_date?, to_date?, is_return?, start=0, page_length=50)` | GET | VIEW | Paged `{rows, has_more}`. Cashiers see their own; managers and auditors all. |
| `get_transaction(transaction)` | GET | VIEW + access | Details, batches, payments, `tenders`, balances and `allocation_status` per business, `due` per business, `can_settle`, `can_retry`, `can_return`, `can_release` (a Pending checkout this user may return to the cart or cancel); audit log for managers/auditors. |
| `settle_payment(transaction, payment, reference?, settled_on?)` | POST | MANAGE | Mark one recorded payment as settled. Cash needs a closed, reviewed session; others a reference. |
| `get_receipt(transaction)` | GET | VIEW + access | Consolidated receipt data. |
| `retry_failed(transaction)` | POST | MANAGE | Retry only the non-submitted batches (reconciling first). |
| `recovery_queue(section?, start=0, page_length=50)` | GET | MANAGE + Auditor | Without `section`: `can_retry` and the first page of every list: `batches` (Failed / Submitting), `payments` (posting Failed / Outcome Unknown / Posting / Verification Failed) and `transactions` (Partially Completed / Failed / Processing), each with `<list>_more` and `<list>_total`. With `section` = one of them: that list's page as `{rows, has_more, total}`. |

## `api.dues`

| Endpoint | Method | Roles | Purpose |
|---|---|---|---|
| `get_balances(customer, pos_profile?, exclude?)` | GET | SELL + profile | Unpaid invoices of the customer, read live from every business, with `total_due`, `blockers` (`[{site_connection, invoice?, kind, message}]`: nothing can be collected while there is one), `excluded` and `balance_hash`. `exclude` (managers only): `[{site_connection, invoice?, reason}]`. |
| `preview(balance_hash, payments)` | POST | SELL | How the payments would be shared per business and invoice. Saves nothing. Refused while there is a blocker. |
| `collect(customer, balance_hash, request_id, payments, pos_profile?, terminal?, exclude?)` | POST | SELL + profile | Read the balances again and record the collection, or refuse if they changed. Idempotent per `request_id`. |
| `list_collections(query?, start=0, page_length=30)` | GET | VIEW | Paged `{rows, has_more}`. Cashiers see their own. |
| `get_collection(name)` | GET | VIEW + access | Invoices, tenders and payments of one collection. |
| `reverse_collection(name, reason)` | POST | MANAGE | Take back a collection recorded by mistake (open counter session, nothing posted or settled). |
| `settle_payment(name, payment, reference?, settled_on?)` | POST | MANAGE | Like `transactions.settle_payment`, for a due collection. |
| `retry_posting(parenttype, parent, payment)` | POST | MANAGE | Look for the Payment Entry on the business site and create it only if it is missing. |
| `review_payments(site_connection, invoice)` | POST | MANAGE | Read an invoice and its Payment Entries from the site and compare them with the POS payments. Updates the reconciliation record only. |
| `link_payment_entry(parenttype, parent, payment, payment_entry, reason)` | POST | MANAGE | Record an entry made by hand, after checking it on the business site. Returns `{linked, review}`. |
| `confirm_independent(site_connection, invoice, voucher_type, voucher, reason)` | POST | MANAGE | State that a Payment Entry or Journal Entry is other money than the POS payments. Checked on the site. |
| `release_payment_entry(parenttype, parent, payment, reason)` | POST | MANAGE | Undo a link. Refused for a valid entry that the POS created. |
| `duplicate_references(payments)` | GET | SELL | Transaction IDs already recorded for the same method (warning only). |

## `api.returns`

| Endpoint | Method | Roles | Purpose |
|---|---|---|---|
| `find_sales(query?, start=0, page_length=30)` | GET | MANAGE | Completed / partially completed sales, paged `{rows, has_more}` (at most 100 a page). |
| `get_returnable(transaction)` | GET | MANAGE | Lines with sold, returned and still-returnable quantities, and their original invoice. |
| `create_return(transaction, lines)` | POST | MANAGE | Create a return transaction (`lines: [{original_item, qty}]`); then use `prepare_checkout` / `confirm_checkout` on it. |

## `api.counters`

Cash drawer sessions. Full table in [cash-counter.md](cash-counter.md#api-sanvidhi_posapicounters):
`get_terminal_session`, `payment_modes`, `cash_denominations`, `counter_overview`, `closed_sessions`, `get_session` (GET); `open_counter`,
`record_cash_movement`, `close_counter`, `review_session` (POST). `open_counter` and `close_counter` take a
denomination count (`denominations: [{currency_type, denomination, quantity}]`), not a typed total.

## Realtime

`sanvidhi_pos_transaction` — `{name, status}` is published to the cashier when a checkout finishes.

## Calls made to business sites

Only through `integrations/erpnext_site_client.py`, with token auth, as the integration user:
`frappe.auth.get_logged_user`, `frappe.utils.change_log.get_versions`, `frappe.client.get_list`,
`frappe.client.get_doc_permissions`, `frappe.client.insert`, `frappe.client.submit`, `frappe.client.delete`
(drafts only; also for Payment Entry when posting is on), `erpnext.accounts.doctype.sales_invoice.sales_invoice.make_sales_return`, and
`GET /api/resource/<doctype>/<name>`.
