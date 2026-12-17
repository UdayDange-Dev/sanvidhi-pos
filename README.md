# Sanvidhi POS

**One Checkout. Multiple Businesses. One Experience.**

Sanvidhi POS is a multi-company, multi-site Point of Sale built as a native [Frappe](https://frappe.io/framework)
app for Frappe Framework v16 and ERPNext v16. A cashier sells items that belong to several independent
ERPNext sites from **one cart and one checkout**. Each business's legal Sales Invoice is created **on that
business's own ERPNext site**, through its REST API, and the customer gets one consolidated receipt.

## What it does

- **Site connections** — connect any number of ERPNext sites from Desk. Credentials are encrypted and never
  sent to the browser. A **Test Connection** button checks HTTPS, authentication, API, company, permissions,
  warehouse and price list without creating anything.
- **Products** — items, prices, stock, barcodes and images are synchronised from every site into a search
  cache. Each product keeps its source site, so the same item code on two sites is two products.
- **POS Counter** — touch-friendly Desk page: search, barcode scanning, category and business filters, one
  cart grouped by business, quantity/UOM, item and whole-bill discounts (no approval step, server-checked; see
  [docs/discounts.md](docs/discounts.md)), hold and restore carts, keyboard shortcuts.
- **Customers** — local customers linked explicitly to customers on each site. Never merged or duplicated
  automatically.
- **Checkout** — two phases. *Prepare* asks each site to draft and price its own invoice (prices, pricing rules,
  taxes and GST are computed by ERPNext), and shows one consolidated preview. *Confirm* submits each draft on
  its own site.
- **Reliability** — idempotency keys, reconciliation before every retry, partial completion, retry of only the
  failed site, automatic retry, recovery of interrupted checkouts, full audit log.
- **Receipts, transaction history, invoice recovery and returns** — returns create credit notes against the
  original invoice on the original site.
- **Cash counters** — opening float, cash in/out, cash sales and refunds, expected cash, counted cash and
  variance at closing, manager review. Drawer tracking only.
- **Payments and dues** — Cash, UPI, cards and bank transfer. One payment is shared between the businesses in proportion to
  what each is owed; the rest stays due and is collected later across all businesses. Payment Entries on the business
  sites are optional and off by default ([docs/payment-allocation.md](docs/payment-allocation.md)).

## Pages

Sanvidhi POS workspace → POS Home (dashboard) · POS Counter · POS Counter Management · Products · Customers · Transactions · Collect Dues ·
Invoice Recovery · Returns · Site Connections · POS Profiles · POS Counters · Settings · Customer Mappings ·
Counter Sessions · Cash Movements · Operation Log.

## Documentation

| Document | For |
|---|---|
| [Installation](docs/installation.md) | Installing and upgrading |
| [Configuration](docs/configuration.md) | Roles, settings, profiles, POS counters, customer mappings, scheduled jobs |
| [Site connection guide](docs/site-connection-guide.md) | Connecting an ERPNext site; integration user and least-privilege roles |
| [Checkout workflow](docs/checkout-workflow.md) | How a multi-site checkout, receipt and return work |
| [Payments](docs/payments.md) | Payment methods, taking and settling payments, accounts |
| [Payment allocation](docs/payment-allocation.md) | Sharing a payment between businesses, dues, Payment Entries, refunds |
| [Error recovery](docs/error-recovery.md) | Failures, retries, idempotency, audit |
| [Dashboard](docs/dashboard.md) | Dashboard figures, who sees what, workspace and design system |
| [Cash counter](docs/cash-counter.md) | Counter sessions, cash in/out, closing, variance, review |
| [API reference](docs/api.md) | Whitelisted endpoints and their roles |
| [Architecture](docs/architecture.md) | Design, DocTypes, security, open decisions |
| [Testing](docs/testing.md) | Automated tests and the acceptance run |
| [Developer guide](docs/developer-guide.md) | Code layout and rules |

## Quick start

```bash
cd /path/to/your/bench
bench get-app https://github.com/UdayDange-Dev/sanvidhi-pos --branch main
bench --site pos.example.com install-app sanvidhi_pos
```

Then connect your ERPNext sites ([guide](docs/site-connection-guide.md)), create a POS Profile and open
**Sanvidhi POS** from the Desk sidebar.

## Requirements

Frappe v16 and ERPNext v16 on the POS site and on every business site; Python 3.14; Node.js 24; MariaDB; Redis;
a running scheduler and worker.

## Design principles

- **Native Frappe.** Desk pages, DocTypes, whitelisted Python APIs. No standalone frontend or separate backend.
- **Each ERPNext site stays authoritative** for its items, stock, prices, taxes and GST, invoices, accounting and
  payments. Sanvidhi POS never sends rates or totals and never duplicates ERPNext logic.
- **APIs only.** Remote sites are reached only through authenticated HTTPS APIs, never their databases.
- **Configuration, not code.** No site URLs, companies, warehouses, price lists or credentials in code.
- **Open decisions stay open.** Settlement between businesses, advances and cancellation of submitted invoices are
  not implemented until the business approves them
  ([list](docs/architecture.md#9-open-business-decisions-not-implemented-by-design)).

## Security

Never commit site configuration, credentials, API secrets or database backups. Report vulnerabilities
privately to the publisher rather than in a public issue.

## License

[MIT](license.txt) © 2026 AGRI SMART FARM SOLUTIONS LLP
