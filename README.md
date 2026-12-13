# Sanvidhi POS

**One Checkout. Multiple Businesses. One Experience.**

Sanvidhi POS is a unified Point of Sale application for multiple ERPNext sites, built as a native
[Frappe](https://frappe.io/framework) app for Frappe Framework v16 and ERPNext v16.

> **Status:** early development. The app skeleton is in place; POS functionality is not implemented yet.

## What it will do

A cashier works in one cart and one checkout. Each item in the cart belongs to an independent
ERPNext site, and at checkout Sanvidhi POS:

1. splits the cart by the ERPNext site that owns each item,
2. creates a separate Sales Invoice on each of those sites through its REST API,
3. keeps one central POS transaction reference, and
4. prints one consolidated receipt that lists every site's invoice.

## Design principles

- **Native Frappe.** A Frappe Desk page (JavaScript, HTML, CSS) for the POS screen, Python for
  the backend, and DocTypes for the app's own data. No standalone frontend or separate backend.
- **Each ERPNext site stays authoritative** for its own items, stock, warehouses, price lists,
  taxes and GST, Sales Invoices, accounting and payment records. Sanvidhi POS does not duplicate
  that logic; it uses the standard ERPNext documents and lifecycle.
- **APIs only.** Remote sites are reached only through authenticated HTTPS APIs, never through
  direct database access.
- **Configuration, not code.** Site URLs, companies, warehouses and price lists are configured in
  the app, not hardcoded. Credentials are stored in encrypted fields and never sent to the browser.
- **Payment settlement is an open decision.** How payments are collected and settled between
  companies has not been decided, and the app does not assume a model.

## Requirements

| Component | Version |
|---|---|
| Frappe Framework | v16 |
| ERPNext | v16 |
| Python | 3.14 |
| Node.js | 24 |
| MariaDB | 11.8 |

## Installation

Install with the [bench](https://github.com/frappe/bench) CLI on a bench that already has ERPNext v16:

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app https://github.com/UdayDange-Dev/sanvidhi-pos --branch main
bench --site your-site.localhost install-app sanvidhi_pos
```

## Development

This app uses `pre-commit` for formatting and linting (ruff, eslint, prettier, pyupgrade):

```bash
cd apps/sanvidhi_pos
pre-commit install
```

Never commit site configuration, credentials, API secrets or database backups. The `.gitignore`
blocks the common cases, but check `git status` before every commit.

## License

[MIT](license.txt) © 2026 AGRI SMART FARM SOLUTIONS LLP
