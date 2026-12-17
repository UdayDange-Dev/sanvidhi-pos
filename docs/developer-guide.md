# Developer guide

## Layout

```
sanvidhi_pos/
├── api/            whitelisted endpoints — thin: role checks, argument parsing, call a service
├── services/       business flow (cart, checkout, invoice batches, retry, returns, receipts, payments, products, customers, dashboard)
├── integrations/   the only code that talks to business sites
│   ├── erpnext_site_client.py   HTTPS client: token auth, TLS, timeouts, no redirects, safe errors
│   ├── connection_service.py    Test Connection
│   ├── remote_invoice_service.py drafts, submit, reconcile, returns on a business site
│   └── site_registry.py         enabled connections and their clients
├── utils/          permissions, validators (URL/SSRF, input), idempotency, exceptions, audit log, db helpers
├── setup/          install / migrate hooks (roles)
├── sanvidhi_pos/   the Frappe module: doctype/, page/, workspace/, sidebar/
├── public/         js/sanvidhi_pos/common.js (window.spos helpers), css/sanvidhi_pos.css, images/
└── tests/          fake_site.py (mock ERPNext), utils.py (fixtures), test_*.py
docs/               this documentation
dev/                development-only tools (acceptance run)
```

Dependencies point downwards only: pages → `api` → `services` → `integrations` → `requests`.

## Rules

1. **Never read credentials outside `erpnext_site_client.py`.** Never return or log them.
2. **Never send or trust prices, taxes or totals.** The browser sends item, qty, uom and the discount the cashier chose; the server works out discount amounts and business sites compute everything else.
3. **Every remote write carries the batch idempotency marker and is preceded by reconciliation.**
4. **Every whitelisted function checks roles on the server** and, if it takes a transaction or profile, access to it.
5. **Use `utils.audit.log_operation`** for each remote call and state change.
6. **One calculation.** Only `allocation_service` shares money; amounts are never calculated in the browser.
7. **No financial decisions.** Advances, settlement between businesses, cancellation of submitted invoices: see the open decisions in [architecture.md](architecture.md#9-open-business-decisions-not-implemented-by-design).
8. **Configuration over code.** No site URLs, companies, warehouses, price lists, tax templates or credentials in code or fixtures.

## Front end

- Native Desk pages (`frappe.ui.make_app_page`), Frappe dialogs, fields and indicators. No build step:
  shared files in `public/` are loaded with `frappe.require("/assets/sanvidhi_pos/...")`.
- Helpers live in `window.spos` (`spos.call`, `spos.money`, `spos.esc`, `spos.receipt_html`, …). Always escape
  remote text with `spos.esc` before inserting HTML.
- Page names are at most 20 characters (Frappe cuts longer names); pages use the `spos-` prefix.
- After changing `public/` files in development, a hard refresh is enough. Production needs `bench build --app sanvidhi_pos`.

## DocTypes and permissions

- Edit DocTypes in Desk with developer mode on; Frappe exports the JSON into the app. Commit the JSON.
- In `permissions`, set every flag (`read`, `write`, `create`, `delete`, `submit`, `cancel`, `report`, `export`,
  `print`, `email`, `share`, `select`) explicitly: unset flags may default to granted.
- Every DocType name starts with `Sanvidhi` — ERPNext already owns the `POS *` names.

## Locking

Use `frappe.db.get_value(doctype, name, "status", for_update=True)` plus a status change ("claim") to make sure only
one process works on a batch or transaction. Do not use `Document.lock()`: it blocks every later save,
including from the same process.

A row lock ends at the next commit, and checkout commits after every remote call. So every action that
changes a transaction's checkout state (`save_cart` on an existing cart, `discard_cart`, `prepare`, `confirm`,
`back_to_cart`, `cancel`, `retry_transaction`, and the preview-expiry job) also runs under
`utils.locks.transaction_guard`: a Redis lock per transaction, held for the whole action. A second action on the
same transaction waits up to 3 seconds and is then refused with `TransactionBusyError`; scheduler jobs skip a
busy transaction and look again on their next run. Take the guard before the row lock.

**Lock lifecycle.** Every Redis operation is one atomic command or Lua script (redis-py `Lock`):

| Step | Redis operation | When |
|---|---|---|
| Acquire | `SET key <random token> NX PX 180000` | Start of the action. The token is unique to this holder and kept in thread-local storage. |
| Heartbeat | Lua: if `GET key` equals our token then `PEXPIRE key 180000`, else refuse | Immediately before every request to a business site (in `SiteClient.request`, after the request is built, nothing in between) and before every commit inside the action (`utils.db.commit`). |
| Release | Lua: if `GET key` equals our token then `DEL key`, else refuse | End of the action, success or failure. |
| Expiry | Redis drops the key 180 s after the last heartbeat | A worker that crashed or stalled never releases. |

If the heartbeat is refused, or Redis cannot confirm it, the action raises `TransactionLockLost` before
sending that request or committing, and sends and commits nothing more. Its uncommitted writes are rolled back,
a "Transaction Lock Lost" Operation Log entry is written (transaction name and renewal count only, never the
token), and the user sees a message to refresh. `TransactionLockLost` is not a `SanvidhiPOSError`, so the
per-site error handling in checkout cannot swallow it and carry on with the next site. If the lock turns out to
be gone only at release, after the last request, the loss is logged and the action's result stands. A failure to
write that log entry never replaces the error being raised.

