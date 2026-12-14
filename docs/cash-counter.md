# Cash counter management

A **counter session** tracks the physical cash in one POS counter's drawer, from the opening float to the count at
closing. It is drawer tracking only. It does **not** settle money between businesses, create Payment Entries,
or change anything on a business site.

## Workflow

1. The cashier opens **POS Counter**, picks a POS counter (menu → *Switch POS Counter*) and opens it with
   the **opening cash** (the float) and optional notes.
2. Sales go on as usual. When a sale is completed, *Record payment* stores what was received per mode of payment.
   Cash rows are tied to the open session; UPI, card and other non-cash modes are stored but never counted as
   drawer cash.
3. *Cash In* / *Cash Out* record float top-ups, petty-cash expenses, bank deposits and so on, each with a
   reason and an optional reference.
4. *Close Counter* shows the expected cash. The cashier enters the **counted cash**; the variance is computed and
   notes are required when it is not zero. The session is then submitted and can no longer be edited or deleted.
5. A manager reviews the closed session on **POS Counter Management** and marks it reviewed, with notes.

```
Expected Closing Cash = Opening Cash + Cash Sales + Cash In − Cash Out − Cash Refunds (+ signed Adjustments)
Variance              = Counted Cash − Expected Closing Cash
```

## What counts as cash

- A mode of payment counts as drawer cash when its ERPNext **Mode of Payment → Type** is `Cash`. Nothing is
  hard-coded. The result is stored on the payment row (`is_cash`) together with its `counter_session`, so
  later changes to the mode do not rewrite closed sessions.
- **Sales** count while the transaction is Processing, Completed or Partially Completed. **Refunds** (payments
  recorded on a return) count when the return is Completed or Partially Completed. Cash recorded on Failed or
  Cancelled transactions is listed as *not counted* in the session details, never silently added.
- A session cannot be closed while one of its transactions is still Pending or Processing.
- Each payment is stored once, on one transaction and one session, so it cannot be counted twice. Replacing the
  payments of a transaction whose session is already closed is refused.
- The drawer currency is the system default currency. Cash in another currency is refused.

## Businesses

The session lists cash per business only where the cashier recorded a payment *for* a business site
(`intended_site`). Everything else is shown as **Not allocated**. Sanvidhi POS does not decide which business a
cash payment belongs to, because that is part of the open payment and settlement decision
([architecture.md §7](architecture.md)).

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

## DocTypes

| DocType | Purpose |
|---|---|
| Sanvidhi POS Counter Session | One opening-to-closing period of a POS counter's drawer. Submittable; the closing summary is frozen on submit. |
| Sanvidhi POS Cash Movement | Cash In, Cash Out or Adjustment against a session. Submitted on creation. |
| Sanvidhi Counter Session Business | Child of the session: cash sales and refunds per business site. |

## API (`sanvidhi_pos.api.counters`)

| Endpoint | Method | Purpose |
|---|---|---|
| `get_terminal_session(terminal)` | GET | The caller's open session on a POS counter (`terminal` = POS counter ID), with live figures, or none. |
| `payment_modes()` | GET | Enabled modes of payment and whether each is cash. |
| `open_counter(terminal, opening_cash, opening_notes?)` | POST | Open a session. |
| `record_cash_movement(counter_session, movement_type, amount, reason, reference_no?, notes?)` | POST | Cash In, Cash Out or (managers) Adjustment. |
| `close_counter(counter_session, counted_cash, closing_notes?)` | POST | Close and freeze the summary. |
| `get_session(counter_session)` | GET | Session, figures, movements and payments. |
| `counter_overview()` | GET | POS counters, open sessions and latest closings (managers, auditors). |
| `review_session(counter_session, review_notes?)` | POST | Mark a closed session reviewed (managers). |
