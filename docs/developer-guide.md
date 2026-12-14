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
2. **Never send or trust prices, taxes or totals.** The browser sends item, qty, uom, discount %; business sites compute everything.
3. **Every remote write carries the batch idempotency marker and is preceded by reconciliation.**
4. **Every whitelisted function checks roles on the server** and, if it takes a transaction or profile, access to it.
5. **Use `utils.audit.log_operation`** for each remote call and state change.
6. **No financial decisions.** Payments, settlement, cancellation of submitted invoices: see the open decisions in [architecture.md](architecture.md#9-open-business-decisions-not-implemented-by-design).
7. **Configuration over code.** No site URLs, companies, warehouses, price lists, tax templates or credentials in code or fixtures.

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
busy transaction and look again on their next run. Take the guard before the row lock. The lock expires after
10 minutes if its worker dies.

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