180 s is longer than the longest single request can take (5 s connect + the 120 s maximum read timeout a site
connection can configure), and the lock is renewed right before each request, so it does not expire while the
action is making progress. A crashed worker's lock clears after at most 180 s; until then the transaction
answers "busy".

**What the lock cannot guarantee.** The check right before a request and the request itself are two steps. If a
worker stalls after its last heartbeat for longer than 180 s (the process is paused or swapped out, the machine
sleeps, or a business site keeps a reply trickling in for longer than the read timeout, which applies per read
rather than to the whole reply), its lock can expire while that one request is still in flight, and another
worker can start. The stalled worker then sends nothing more and commits nothing more once it resumes (its next
heartbeat is refused), but the one request already sent may still take effect on the business site. That is why
the lock is not the only protection: every remote invoice carries its batch's idempotency key, a batch is
submitted only by the worker that claimed it (status Submitting, under a row lock), and every retry or new
prepare first looks the invoice up on the business site by that key. An outcome that is unknown is reconciled,
never repeated blindly. Background submission (the confirm and retry jobs) is protected by that per-batch claim,
not by the transaction lock.

## Indexes

Besides Frappe's defaults, these indexes back the busiest queries (audit finding M3):

| Table | Index | Columns | Used by |
|---|---|---|---|
| `tabSanvidhi Invoice Batch` | `transaction_index` | `transaction` | A transaction's invoices (every checkout step, status, detail page) |
| `tabSanvidhi Invoice Batch` | `status_submitted_on_index` | `status, submitted_on` | Dashboard invoices submitted today; due retries |
| `tabSanvidhi Invoice Batch` | `status_modified_index` | `status, modified` | Invoice Recovery batch list |
| `tabSanvidhi POS Transaction` | `status_confirmed_on_index` | `status, confirmed_on` | Dashboard counts by status; status filters |
| `tabSanvidhi POS Transaction` | `status_modified_index` | `status, modified` | Invoice Recovery transaction list; stuck-checkout and stale-preview jobs |
| `tabSanvidhi POS Transaction` | `cashier_status_index` | `cashier, status` | A cashier's held carts |
| `tabSanvidhi Invoice Batch` | `site_invoice_index`, `site_return_index` | `site_connection` with `remote_invoice` / `return_against_invoice` | The POS sale and credit notes behind an invoice (dues) |
| `tabSanvidhi POS Payment` | `posting_index` | `posting_status, posting_due` | Payments waiting to be posted; recovery list |
| `tabSanvidhi POS Payment` | `remote_invoice` | `remote_invoice` | Money received for an invoice |
| `tabSanvidhi Payment Reconciliation` | `remote_invoice`, `status_modified_index` | `remote_invoice` / `status, modified` | The case of an invoice; list in Invoice Recovery |
| `tabSanvidhi Operation Log` | `transaction_ref_index` | `transaction_ref` | Audit history of a transaction |

Single-column indexes are `search_index` on the field in the DocType JSON. Composite ones are created by
`on_doctype_update()` in the DocType's controller (`frappe.db.add_index`), which Frappe runs when the DocType is
synced; change the DocType's `modified` value when you add one so `bench migrate` syncs it. Both skip an index
that already exists, so migrate can run any number of times. MariaDB builds them online (reads and writes go
on; a short metadata lock at the start and end waits for long-running queries on the table), so in production
run the migration outside shop hours.

**Rollback** (online, no data change). Remove the `search_index` flags and the `add_index` calls first, or the
next migrate recreates them, then:

```sql
ALTER TABLE `tabSanvidhi Invoice Batch` DROP INDEX `transaction_index`, DROP INDEX `status_submitted_on_index`, DROP INDEX `status_modified_index`;
ALTER TABLE `tabSanvidhi POS Transaction` DROP INDEX `status_confirmed_on_index`, DROP INDEX `status_modified_index`, DROP INDEX `cashier_status_index`;
ALTER TABLE `tabSanvidhi Invoice Batch` DROP INDEX `site_invoice_index`, DROP INDEX `site_return_index`;
ALTER TABLE `tabSanvidhi POS Payment` DROP INDEX `posting_index`, DROP INDEX `remote_invoice`;
ALTER TABLE `tabSanvidhi Operation Log` DROP INDEX `transaction_ref_index`;
```

## Background jobs

Submission, retries and sync run with `frappe.enqueue`. Tests and scripts set `frappe.flags.sanvidhi_pos_sync = True`
to run them inline. `utils.db.commit()` skips commits under tests.

## Before committing

```bash
bench --site sanvidhi.localhost run-tests --app sanvidhi_pos     # or module by module
node --check sanvidhi_pos/**/*.js
git diff --cached | grep -iE "api_secret|password|token|BEGIN .*PRIVATE" # nothing real may appear
```

Never commit `site_config.json`, `.env`, keys, database dumps, backups or logs. Work on a feature branch and
open a pull request to `main`.
