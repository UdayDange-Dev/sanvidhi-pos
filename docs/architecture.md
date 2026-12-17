# Sanvidhi POS — Architecture

Sanvidhi POS is a native Frappe v16 app installed on one hosting ERPNext site (the "POS site").
It sells items that belong to several independent ERPNext sites (the "business sites") from one
cart, and creates each business's legal Sales Invoice **on that business's own site, through its
REST API**. Each business site stays the authority for its items, stock, prices, taxes, invoices,
accounting and payments.

```
                ┌──────────────── POS site (Frappe + ERPNext + sanvidhi_pos) ───────────────┐
 Cashier ──▶    │ Desk pages (JS) ─▶ whitelisted API (api/*) ─▶ services/* ─▶ integrations/* │
 (browser)      │                     role checks            business flow   HTTPS client   │
                │ DocTypes: Site Connection, Transaction, Invoice Batch, Product Cache, ...  │
                └────────────────────────────────────────────────────────┬──────────────────┘
                                                                         │ token auth, TLS verified,
                                         ┌───────────────────────────────┼──── no redirects
                                         ▼                               ▼
                                 Business site A (ERPNext)       Business site B (ERPNext)
                                 Sales Invoice A                 Sales Invoice B
```

## 1. Layers

| Layer | Folder | Responsibility | May call |
|---|---|---|---|
| UI | `sanvidhi_pos/page/*`, DocType `.js` | Desk pages and forms. Never sees credentials, never sends prices. | `api/*` |
| API | `api/` | Whitelisted endpoints. Role and ownership checks, argument parsing. Thin. | `services/*` |
| Services | `services/` | Business flow: cart, checkout, batches, retry, returns, receipts, payments. | `integrations/*`, DocTypes |
| Integrations | `integrations/` | The only code that talks to business sites. One HTTPS client. | `requests` |
| Utilities | `utils/` | Permissions, validators (URL/SSRF), idempotency keys, errors, audit log. | — |

## 2. DocTypes (all prefixed `Sanvidhi` — ERPNext already owns `POS Profile`, `POS Settings` and 15 other `POS *` names)

| DocType | Kind | Purpose |
|---|---|---|
| Sanvidhi POS Settings | Single | Global defaults: timeouts, cache TTL, draft expiry, development-only trusted hosts. |
| Sanvidhi Trusted Host | Child | A host allowed to resolve to a private address (development / private network). |
| Sanvidhi Site Connection | Master | One business site: URL, encrypted API key/secret, company, warehouse, price list, feature switches, health. |
| Sanvidhi POS Profile | Master | Which sites and users a counter may use; discount and return rules. |
| Sanvidhi POS Profile Site / User | Child | Profile membership. |
| Sanvidhi POS Terminal | Master | A **POS counter**: a physical counter bound to a profile. Shown as "POS Counter" in Desk; the DocType name is kept for compatibility (see below). |
| Sanvidhi POS Transaction | Transaction | One checkout (sale or return). A Draft transaction *is* the saved cart. |
| Sanvidhi POS Transaction Item | Child | One cart line, keeping its source site and remote item identity. |
| Sanvidhi POS Payment | Child | One tender's part for one invoice, of a sale, return or due collection, with its status, its allocation and its separate ERPNext posting status. |
| Sanvidhi Due Collection | Transaction | Money collected later for unpaid invoices. Written only by the due service; never edited or deleted, only reversed. |
| Sanvidhi Due Collection Invoice | Child | One unpaid invoice of a collection: due before, allocated, remaining. |
| Sanvidhi Invoice Batch | Transaction | The work for one business site inside one transaction: one remote Sales Invoice (or return), its idempotency key, status, remote totals and taxes, attempts. |
| Sanvidhi Customer Mapping | Master | Local Customer ↔ customer on one business site. Never merged automatically. |
| Sanvidhi Product Cache | Cache | Read-only copy of business-site items, prices and stock for fast search. Unique per (site, item code). |
| Sanvidhi POS Counter Session | Transaction (submittable) | One drawer period of a POS counter: opening float, live and frozen closing figures, variance, review. |
| Sanvidhi POS Cash Movement | Transaction (submittable) | Cash In, Cash Out or signed Adjustment against a session. |
| Sanvidhi Counter Session Business | Child | Cash sales, cash from dues and refunds per business site in a closed session. |
| Sanvidhi Operation Log | Log | Audit trail of every remote call and state change. No secrets, no payloads. |

