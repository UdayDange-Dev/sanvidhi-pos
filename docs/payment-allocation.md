# Payment allocation and dues

How the money a customer pays is shared between the businesses of one checkout, how unpaid amounts are collected
later, and how payments reach each business's ERPNext. Entering payments at the counter is described in
[payments.md](payments.md).

## 1. Approved policy

- The customer pays one amount. It is shared **in proportion to what is outstanding at each business**. This
  replaces both equal sharing and sharing by the cashier.
- Each business keeps its own Sales Invoice on its own ERPNext site, and that site stays authoritative for it.
- The customer stays responsible for whatever is not paid. A due is **not** a payment: it never appears as money
  received, in the drawer or as a Payment Entry.
- No money moves between businesses. Settlement between them is not part of this app.

## 2. Formula

```
share of a business = amount paid × outstanding of the business ÷ total outstanding
```

| Outstanding A / B | Paid | A gets | B gets | Still due A / B |
|---|---|---|---|---|
| 990 / 10 | 500 | 495.00 | 5.00 | 495.00 / 5.00 |
| 990 / 10 | 999 | 989.01 | 9.99 | 0.99 / 0.01 |
| 990 / 10 | 1,000 | 990.00 | 10.00 | 0 / 0 |
| 3,000 / 2,200 | 4,000 | 2,307.69 | 1,692.31 | 692.31 / 507.69 |
| 3,000 / 2,200 | 2,800 | 1,615.38 | 1,184.62 | 1,384.62 / 1,015.38 |
| 3,000 / 2,200 | 4,800 | 2,769.23 | 2,030.77 | 230.77 / 169.23 |
| 600 / 400 | 500 | 300.00 | 200.00 | 300.00 / 200.00 |

`services/allocation_service.py` is the only place that calculates this. The browser shows what the server returns.
The method name (`Proportional v1`) is stored on every payment.

## 3. Precision and rounding

Amounts are converted from decimals to whole minor units (paise; none for JPY, three digits for KWD). Binary
floating point is never used. Each share is rounded down, and the units left over go one by one to the largest
fractions. Ties go to the larger outstanding amount, then to the connection code. So the shares always add up to
the amount paid, and the same input always gives the same result.

The outstanding amount at checkout is the invoice's rounded total as ERPNext calculated it.

## 4. Caps and redistribution

No business gets more than its outstanding amount. What one cannot take is shared among the others in the same
proportions. If more is paid than everything that is due, the rest is returned as *unallocated* and **the payment is
refused**: the cashier gives the difference back as change. Advances are not created.

## 5. New checkout

1. The review shows the totals calculated by each business.
2. The cashier enters what the customer pays, in one or more methods, without choosing a business.
3. The server returns the allocation: invoice, collected and remaining due per business.
4. If something remains due, the cashier must tick **the amount stays due**. The exact amount is sent with the
   confirmation and compared on the server. A walk-in sale has no one to owe it, so it must be paid in full.
5. Confirming saves the payments and the confirmation together, then submits the invoices.

A payment can be zero: the whole sale is then due. Payment status: *Unpaid*, *Partly Paid* or *Recorded*.

## 6. Collecting dues later

**Collect Dues** (`/desk/spos-dues`) reads the customer's unpaid submitted invoices from every business of the
profile at that moment, including invoices that were not made by the POS. Money the POS has received but not yet
posted is deducted, and so are credit notes not yet set off, so the same due is not collected twice.

On **Record payment** the balances are read again. If anything changed, nothing is saved and the new figures are
shown. A collection is stored as one **Sanvidhi Due Collection** (`SPOS-DUE-…`) with its invoices and payments. The
page lists earlier collections and prints a receipt.

- **A business that does not answer** blocks the collection, because the proportions would be wrong without it. Try
  again, or a manager can leave it out; that is recorded.
- **Reversing** a collection recorded by mistake: managers only, with a reason, while its counter session is open
  and nothing was posted or settled. The rows stay and become *Reversed*.

## 7. Several invoices at one business

The business's share is calculated from the total of its invoices. Inside the business the oldest invoice is paid
first (posting date, then name). Example: A owes 1,800 (older) and 600, B owes 1,600; the customer pays 1,000. A gets
600, all for the older invoice; B gets 400.

## 8. Payment methods

Every method entered (a *tender*) is used completely and split between the businesses by the same rule, so each
business gets exactly its share. One stored payment row is one tender for one invoice; `tender_no` joins the rows of
one tender. The transaction ID of a UPI or card payment is kept on every row. *Due* is not a method.

## 9. Payment Entries on the business sites

**Off by default.** An administrator switches on *Post Payments to ERPNext* per Site Connection, after every method
has a valid account. Only payments recorded while it is on are posted. Older ones never are.

