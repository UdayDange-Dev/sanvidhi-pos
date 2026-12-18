# Promotional schemes

Each business keeps its promotional schemes in its own ERPNext: **Promotional Scheme** documents, which generate
**Pricing Rules** (`PRLE-####`). Sanvidhi POS never creates, edits or overrides them. It reads them so the cashier
can see the offers, and it reads back what each business's ERPNext applied to the invoice. Every price, free
quantity, scheme discount, tax and total comes from the business's ERPNext.

Code: `services/scheme_service.py`, with hooks in `invoice_service`, `checkout_service`, `discount_service`,
`return_service`, `cart_service`, `product_service` and `receipt_service`.

## What ERPNext does (v16.63, checked against the development site)

These behaviours were checked against real ERPNext on the development site with rolled-back transactions. The
POS relies on them and does not reproduce them.

- **Buy X get Y** (product discount) adds a separate row with `is_free_item = 1`. Its rate is `free_item_rate`,
  normally 0. Its `pricing_rules` holds the plain rule name, while the paid row holds a JSON list of rules.
- **Recursive rules:** 22 units of "Buy 10 get 1" give 2 free. A second save does not duplicate the free row.
  The free row disappears when the quantity drops below the threshold.
- Rules are evaluated per row, not across rows. The free item can be a different item from the one bought.
- The free row takes `set_warehouse`, otherwise the item's default warehouse.
- **Precedence:** an Item Code rule wins over an Item Group rule, which wins over a Brand rule. Two equal-priority
  rules for the same item make ERPNext refuse the invoice (`MultiplePricingRuleConflict`). The POS shows that
  refusal.
- **Item price rules** (percentage, amount or special rate) replace a manual line discount.
- **Transaction (bill) rules** set the invoice `discount_amount`. Their Pricing Rule Detail rows have no
  `item_code`. Setting a manual bill discount on such an invoice is reverted by ERPNext to the rule's amount.
- Free rows carry 0 tax.
- `make_sales_return` sets `ignore_pricing_rule = 1` on credit notes. It copies the whole bill discount even onto
  a partial return.

## Supported scheme types

| Scheme | Shown on the product card | Shown in the cart | Applied |
|---|---|---|---|
| Item code, item group (including parent groups) or brand, % off | yes | yes, with the benefit | by ERPNext |
| Amount off each unit | yes | yes | by ERPNext |
| Special price (`Rate`) | yes ("Special price ₹x") | yes | by ERPNext; the saving is not visible as a discount (see *Limitations*) |
| Buy X get Y, same item, recursive or not | yes | yes, free quantity and a hint for the next threshold | by ERPNext, free row read back |
| Buy X get Y, another item | yes | yes | by ERPNext |
| Minimum quantity or amount | in the description | yes | by ERPNext |
| Transaction-level (bill) % or amount | as a bill offer for the business | notice about the manual bill discount | by ERPNext |
| Coupon-code, mixed-condition and "other item" rules | no | only if ERPNext applies them | by ERPNext |

Rules filtered out locally before they are shown: disabled, not selling, another company, outside `valid_from`/`valid_upto`,
or for another price list.

## Product cards

`search_products` adds `offers` and `offers_status` to every product. The rules are read once per business and
cached for 5 minutes (60 seconds after a failure) under `sanvidhi_pos:scheme_rules:<site>:<modified>`. Changing
the connection settings changes the key. The reads are:

- `Pricing Rule` (enabled, selling) with `RULE_FIELDS`;
- the three child tables `Pricing Rule Item Code`, `Pricing Rule Item Group` and `Pricing Rule Brand`;
- the `Item Group` tree, so a rule on a parent group reaches its sub-groups.

Card offers are indications only. What the invoice gets is decided at checkout.

## Cart preview

`sanvidhi_pos.api.checkout.scheme_preview(transaction, refresh=0)` (GET, selling roles) asks each business:

1. The cart lines go to ERPNext's own `apply_pricing_rule`. With them go the customer mapped on that business, the
   connection's company and warehouse, and a document with all the business's lines, so recursive and
   whole-document rules work. **This creates nothing on the site.**
2. The answer gives each line its rules, discount, free item and price list rate. The POS shows those values
   without recalculating them.
3. A second, what-if call checks the next threshold. "Add 3 more to get 1 free" appears only when ERPNext confirms
   it would give more free goods or more discount.

