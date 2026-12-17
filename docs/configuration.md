# Configuration

Everything that differs between deployments is configuration in Desk. Nothing about sites, companies,
warehouses, price lists, taxes or credentials is in code.

## Roles

| Role | Can |
|---|---|
| **Sanvidhi POS Administrator** | Everything below, plus Site Connections (incl. credentials), Settings, trusted hosts. |
| **Sanvidhi POS Manager** | Profiles, POS counters, customer mappings; retry failed checkouts and payment posting; returns; corrects, reverses and settles payments; sees all transactions and the audit log. |
| **Sanvidhi POS Cashier** | Sell on the profiles they belong to: products, cart, customers, checkout, receipts, recording payments, collecting dues. Sees only their own transactions. |
| **Sanvidhi POS Auditor** | Read-only: dashboard, every transaction, invoice batches, audit log, recovery queue. Cannot sell, retry or change anything. |

*System Manager* has Administrator rights. Every API checks roles on the server; hiding a button is never the only protection.

## Sanvidhi POS Settings

| Setting | Default | Meaning |
|---|---|---|
| Default Request Timeout | 20 s | Used when a connection has none. |
| Default Max Retry Attempts | 3 | Used when a connection has none. |
| Preview Expiry | 30 min | An unconfirmed checkout preview is discarded (its remote drafts deleted) after this. |
| Product Cache Lifetime | 60 min | The hourly sync refreshes sites whose cache is older than this. |
| Product Sync Page Size | 200 | Items fetched per API call during sync. |
| Trusted Hosts | — | Hosts allowed to resolve to private addresses. |
| Allow plain HTTP for trusted hosts | off | Development only; also requires developer mode. |
| Cashier Cash Out Limit | 0 | Largest single cash out a cashier may record; 0 = managers only. See [cash-counter.md](cash-counter.md). |
| Variance Tolerance | 0 | Closing variances within this amount are not flagged as discrepancies. |
| Cash Denominations | Indian notes ₹500–₹10, coins ₹20–₹1 | Notes and coins cashiers count at opening and closing. Add ₹2000 as a Note row for legacy notes. See [cash-counter.md](cash-counter.md#denomination-counting). |

## Site Connections

See [site-connection-guide.md](site-connection-guide.md).

## POS Profiles

A profile is a selling configuration. Each one has:

- **Sites** — which business sites' products this counter may sell. A cashier never sees products of other sites.
- **Users** — cashiers allowed to use it. Managers and administrators can use every profile.
- **Default Customer** (optional), **Allow Discount** with **Max Discount %**, **Allow Returns**.

Cashiers apply item and bill discounts (percentage or amount) without approval, within **Max Discount %**; only administrators and managers can change the profile. ERPNext applies them with its own pricing rules and GST. See [discounts.md](discounts.md).

## POS Counters

A POS counter (DocType `Sanvidhi POS Terminal`) names a physical counter and binds it to a profile; the POS
counter is recorded on each transaction.

- **Require Counter Session** (default on): checkout and cash payments need an open counter session on this
  POS counter. The same switch exists on the POS profile.
- **Allow Multiple Sessions**: more than one open session on the POS counter at a time (off by default).

See [cash-counter.md](cash-counter.md).

## Customer mappings

A local Customer on the POS site is linked to a customer on each business site through **Sanvidhi Customer
Mapping**. Mappings are created only explicitly — from the POS Counter page's customer dialog or the Customers page:

- **Link** to an existing remote customer (searched and verified on that site), or
- **Create** the customer on that site (only if the connection allows customer creation; the site applies
  its own mandatory fields and validation).

Customers are never merged or duplicated automatically. If a selected customer is not mapped on a site in
the cart, checkout stops and asks the cashier to link or create — or to sell as walk-in.

## Scheduled jobs

| Job | When | Does |
|---|---|---|
| `retry_service.auto_retry` | every 5 min | Retries failed invoice batches on sites with *Automatic Retry*, honouring back-off and attempt limits. |
| `posting_service.auto_post` | every 5 min | Posts waiting payments and checks uncertain ones, only for connections with *Post Payments to ERPNext* on. |
| `retry_service.recover_stuck` | every 5 min | Re-processes a checkout left in *Processing* (e.g. a worker crash), safely via reconciliation. |
| `retry_service.expire_stale_previews` | every 5 min | Deletes remote drafts of unconfirmed previews; cart returns to Draft. |
| `product_service.scheduled_sync` | hourly (long) | Refreshes stale product caches. |

The Operation Log is cleared after 90 days by Frappe's standard log clearing (change it in **Log Settings**).

## Payment methods and accounts

*POS Settings → Payment Methods* lists what cashiers can choose. *ERPNext Site Connection → Actions → Set Payment
Accounts* maps each method to an account of that business. See [payments.md](payments.md).

**Post Payments to ERPNext** on a Site Connection (administrators, default **off**) creates a Payment Entry on that
business site for every payment recorded from then on. It needs a valid account for every method. See
[payment-allocation.md](payment-allocation.md#9-payment-entries-on-the-business-sites).
