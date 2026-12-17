# Discounts

Cashiers apply item and whole-bill discounts themselves. There is no manager PIN, approval step or approval queue.
An administrator decides the limits on the **Sanvidhi POS Profile** (`allow_discount`, `max_discount_percentage`);
cashiers cannot edit a profile. Every amount is calculated on the server and checked against what each business's
ERPNext applied. Code: `services/discount_service.py`.

## Item discounts

From the cart line's **Discount** button: a percentage, or an amount in rupees off the whole line, with an optional
reason. The cashier can edit or remove it there.

| Type | Sent to the business's Sales Invoice Item | Rule |
|---|---|---|
| Percentage | `discount_percentage` | 0–100 and at most the profile maximum. |
| Amount | `discount_percentage = 0`, `discount_amount` (per unit) | At most the line value, and at most the profile maximum as a share of the line. |

ERPNext reads `discount_amount` per unit. The POS divides the line amount by the quantity and rounds down to the
paisa, so the discount never exceeds what the cashier typed. Example: ₹50 off 3 units gives 16.66 a unit, ₹49.98
in total, and the cart shows ₹49.98. The selling price (`price_list_rate`) stays the site's own. ERPNext calculates
`rate = price_list_rate − discount` (`erpnext/controllers/taxes_and_totals.py`, `calculate_item_rate`).

Examples: Pipe A 10 × ₹100 at 10% gives ₹900. Connector B 5 × ₹200 less ₹50 gives ₹950.

## Bill discount

From **Apply Bill Discount** under the cart: a percentage or an amount, with an optional reason. It is applied after
item discounts and before GST.

1. Each business site prices its draft invoice, with the item discounts. Its `net_total` is that business's
   amount after item discounts.
2. A percentage becomes one amount: `round(total after item discounts × % / 100, 2)`. A fixed amount must not
   exceed that total. Both must stay within the profile maximum.
3. The amount is shared between the businesses in proportion to their amounts after item discounts. The split
   uses `allocation_service.share`: minor units, largest remainder, ties to the larger amount and then the site
   name, never more than a business's amount. The shares always add up to the bill discount, and an equal split
   is never used.
4. Each share is set on its draft with `frappe.client.set_value`: `apply_discount_on = "Net Total"`,
   `additional_discount_percentage = 0`, `discount_amount = share`. ERPNext then distributes the share over the
   lines (`distributed_discount_amount`) and recalculates GST on what remains (`apply_discount_amount`,
   `calculate_taxes`).

Example: subtotal 10,000, item discounts 500, eligible 9,500, 5% = 475, taxable 9,025, then GST.

Across two businesses: ₹100 on 900 and 950 gives 48.65 and 51.35.

Setting the discount needs **write** permission on Sales Invoice for the site's integration user. The connection
test warns when the user does not have it; sales without a bill discount do not need it.

## Each business's ERPNext decides the figures

The POS never sends a rate, an amount, a tax or a total. Each site applies its own prices, pricing rules, item tax
templates, HSN/SAC, GST rates, place of supply, CGST/SGST or IGST, accounts and rounding. The review shows what each
site calculated: original subtotal, item discounts, bill discount share, taxable amount, CGST, SGST, IGST, total
tax and invoice total. The amount payable is the sum of those invoices.

After every draft, `verify_sale` compares what the site applied with what the POS asked for:

- every line's discount percentage, or per-unit discount amount;
- no line with a rate below zero;
- the invoice's `discount_amount`, and `apply_discount_on = Net Total`.

Any difference larger than half a paisa blocks the checkout with the reason. The tolerance is half a paisa because
the sites store currency to two decimals. Nothing is adjusted silently. Before submitting, the same check runs
again, together with the existing grand-total check.

A business pricing rule on an item that also has a POS discount blocks that line, which avoids stacking two
discounts. Lines without a POS discount keep the business's pricing rules as before. When the cart preview shows a
scheme on a line, the manual discount is refused there in the first place. A manual bill discount is allowed together
with item schemes, and refused for a business whose invoice has a bill-level scheme. See
[promotional-schemes.md](promotional-schemes.md).

## Payments

Discounts are not payments. Payments are shared on the final invoice totals the sites calculated, with the same
allocation as before. Cash, Card, UPI and Due work as before. Only cash reaches the drawer, and a due stays with the
business that issued the invoice. Payment Entry posting defaults are unchanged.

## Returns

A credit note is made by ERPNext's `make_sales_return`, so it carries the original rates, discounts and tax
treatment. Today's prices and taxes play no part.

ERPNext v16 copies the whole bill discount onto every return, even a partial one. The rolled-back test against
this bench's ERPNext shows it. The POS therefore sets the credit note's `discount_amount` itself:

- partial return: the line's distributed bill discount × returned qty / sold qty;
- last return of a line: what is left of it.

All returns of a sale together give back exactly the discount and GST of that sale. Refunds remain limited to what
was received (`balance_service.refundable`).

## Audit

At confirmation the server writes one **Sanvidhi POS Discount Log** row per discount: cashier, time, transaction,
profile, business, invoice batch, Sales Invoice, scope (Item or Bill), item and quantity, type and value entered,
effective percentage, discount amount, original value, discounted value, currency and reason. Values come from the
site's figures.

Nobody can create these rows by hand, change them or delete them. The controller refuses changes and deletion, and
the DocType grants no create or write rights. Administrators, managers and auditors can read them; cashiers cannot.

## Data

New fields only; no existing record is rewritten.

- Transaction Item: `discount_type`, `discount_value`, `discount_amount`, `line_discount`, `discount_reason`,
  `remote_price_list_rate`, `remote_discount_amount`, `remote_bill_discount`, `remote_net_amount`.
- Transaction: `bill_discount_type`, `bill_discount_value`, `bill_discount_reason`, `item_discount_total`,
  `bill_discount_amount`, `discount_total`.
- Invoice Batch: `gross_total`, `item_discount_total`, `eligible_total`, `bill_discount_amount`.
- DocType **Sanvidhi POS Discount Log**.

Older lines that only have `discount_percentage` are still read and sent as before.