The result is cached for 10 minutes against the cart's signature (lines, quantities, UOMs, customer). A changed
cart is never shown an old preview. **Refresh offers** asks again. A business that cannot answer shows "Offers
unavailable" with the reason; the sale continues.

`apply_pricing_rule` does not evaluate transaction rules. Bill-level offers come from the rules list and are
marked as "if it applies at checkout".

## Discounts and schemes together

**Manual item discount:** blocked on a line where the preview showed a scheme.
- The **Discount** button shows *Scheme applies*. Clicking it names the scheme.
- The server refuses the discount as well (`refuse_manual_discounts`): "Pipe A gets 'Buy 10 Get 1' from ASFSL. A
  manual discount cannot be added to this line: the business's pricing rule replaces it…".
- If a scheme applies at checkout to a line that already has a manual discount, `verify_sale` blocks the checkout
  and names the scheme. The POS never removes the scheme or the discount silently.

**Manual bill discount:**
- Allowed with item-level schemes. The review shows *Item scheme discounts*, *Manual item discounts* and
  *Manual bill discount share* separately.
- Blocked on a business whose invoice gets a transaction-level scheme. Before any share is allocated, the
  checkout stops with: "ASFSL applies its bill-level scheme '₹100 off over ₹5,000'… Remove the bill discount to
  check out with the scheme, or move ASFSL's items to a separate sale."
- If a bill scheme appears only after the discount is set, the checkout is blocked as well.

The bill discount is shared in proportion to each business's amount after item discounts **and item schemes**
(`eligible_total`).

## Checkout: the draft is the authority

When a business's draft invoice is saved, `apply_remote_doc` reads back:

| POS field | From the draft |
|---|---|
| Transaction Item `remote_pricing_rules` | the paid row's `pricing_rules` |
| Invoice Batch `scheme_item_discount_total` | Σ (price list rate − rate) × qty over paid rows with rules |
| Invoice Batch `item_discount_total` | what remains of the item discounts: the manual part only |
| Invoice Batch `scheme_discount_amount` | the invoice `discount_amount` when a transaction rule applied |
| Invoice Batch `bill_discount_amount` | the invoice `discount_amount` otherwise (manual) |
| Invoice Batch `free_items` (Sanvidhi Invoice Free Item) | every `is_free_item` row: item, qty, UOM, warehouse, rule, row name, rate, amount |
| taxes and totals | as before |

The POS never sends a rate, a free row, a tax or a total, and never forces a value.

**Before submitting,** the draft is read again and compared with what the cashier confirmed:

- the free items (item, quantity, UOM, rules) must be identical. Otherwise the batch fails as **Scheme Changed**
  and is not retried automatically. The cashier goes back to the cart and sees the new offer.
- the bill scheme amount and the manual discounts must be identical (`verify_sale`, half a paisa tolerance);
- the existing grand-total check, idempotency key, retry and reconciliation still apply.

**Warehouse verification.** When the connection updates stock, every row, free rows included, must be in the
connection's default warehouse. Otherwise the batch fails as **Warehouse** and nothing is submitted:
"ASFSL put GIFT-X (free) in warehouse Stores - A instead of Counter - A…". The POS sends `set_warehouse` for such
connections (this was already the case before schemes), so ERPNext places free rows there too. A free item whose
own default warehouse differs is caught by this check.

## Review, receipt and history

Per business:
- original subtotal;
- item scheme discounts, with the scheme names on each line;
- manual item discounts;
- bill scheme discount, with the scheme name;
- manual bill discount share;
- free items, as separate "(Free)" rows;
- taxable amount, CGST, SGST, IGST, total tax, invoice total, collected and due.

The receipt adds **Scheme savings** next to "You saved", and the history page shows the same breakdown. The
Discount Log gets `Scheme` rows (scope `Scheme`, `pricing_rule`, `promotional_scheme`) next to the Item and Bill
rows. Those rows are written at confirmation and cannot be edited.

## Returns

The credit note is made by ERPNext's `make_sales_return` on the original invoice of the original business. It
keeps the original rates, discounts and tax. Free rows stay `is_free_item = 1`. Quantities already returned are
counted, so a line cannot be returned twice and never beyond the quantity sold. Free items are credited at their
original rate (normally 0), so they never add to a refund.

