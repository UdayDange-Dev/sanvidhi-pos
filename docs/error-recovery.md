# Error recovery

## Principle: unknown is not failed

A request that timed out may still have succeeded on the business site. Sanvidhi POS therefore never
"tries again from scratch". Every attempt first **reconciles** with the business site, using a key that never
changes, and only then creates or submits what is truly missing.

- Each invoice batch has an **idempotency key**: UUIDv5 of (transaction UUID, site code, batch type).
- The key is written into the remote invoice's `remarks` as `[SPOS:<key>]`.
- Reconciliation looks the invoice up by its recorded name, then by the marker:
  - submitted → record it as Submitted (no new call),
  - draft → reuse it,
  - nothing → create it.

## Scenarios

| What happened | Result | What to do |
|---|---|---|
| A business site is down, rejects credentials, or validation fails | That batch **Failed**, others continue. Transaction **Partially Completed** (or **Failed** if none succeeded). | Fix the cause, then **Retry**. |
| Timeout during submit | Batch marked Failed and retryable; the invoice may in fact be submitted. | Retry: reconciliation finds the submitted invoice and records it — no duplicate. |
| Worker crashed mid-checkout | Transaction stays **Processing**. | Automatic: `recover_stuck` re-processes it after 15 minutes. |
| Cashier closed the preview without confirming | Remote drafts remain. | Automatic: `expire_stale_previews` deletes them after the preview expiry; the cart returns to Draft. |
| Prices changed on a business site after the preview | Draft total ≠ confirmed total → batch Failed, nothing submitted. | Go back to cart and prepare again. |
| Double click on Confirm / repeated API call | Same request id → same result. A second confirm of a processing transaction does nothing. | — |
| Retry clicked twice / retry while auto-retry runs | Row lock + status claim: only one process submits a batch. | — |
| Two checkout actions on one transaction at once (double click on Review, two tabs, cart edit during prepare, preview expiry while confirming) | A per-transaction lock lets one run; the other is refused with "busy" (the scheduler skips it until its next run). No second draft or invoice is created. | Wait a moment and refresh. |
| A worker crashed or stalled while holding a transaction | Its lock expires after at most 3 minutes; meanwhile the transaction answers "busy". A stalled worker that resumes finds its lock gone, stops before its next request or save, and a "Transaction Lock Lost" entry is logged. | Refresh. Prepare again or retry: drafts and invoices are found on each business site by key first, never duplicated. |
| Payment Entry refused by a business site | Posting **Failed**; the payment stays recorded. | Fix the cause, then **Post again** in Invoice Recovery. |
| No clear answer while creating a Payment Entry | Posting **Outcome Unknown**. | Automatic after 3 minutes: the site is searched for the payment's key first, so no second entry is made. |
| A submitted Payment Entry does not match the payment when read back | Posting **Verification Failed**; the entry's number is kept and nothing automatic repeats it. | A manager checks it on the site, then **Check again** in Invoice Recovery (a new entry only after the wrong one was cancelled there). |
| A business is down while dues are collected | Nothing is recorded. | Try again, or a manager leaves the business out with a reason. |
| A payment was entered on the business site that may be the one the POS received | Invoice is **Reconciliation Required**: nothing is collected or posted for it. | A manager: Invoice Recovery → **Review payments** ([details](payment-allocation.md#17-money-entered-on-the-business-site)). |
| A linked Payment Entry was cancelled on the site | Invoice is **Reconciliation Required**. | **Review payments → Undo link**, then post again or link the new entry. |
| Balances changed between showing and recording dues | Nothing is recorded. | Check the new allocation and record again. |

## Retrying

- **Manual:** Transaction → **Retry Failed** (Sanvidhi POS Manager/Administrator), or the **Invoice Recovery**
  page, which lists every failed batch and stuck transaction with its error.
- **Automatic:** on connections with *Enable Automatic Retry*, failed batches are retried every 5 minutes
  after the back-off, up to *Max Retry Attempts*.
- Only batches that are not Submitted are retried. A Submitted batch is never touched again.

## Audit

Every remote call and state change is written to **Sanvidhi Operation Log**: operation, status, site,
transaction, batch, remote document, HTTP status, duration, safe error message, user. Credentials and request
payloads are never logged. Managers and auditors see the log on the transaction detail page.

## Things Sanvidhi POS will not do automatically

- Cancel a submitted invoice (cancellation policy is an open business decision; use a return).
- Move a failed business's items to another business.
- Settle money between businesses, or move one business's share of a payment to another.
- Decide that a payment on a business site is, or is not, the one the POS received.
- Create a Payment Entry again after somebody cancelled it on the business site.