Terminology: users see **POS Counter** everywhere. The DocType keeps its original name `Sanvidhi POS Terminal`
(and fields such as `terminal`, `terminal_name`, the `spos-terminal` page route and API parameters named
`terminal`), so no data migration or API change is needed. Its Desk display name comes from
`translations/en.csv`.

Refinements to the originally proposed list:

- **POS Invoice Allocation** is not a separate DocType: an item row's `invoice_batch` link is the allocation.
- **POS Payment Allocation** is the `Sanvidhi POS Payment` child table: each row is the part of one tender for one invoice (§7).
- **Returns** reuse `Sanvidhi POS Transaction` with `is_return` and `return_against`, the same pattern ERPNext uses for Sales Invoice returns.

## 3. Identity

- A product is identified by **(site connection, item code)**. The same item code on two sites is two products.
- A customer is a **local ERPNext Customer** on the POS site. Its identity on each business site is a
  `Sanvidhi Customer Mapping` row, which is created only by an explicit cashier or manager action:
  link an existing remote customer (verified on that site), or create one there when the site allows it.
  A sale with no customer uses each site's configured walk-in customer.
- A transaction has a `transaction_uuid`. Each batch's **idempotency key** is a UUIDv5 of
  (transaction uuid, site code, batch type) and never changes across retries.

## 4. Checkout: two phases, business sites stay authoritative

1. **Save cart** — the browser sends only `(site, item_code, qty, uom, discount%)`. The server validates
   each line against the profile, the site's switches and the product cache, and stores a Draft transaction.
2. **Prepare (preview)** — for each site in the cart the server creates (or recreates) a **draft** Sales
   Invoice on that site. ERPNext itself prices it, applies pricing rules, taxes and GST, and validates it.
   Drafts have no accounting or stock effect. The server reads back the site's own rates, taxes and totals,
   checks stock in the configured warehouse, and shows the cashier one consolidated preview.
   Transaction → `Pending`.