| Return | Allowed |
|---|---|
| Any quantity of a sale without free items or bill scheme | yes, as before |
| All paid and all free items of a line | yes |
| Only free items | yes |
| Part of a paid line that earned free items, keeping the free items | **no**: "Pipe A earned free 1 Nos Pipe A… Return the free items in the same return, or return only the free items." |
| Part of a business's items when its invoice had a bill-level scheme | **no**: "…had a bill-level scheme discount ('₹100 off over ₹5,000')… Return every item from ASFSL…" |
| Everything from a business with a bill-level scheme | yes |

The POS does not calculate how much of a scheme to reverse. When ERPNext's credit note would not be safe, the
return is refused and the reason is shown.

## Permissions on each business site

The integration user needs **read-only** access to `Pricing Rule` for the offers on cards and in the cart. Without
it:
- the connection test shows a warning under *Promotional schemes*: "No read access to Pricing Rule. Give the
  integration user read-only access (no write)…";
- cards and the cart show "Offers unavailable";
- checkout still works, and ERPNext still applies the schemes.

The integration user needs no write access to Pricing Rule or Promotional Scheme, and should not be given it.
`apply_pricing_rule` is a whitelisted read method. The item-group tree is read with the existing Item Group read
access.

## Schema (migrated on 2026-12-17)

| DocType | Change |
|---|---|
| Sanvidhi Invoice Free Item (new child table) | `item_code`, `item_name`, `qty`, `uom`, `warehouse`, `pricing_rule`, `remote_item_row`, `rate`, `amount` |
| Sanvidhi Invoice Batch | `scheme_item_discount_total`, `scheme_discount_amount`, section *Free items*, table `free_items` |
| Sanvidhi Transaction Item | `remote_pricing_rules` (Small Text) |
| Sanvidhi Discount Log | scope option `Scheme`; `pricing_rule`, `promotional_scheme` |
| Sanvidhi Product Cache | `brand` |

All fields are additive and default to empty or 0, so existing records are unchanged.

**Migration steps:**
1. Make sure the counter is idle.
2. Back up: `bench --site <site> backup`.
3. Check the archive: `gzip -t`.
4. Run `bench --site <site> migrate`.
5. Run a product sync, so `brand` is filled in the product cache.

The development migration had a backup taken first (`20261217_161525-sanvidhi_localhost-*`, gzip verified), and
12 existing tables were compared before and after with no change.

## Limitations

- **Card offers are indications.** The rules are filtered locally, and only the cart preview and the invoice come
  from ERPNext's calculation.
- **Special price (`Rate`) schemes** replace the price list rate, so ERPNext reports no discount and the POS
  shows no scheme saving for them. The lower price is still charged.
- **Bill-level schemes** cannot be previewed by `apply_pricing_rule`. They are shown as possible offers, and their
  amount is known only from the draft. A sale with a bill scheme can be returned only in one full return per
  business.
- **Partial returns of paid items that earned free goods** need the free goods back in the same return.
- Rules restricted to a customer, customer group or territory are evaluated by ERPNext in the preview and at
  checkout. The product cards do not filter on them.
- **Caches:** the preview and the remembered bill-scheme names live in Redis. After a cache clear, the preview is
  simply asked again. Bill-scheme names fall back to the Discount Log and then to the rule name.
- Rule reads cost one request per business every 5 minutes during product search.
- **Not tested with:**
  - several companies on one business site (the development site has one);
  - India Compliance, which is not installed locally. The fake applies transaction discounts on Net Total, while
    ERPNext's default is Grand Total; the real-ERPNext tests use the real default.

## Manual testing (development site only)

Never on a live business site.

1. On a development ERPNext, create a Promotional Scheme "Buy 10 get 1" (product discount, same item, recursive)
   on a test item, and a 5% price-discount scheme on a second item.
2. In the POS, search the items: the cards show the offers.
3. Add 9 of the first item: the cart shows "Add 1 more to get 1 free". Add one more: "1 free" appears.
4. Try **Discount** on that line: *Scheme applies*, with the scheme name.
5. Apply a bill discount: the review shows item scheme, manual bill share and free items separately. Confirm and
   check the draft on the site: one free row, no duplicates.
6. Return part of the paid quantity without the free item: refused with the reason. Return the free item alone:
   allowed.
7. Remove read access to Pricing Rule from the integration user: the connection test warns, and the cards show
   "Offers unavailable". Checkout still applies the scheme.
