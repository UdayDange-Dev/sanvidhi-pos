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