3. **Confirm** — the cashier confirms the exact preview (a hash of every batch's totals). The server locks
   the transaction, moves it to `Processing`, and enqueues the submission job.
4. **Submit** — each batch's draft is submitted on its own site. Before submitting, the batch is
   *reconciled*: the server looks the invoice up on the site, and if it is already submitted the result is
   recorded and nothing is resubmitted. A draft whose grand total no longer matches the confirmed total is
   not submitted.
5. **Finalise** — all batches submitted → `Completed`; some → `Partially Completed`; none → `Failed`.
   A consolidated receipt is available once at least one invoice exists, and lists which businesses issued
   which invoice, and which are still outstanding.

The POS never sends rates, taxes or totals to a business site, and never trusts them from the browser.
Item discounts are sent as ERPNext's own item `discount_percentage` or per-unit `discount_amount`; the bill discount is shared between the businesses and set as each invoice's `discount_amount` on the Net Total. ERPNext applies them and calculates GST; the POS checks what was applied ([discounts.md](discounts.md)).

## 5. Idempotency and recovery

- Every remote invoice carries the marker `[SPOS:<idempotency key>]` in its standard `remarks` field
  (it also reaches the site's GL entries, which helps accountants trace POS sales). No custom field is
  needed on business sites.
- Before any create or submit, the batch is reconciled by invoice name and, failing that, by marker.
  Found and submitted → record it. Found as draft → reuse it. Not found → create.
- A timeout is treated as **unknown outcome**, never as failure-and-redo: the next attempt reconciles first.
- Retrying a transaction retries only batches that are not `Submitted`, with the same key.
- Automatic retries (per site switch) run from the scheduler with back-off and a per-site attempt limit.
- Every transition and remote call is written to `Sanvidhi Operation Log`.
- Abandoned previews expire: their remote drafts are deleted and the transaction returns to `Draft`.

## 6. Returns

A return is a `Sanvidhi POS Transaction` with `is_return = 1` against a completed sale. Each returned line
routes to the **original batch's site and original invoice**. The remote return is produced by ERPNext's own
`make_sales_return`, trimmed to the returned lines and quantities, saved as a draft, previewed, confirmed
and submitted, using the same batch, marker and reconciliation machinery. Returnable quantity is the original
quantity minus every non-cancelled, non-failed return, so a line cannot be returned twice.

## 7. Payments and dues

See [payment-allocation.md](payment-allocation.md) and [payments.md](payments.md). Approved rules: one payment is
shared in proportion to what is outstanding at each business, the customer owes what is not paid, and only managers
correct or settle payments.

| Service | Responsibility |
|---|---|
| `allocation_service` | The calculation. Pure, in whole minor units. Nothing else calculates a share. |
| `payment_service` | Payments of a sale and refunds of a return; corrections; settling. |
| `balance_service` | What is collected, credited, refunded and due per business. Derived, so it cannot drift. |
| `due_service` | Live balances, collections and reversals. |
| `reconciliation_service` | Compares payments on a site with those of the POS; blocks an invoice until a manager decides. Never infers identity from amounts. |
| `posting_service` | One Payment Entry per payment row, once. Off by default per site. |

- Remote invoices are ordinary (non-POS) Sales Invoices. While posting is off they stay **outstanding** on each site.
- Payment status and ERPNext posting status are separate fields; neither changes the other.
- No money is moved between businesses.
- Cash is tied to the cashier's **counter session** so the drawer can be reconciled ([cash-counter.md](cash-counter.md)).

## 8. Security

- Credentials: `api_key` and `api_secret` are Password fields (encrypted at rest). They are read only
  inside `integrations/erpnext_site_client.py`, never returned by any API, never logged. Changing them
  stamps `credentials_rotated_on` and forces a new connection test.
- Transport: HTTPS with certificate verification, no redirects followed, per-site timeouts.
- SSRF: the base URL must be a bare `https://host[:port]`. The host must resolve only to public addresses,
  unless it is listed as a trusted host. Plain HTTP is accepted only for trusted hosts **and** only while
  developer mode is on. Resolution is re-checked on every request (DNS rebinding).
- Site identity: TLS verification, plus the host and remote company recorded at the last successful test.
  A changed URL disables invoicing until re-tested.
- Roles: `Sanvidhi POS Administrator` (connections, settings), `Sanvidhi POS Manager` (profiles, retries,
  returns, mappings), `Sanvidhi POS Cashier` (sell on their profiles), `Sanvidhi POS Auditor` (read-only).
  Every API re-checks role and profile membership on the server.
- Business sites: use a dedicated integration user per site with Sales User, Stock User and Accounts User,
  plus a custom read-only role on Item Price (ERPNext v16 grants Item Price only to the Master Manager roles,
  which can also edit masters). See [site-connection-guide.md](site-connection-guide.md).

## 9. Open business decisions (not implemented, by design)

1. Intercompany settlement, when one business collects money for another.
2. Activating Payment Entry posting on each business site (implemented, switched off).
3. Cancellation of submitted invoices (currently only returns/credit notes are supported).
4. Rounding/consolidated "grand total" across businesses with different currencies (receipt shows per-business totals).
5. Customer master policy: which site is the source of truth for customer details.
6. Accepting advances or overpayments (refused now).
7. Cancelling a posted Payment Entry from the POS (done in the business's ERPNext now).