Each payment row becomes one Payment Entry against its invoice, in the background after the invoice exists:
customer, company, mapped Mode of Payment and account, amount, transaction ID, date, and the key `[SPOS:<key>]` in
the remarks. Refunds use type *Pay* against the credit note.

| Posting status | Meaning | Next |
|---|---|---|
| Not Posted | Waiting, or posting is off | Automatic if it was marked for posting |
| Posting | A worker is sending it | — |
| Posted | The Payment Entry exists; its name is stored | — |
| Failed | The site refused it | A manager fixes the cause, then *Post again* or *Link Payment Entry* |
| Outcome Unknown | No clear answer after sending | The site is asked after 3 minutes, before anything is repeated |

**Allocation status** on the transaction page is derived per business: *Pending*, *Confirmed*, *Partially
Completed*, *Recovery Required* or *Reconciled* (every payment settled).

## 10. When one business fails at checkout

The allocation does not change: the share of a failed business stays reserved for its invoice. The successful
business's payments are posted; the others wait until **Retry** creates the invoice. Nothing is moved to another business and
nothing is recorded twice. Until then the payment shows *Waiting for the invoice*.

## 11. Idempotency and recovery

- `request_id` makes a repeated confirmation or collection return the first result.
- Every payment row has its own permanent key. Before creating a Payment Entry the site is searched for that key; an
  existing draft is submitted and a submitted one is recorded.
- A row is claimed and saved before the first call, so two workers cannot send it.
- **Invoice Recovery → Payments not posted to the business** lists failed and uncertain payments.
- **Link Payment Entry** records an entry that was made by hand. The site must confirm that it is submitted, belongs
  to the same customer and invoice, and covers the amount.

## 12. Returns and refunds

A credit note first lowers what the customer still owes that business. Only money that was received and is no longer
owed can be refunded, per business:

```
refundable = the smaller of (credit note, collected + credit notes − invoice − already refunded), never below 0
```

Example: invoice 1,000, paid 600, returned 500. The due was 400, so 400 of the credit clears it and 100 can be
refunded. A return is refused while a payment of that sale is posting or uncertain.

## 13. Cash counter

All cash of one tender is in the drawer that received it, whichever business it is for. *Expected cash* includes
**Cash From Dues**, and the session lists cash per business. A due amount is never counted. Reversed payments leave
the expected cash, and figures of a closed session never change.

## 14. Security and permissions

| Action | Cashier | Manager | Administrator | Auditor |
|---|---|---|---|---|
| Take a payment, leave an amount due | own sales | ✓ | ✓ | — |
| Collect dues | on their profiles | ✓ | ✓ | — |
| See collections | own | all | all | all |
| Correct payments, leave a business out, reverse, settle, post again, link | — | ✓ | ✓ | — |
| Switch posting on | — | — | ✓ | — |

Amounts, balances and shares from the browser are never trusted. Confirmed payments cannot be edited or deleted: a
correction marks the old rows *Reversed* and adds new ones. Credentials stay on the server.

## 15. Troubleshooting

| Message or state | What to do |
|---|---|
| *The balances changed* while collecting | Check the new figures with the customer and record again. |
| A business could not be read | Test its Site Connection. Try again, or a manager leaves it out. |
| Customer not linked on a business | *Set up everywhere* on the Customers page. It only does what is missing and never merges customers. |
| *No valid account for …* | Administrator: *Set Payment Accounts* on the Site Connection. |
| Posting *Failed* | Read the reason in Invoice Recovery, fix it on the business site, then *Post again*. |
| Posting *Outcome Unknown* | Wait 3 minutes; it is checked automatically. Then *Post again*, which looks for the entry first. |
| *More than one Payment Entry carries this key* | Cancel the extra one on the business site, then *Post again*. |
| Wrong amount entered | Not posted or settled: *Correct payments* or *Reverse*. Posted: cancel the entry in that business's ERPNext and have an accountant correct it. |

## 16. Known limitations

- Posting was tested against a simulated site and ERPNext on the development machine, **not** against a real remote site.
- One payment covers one currency. Businesses with different currencies must be sold in separate checkouts.
- Advances and overpayments are not accepted.
- A posted entry can only be cancelled in the business's own ERPNext.
- While posting is off, an invoice stays unpaid on its site although the POS has received the money. Collect Dues
  takes this into account; reports on the business site do not.
- If somebody enters an unposted POS payment by hand on the business site, link it. Otherwise it is deducted twice
  from the due.
- If an invoice never succeeds, its money stays recorded and waiting. Refunding it is a manual decision.
- ERPNext may refuse an entry for an invoice whose payment terms template allocates by term. It then shows as *Failed*.
- Whole-bill discounts and promotions are those of each business's ERPNext and the item discount of the POS. A
  discount shared across businesses is not implemented.
- Settlement between businesses is not implemented.
