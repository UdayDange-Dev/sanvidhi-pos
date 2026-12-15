# Cash counter management

A **counter session** tracks the physical cash in one POS counter's drawer, from the opening float to the count at
closing. It is drawer tracking only. It does **not** settle money between businesses
or change anything on a business site.

## Workflow

1. The cashier opens **POS Counter**, picks a POS counter (menu → *Switch POS Counter*) and opens it by
   **counting the drawer note by note and coin by coin** (see [Denomination counting](#denomination-counting)).
   The counted total becomes the **opening cash** (the float). Optional notes; the cashier confirms before the
   session opens.
2. Sales go on as usual. Payment is taken when the sale is confirmed ([payments.md](payments.md)).
   Cash rows are tied to the open session; UPI, card and other non-cash modes are stored but never counted as
   drawer cash.
3. *Cash In* / *Cash Out* record float top-ups, petty-cash expenses, bank deposits and so on, each with a
   reason and an optional reference.
4. *Close Counter* shows the expected cash next to a fresh denomination count. The counted total is the
   **counted cash**; the difference is shown live as *Cash Matched*, *Cash Short* or *Cash Excess*, and closing
   notes are required when it is not zero. Until a note or coin is entered the drawer is shown as *Not counted
   yet*, not as short. A drawer that really is empty can be closed at ₹0 after an extra confirmation. After confirmation the session is submitted and can no longer be
   edited or deleted.
5. A manager reviews the closed session on **POS Counter Management** and marks it reviewed, with notes.

```
Expected Closing Cash = Opening Cash + Cash Sales + Cash From Dues + Cash In − Cash Out − Cash Refunds (+ signed Adjustments)
Variance              = Counted Cash − Expected Closing Cash
```

## Denomination counting

Opening and closing cash are never typed as one amount. The cashier enters how many of each note and coin are in
the drawer; Sanvidhi POS multiplies and adds them up.

- **Denominations** come from *POS Settings → Cash Denominations* (type Note/Coin, value, enabled). Default:
  notes ₹500, ₹200, ₹100, ₹50, ₹20, ₹10 and coins ₹20, ₹10, ₹5, ₹2, ₹1. They are seeded on install/migrate only
  when the table is empty, so your changes are kept. ₹2000 is not active by default; add it as a Note row to
  count legacy notes. A ₹20 note and a ₹20 coin are separate rows.
- **Quantities** must be whole numbers, 0 or more (at most 100,000 per row). Decimals, negatives and text are
  refused, in the browser and again on the server.
- **The server is authoritative.** It validates every row against the enabled denominations, refuses unknown,
  disabled or repeated denominations, recalculates every amount and the total, and refuses the request if the
  total sent by the browser disagrees. The opening/counted cash is always the server's total.
- **Stored on the session:** *Opening Count* and *Closing Count* child tables (Sanvidhi Denomination Count:
  type, denomination, quantity, amount, one row per active denomination, zeros included), *Opening Cash*,
  *Counted Cash*, *Variance* and *Cash Result* (Cash Matched / Cash Short / Cash Excess), with who closed it and
  when. They are frozen when the session is submitted.
- **Changing denominations later** does not touch existing sessions: each count keeps its own rows.

Example opening count: 2×₹500 + 2×₹200 + 3×₹100 + 2×₹50 + 2×₹20 + 5×₹10 + 2×₹5 coin + 5×₹2 + 10×₹1 = **₹1,920**.

Example close: opening ₹1,920, Cash In ₹500, Cash Out ₹200, no cash sales or refunds → expected **₹2,220**.
Counted 4×₹500 + 2×₹100 = ₹2,200 → difference **₹−20 · Cash Short**, so a closing note is required. The
variance is recorded as it is: no movement is created to hide it, and the expected cash is never changed.

## What counts as cash

- A mode of payment counts as drawer cash when its ERPNext **Mode of Payment → Type** is `Cash`. Nothing is
  hard-coded. The result is stored on the payment row (`is_cash`) together with its `counter_session`, so
  later changes to the mode do not rewrite closed sessions.
- **Sales** count while the transaction is Processing, Completed or Partially Completed. **Refunds** (payments
  recorded on a return) count when the return is Completed or Partially Completed. Cash recorded on Failed or
  Cancelled transactions is listed as *not counted* in the session details, never silently added.
- **Cash From Dues** is cash of due collections recorded in the session. An amount a customer still owes is never
  counted, and *Reversed* payments are listed as *not counted*.
- A session cannot be closed while one of its transactions is still Pending or Processing; see
  [Checkouts in progress](#checkouts-in-progress).
- Figures follow the session a payment is linked to, not dates, so a session that runs past midnight, or a
  server in another time zone, does not change them.
- Each payment is stored once, on one transaction and one session, so it cannot be counted twice. Replacing the
  payments of a transaction whose session is already closed is refused.
- The drawer currency is the system default currency. Cash in another currency is refused.

## Checkouts in progress

A checkout under review (*Pending*) or being invoiced (*Processing*) could still become a cash sale, so the
counter stays open until it is resolved. *Close Counter* names each one, with its status and last error, keeps
its button disabled, and links to the transaction. Closing never finishes, returns or cancels a checkout itself.

- **Pending:** on the transaction page, *Return to cart* keeps the items in Held Carts and *Cancel checkout*
  cancels it. Both remove its draft invoices on the business sites, so those sites must be reachable. Then use
  *Check again* in the closing dialog; the count is kept.
- **Processing:** finishes by itself; failures are handled in Invoice Recovery.
- On the POS Counter, closing the review dialog in any way other than confirming returns the checkout to the cart,
  so a review that failed does not stay behind. One left by a closed browser expires after *Preview Expiry*.

## Closing and recording at the same time

Closing, cash movements, recording a payment and confirming a checkout all lock the session row. A payment
saved just before a close is in its figures; one that arrives after it is refused, and the same session cannot
be closed twice. The dialog also sends the expected cash the cashier saw: if cash was recorded on the counter
meanwhile, closing is refused and the dialog shows the new figure. It is compared only, never stored.

## Businesses

The session lists cash per business: sales, dues and refunds. The server shares each payment in proportion to what
the businesses are owed ([payment-allocation.md](payment-allocation.md)); all of it is in this one drawer. Older
payments without a business show as **Not allocated**.

## Checkout gating

A POS counter with **Require Counter Session** (default on), or a POS profile with the same switch, refuses
checkout and cash payments until the cashier has an open session on that POS counter. **Allow Multiple Sessions**
on a POS counter permits more than one open session (for example two cashiers sharing a till); by default only one
is allowed.

## Rules and permissions

| Action | Cashier | Manager | Administrator | Auditor |
|---|---|---|---|---|
| Open / close own counter | ✓ | ✓ (any counter) | ✓ | — |
| Cash In | ✓ | ✓ | ✓ | — |
| Cash Out | up to *Cashier Cash Out Limit* | ✓ (recorded as approver) | ✓ | — |
| Adjustment (signed correction) | — | ✓, also after closing | ✓ | — |
| Review closed session | — | ✓ | ✓ | — |
| View sessions and movements | own | all | all | all, read-only |

- Cash out can never exceed the expected cash in the drawer.
- Records are created only through the counter service. Desk forms are read-only for every role; a direct
  insert, edit, cancel or delete is refused.
- A closed session is a submitted document. Corrections are **Adjustment** movements with a reason. One added
  after closing sets *After Closing* and updates *Post-close Adjustments* and *Adjusted Variance*; the original
  closing figures are never changed.
- Every action writes a `Sanvidhi Operation Log` entry (Counter Opened, Cash In, Cash Out, Cash Adjustment,
  Counter Closed, Counter Reviewed), and both DocTypes track changes.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| Cashier Cash Out Limit | 0 | Largest single cash out a cashier may record. 0 = only managers. |
| Variance Tolerance | 0 | Variances within this amount are not flagged as discrepancies on POS Counter Management. |
| Cash Denominations | Indian notes and coins (above) | Notes and coins offered when counting. Disable a row to hide it; at least one must stay enabled. |

## DocTypes

| DocType | Purpose |
|---|---|
| Sanvidhi POS Counter Session | One opening-to-closing period of a POS counter's drawer. Submittable; the closing summary is frozen on submit. |
| Sanvidhi POS Cash Movement | Cash In, Cash Out or Adjustment against a session. Submitted on creation. |
| Sanvidhi Counter Session Business | Child of the session: cash sales, cash from dues and refunds per business site. |
| Sanvidhi Denomination Count | Child of the session: the opening and closing counts, one row per denomination. |
| Sanvidhi Cash Denomination | Child of POS Settings: the configured notes and coins. |

## API (`sanvidhi_pos.api.counters`)

| Endpoint | Method | Purpose |
|---|---|---|
| `get_terminal_session(terminal)` | GET | The caller's open session on a POS counter (`terminal` = POS counter ID), with live figures, or none. |
| `payment_modes()` | GET | The payment methods of POS Settings in order: `name`, `type`, `is_cash`, `require_reference`. |
| `cash_denominations()` | GET | The enabled notes and coins, in counting order. |
| `open_counter(terminal, denominations, opening_notes?, opening_cash?)` | POST | Open a session. `denominations`: `[{currency_type, denomination, quantity}]`; `opening_cash`, if sent, must equal the counted total. |
| `record_cash_movement(counter_session, movement_type, amount, reason, reference_no?, notes?)` | POST | Cash In, Cash Out or (managers) Adjustment. |
| `close_counter(counter_session, denominations, closing_notes?, counted_cash?, expected_cash?)` | POST | Close with the closing count and freeze the summary. `counted_cash`, if sent, must equal the counted total; `expected_cash`, if sent, must equal the server's current figure. |
| `get_session(counter_session)` | GET | Session, figures, movements and payments. `summary.blocking_checkouts`: checkouts in progress (`name`, `status`, `last_error`); `summary.blocking_transactions` holds their names only. |
| `counter_overview()` | GET | POS counters, open sessions, the first page of closed sessions (`closed`, `closed_more`) and two counts over every closed session in scope: `pending_review` (not yet reviewed) and `discrepancies` (not yet reviewed and beyond the variance tolerance). Cashiers see only their own. |
| `closed_sessions(start=0, page_length=30, only_issues=0)` | GET | Closed sessions, newest closing first, paged `{rows, has_more}` (at most 100 a page). `only_issues=1`: only sessions pending review or beyond the tolerance, filtered on the server. |
| `review_session(counter_session, review_notes?)` | POST | Mark a closed session reviewed (managers). |
