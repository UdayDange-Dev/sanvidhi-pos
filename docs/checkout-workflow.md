# Checkout workflow

One cart can hold items from several businesses. One checkout produces **one Sales Invoice per business,
on that business's own ERPNext site**, one Sanvidhi POS Transaction tying them together, and one
customer-facing receipt.

## States

```
Transaction:  Draft ──prepare──▶ Pending ──confirm──▶ Processing ──▶ Completed
   (the cart)   ▲                   │                      │      ├──▶ Partially Completed ──retry──▶ Completed
                └──back to cart─────┘                      │      └──▶ Failed ─────────────retry──▶ …
                └──preview expired──┘                      
              Draft/Pending ──cancel──▶ Cancelled          Return transactions start as Return Pending.

Invoice batch (one per business site):
   Pending ─▶ Draft Created ─▶ Submitting ─▶ Submitted
                   │               └──────▶ Failed ──retry──▶ (reconcile) ─▶ Submitting ─▶ …
                   └──expired / back to cart ─▶ Discarded
```

## Step by step

### 1. Cart (`save_cart`)
The browser sends only `{site_connection, item_code, qty, uom, discount_type, discount_value, discount_reason}` per line and the bill discount `{discount_type, discount_value, reason}`; the server works out every discount amount ([discounts.md](discounts.md)).
The server rejects lines whose site is not on the profile, disabled, or has invoicing switched off; items not
in that site's product cache; non-positive or non-numeric quantities; discounts above the profile's maximum.
Displayed prices come from the cache and are marked as estimates. The cart is a Draft transaction, so it can
be held and restored.

### 2. Prepare (`prepare_checkout`) → preview
For every site in the cart:

1. Resolve the customer for that site (mapping or the site's walk-in customer). Missing mapping → stop with
   *"link or create the customer first"*.
2. Create a **draft** Sales Invoice there with company, customer, warehouse, price list, tax template,
   `update_stock`, items (code, qty, uom, item discount) and the marker `[SPOS:<key>]` in `remarks`. Once every
   site has its draft, the bill discount is shared on their net totals and set on each draft (`frappe.client.set_value`),
   and each site's applied discounts are checked; a difference blocks the preview.
   No rates are sent: ERPNext prices it with its price list, pricing rules, taxes and GST, and validates it.
3. Read the site's own result: per-line rates and amounts, taxes, net, grand and rounded totals, currency.
4. Check stock of stock items in the configured warehouse.

The preview shows each business's lines, taxes and totals as computed by that business's ERPNext, warnings
(price differs from the cached estimate, insufficient stock) and a per-currency payable total. Drafts have
no accounting or stock effect. A preview hash is computed over every batch's totals.

Closing the review without confirming (button, ✕ or Esc) returns to the cart. A checkout still under review can
also be returned to the cart or cancelled from its transaction page.

### 3. Confirm (`confirm_checkout`)
The cashier takes the payment and confirms the exact preview. The payment is shared
between the businesses in proportion to their invoices; what is not paid must be confirmed as due
([payment-allocation.md](payment-allocation.md)). The server checks the hash (a changed preview must be re-prepared),
records the request id (a double click returns the same result), moves the transaction to **Processing** and
enqueues submission. The POS Counter page follows progress via realtime events and `get_status` polling.

Only one checkout action runs on a transaction at a time (prepare, confirm, back to cart, cancel, cart edits,
retry, preview expiry). A second one arriving while the first is still talking to the business sites is refused
as busy, so it cannot create a second set of drafts or submit a preview that is being rebuilt.

### 4. Submit (background)
Each batch, independently:

1. **Reconcile:** find the invoice on the site by name, else by marker. Already submitted → record it, done.
2. Check the draft's grand total still equals the confirmed total. If not → batch fails, nothing submitted.
3. Submit it on the site. ERPNext posts GL and stock entries under its own rules.
4. Record invoice name, status, totals, taxes, timestamps; log the operation.

A failure of one site does not stop the others.

### 5. Finalise
- Every batch submitted → **Completed**.
- At least one submitted, at least one not → **Partially Completed**.
- None submitted → **Failed**.

The transaction stores all invoice references. The receipt is available as soon as one invoice exists and
says which businesses still have an outstanding invoice.

## The consolidated receipt

Shows Sanvidhi POS branding, transaction id, customer, date/time, cashier, and per business: legal name,
invoice number, its lines, taxes and totals as reported by that site. It states that it is a customer summary
and that **the separate Sales Invoices issued by each business are the legal tax documents**. It does not
replace or change them. Totals are grouped by currency; amounts in different currencies are never added.

## Payments

Taken at confirmation, shared between the businesses and recorded per business. Dues are collected later on **Collect
Dues**. Posting Payment Entries to the business sites is off by default, so the invoices stay outstanding there until
it is switched on. See [payments.md](payments.md) and [payment-allocation.md](payment-allocation.md).

## Returns

From **Returns** (managers): find the sale, pick lines and quantities (never more than sold minus already
returned), create the return transaction (`SPOS-RET-…`, status *Return Pending*), then prepare and confirm
exactly like a sale. Each line is routed to the **site and Sales Invoice it was originally sold on**;
ERPNext's own `make_sales_return` builds the credit note, which is trimmed to the chosen lines and quantities.
The refund is recorded afterwards, up to the money received
that is no longer owed ([payment-allocation.md](payment-allocation.md#12-returns-and-refunds)).

## Guarantees

- The POS never sends rates, taxes or totals to a business site, and never trusts them from the browser.
- One business's items never appear on another business's invoice.
- A transaction is never reported Completed unless every business's invoice was submitted.
- Retries never create a second invoice (see [error-recovery.md](error-recovery.md)).
