# Testing

## Automated tests (mocked business sites)

The test suite never contacts a real business site. `sanvidhi_pos/tests/fake_site.py` replaces the HTTP
session and DNS resolver with **FakeSite**: an in-memory ERPNext that implements the API calls Sanvidhi POS
makes (list, get, insert, submit, delete, permissions, `make_sales_return`) and behaves like ERPNext where it
matters: it prices invoices itself from its price list, adds 18 % tax, refuses rates sent by the client,
checks stock on submit and supports injected failures (HTTP 500/417, timeout before or after the remote
action, site down). The fake session also asserts that every request uses TLS verification, a timeout, and no
redirects.

Fixtures (`tests/utils.py`) create two fake sites, `ASFSL-T` and `SAI-T`, with an item code that exists on both,
non-stock and unpriced items, customers, test users for each role, and a POS profile.

Enable tests on a **development** site once:

```bash
bench --site sanvidhi.localhost set-config allow_tests True
```

**Do not run the tests on a site while its counter is in use.** Every test clears the site's Redis cache. Checkout locks
survive that (`persistent_cache_keys` in `hooks.py`), but real sales can make a test fail with "Record has changed since
last read", and open pages become slow. Use a separate test site.

Run everything, or one module at a time (recommended on machines with little memory):

```bash
bench --site sanvidhi.localhost run-tests --app sanvidhi_pos
bench --site sanvidhi.localhost run-tests --module sanvidhi_pos.tests.test_checkout
```

| Module | Tests | Covers |
|---|---|---|
| `test_security` | 26 | SSRF (private/reserved addresses, IP literals, smuggling patterns, DNS rebinding at request time), HTTP only for trusted hosts in dev mode, secrets encrypted at rest, never returned, only in the Authorization header, never logged, credential rotation and revocation, URL change forces re-test, role checks on every API, allowed HTTP verbs, cashier isolation and profile assignment, auditor read-only, input validators. |
| `test_connections` | 12 | Successful test that creates nothing remotely, invalid credentials, timeout, unreachable site, wrong company/warehouse, missing read permission, missing draft-delete permission, Administrator-account warning, disabled/untested sites refused for invoicing, operation log, settings change resets status. |
| `test_products` | 11 | Aggregation of both sites, same item code as two products, price and stock from the site, missing price not invented, search/filters/pagination, permitted sites only, barcode, resync, live refresh, an unavailable site does not break others, sync pagination. |
| `test_cart` | 14 | Multi-site cart keeps identity, browser prices ignored, quantity merge, UOM conversion, invalid lines, discount limit, disabled site, edit only while Draft, hold/restore/discard; customer mapping per site and verified, never silently replaced, likely duplicates refused, create when absent, unmapped customer blocks that site. |
| `test_checkout` | 20 | Single- and multi-site invoices, receipt, one and several site failures, retry of only the failed site without duplicates, timeout after submit and on draft insert reconciled, site down at prepare, duplicate confirm, preview hash, price change after confirm not submitted, stock shortage, back-to-cart/cancel delete drafts, completed transaction not cancellable, recovery of stuck processing, audit records. |
| `test_payments` | 29 | Default methods and the Wire Transfer rename, payments shared at confirmation, split payments, transaction IDs, pending and failed payments, retries and repeated confirmation record nothing twice, settling (managers only, cash after a reviewed session), posting status separate, corrections logged, refunds, account mapping validated per company with no guessed account. |
| `test_allocation` | 11 | The calculation alone: the approved examples, rounding, caps and redistribution, currencies with 0 and 3 decimals, several tenders, oldest invoice first, random amounts that must always add up, the derived allocation status. |
| `test_dues` | 32 | Sales with a due, walk-in paid in full, the confirmed due amount, collecting across businesses, changed balances, repeated requests, a business that does not answer, reversal, refunds, cash from dues in the drawer counted once (card and UPI never), no collection after the counter is closed, customers on every business, permissions. |
| `test_posting` | 20 | Payment Entries: off by default, only payments recorded while on, created once after timeouts, failures and recovery, refunds, linking an entry made by hand; a receipt, a refund and the list query of the review against the ERPNext of the development site, rolled back. |
| `test_reconciliation` | 35 | Money entered on a site: possible duplicate, separate, not identified, cancelled, linked, undone, Journal Entry, refund; every reason a business stops a collection; leaving out by managers only; currencies; posting over unknown entries; roles; records that cannot be edited; two decisions at once; number of requests; the approved examples. |
| `test_two_sites` | 6 | Two sites as separate HTTP servers with their own port, credentials, company, customers, modes, accounts and numbers: a sale, dues and posting stay apart; one server off and back; broken connection; timeout; equal document numbers. **Simulated sites, not ERPNext.** |
| `test_discounts` | 24 | Item discounts as % and fixed ₹ (the spec examples, limits, negative and invalid input, the server recalculates, Amount lines never merge); whole-bill discount after item discounts and before GST, never above the eligible amount, applied once, shared between businesses in proportion with a deterministic residual; CGST/SGST, IGST and exempt items; a site that calculates differently blocks confirmation; payments on the discounted totals; partial and full returns carry a proportional share only; discount log written at confirm and not editable; item, bill, multi-rate GST, inclusive tax and partial-return discounts against the ERPNext of the development site, rolled back. |
| `test_schemes` | 26 | Promotional schemes: buy X get Y read back from the site, recorded and shown, a free item of another product, recursive schemes with a next-threshold hint only when the site confirms it, preparing again never duplicates free rows, a free row in another warehouse blocks the checkout, free items changed after confirmation stop submission; threshold, expiry, customer group, item group, brand and warehouse eligibility, offers on product cards, equal-priority rules blocked with the site's reason, businesses independent; manual item discount refused on a scheme line with the scheme name and no false block elsewhere, manual bill discount alongside item schemes shown separately, refused against a bill-level scheme, one business's bill scheme leaves the other alone; free rows carry no tax under CGST/SGST, IGST, exempt and mixed rates; partial paid returns keeping free items blocked, free-only and full returns allowed, bill-scheme sales return only in full, sales without free items still return in part; without Pricing Rule access offers are unavailable and checkout still applies schemes, the connection test warning, preview access; against the ERPNext of the development site, rolled back: preview arguments, free rows and the manual-discount conflict, and a bill-level scheme recognised and its discount put back. |
| `test_customers` | 70 | Mobile normalisation (+91, 91, leading 0, formatting, international with + or 00, invalid numbers) and name compatibility; local create needs name and a valid mobile, keeps the address locally, reuses a same-mobile same-name customer and refuses another name; search by mobile in any format, partial digits and name, found on one business, on both (one result), local plus linked (one result), not found, an unreachable business reported, same name without a number never grouped, one number under two names kept apart, selecting a business-only customer; creation on both with the connection's group and territory and no address sent, reuse on one and create on the other, repeat does nothing, missing group/territory, permission refused, rejected create, timeout before and after the change (found, not duplicated), still down stays unknown, attempt limit, a held customer lock, the database's unique claim, a claim left by another request searches first; Needs Verification for a number under another name, several matches and same name without a number, a person chooses or creates, a vanished linked customer, a cashier cannot replace a link; checkout uses only Linked mappings; cart scope (one business is not even asked), partial failure keeps what worked, no business IDs for cashiers, ensure_customer with a cart; walk-in per business, missing or unusable walk-in blocks that business only; each invoice gets that business's customer, an unresolved business gets no draft until a person decides. |
| `test_customer_sync` | 53 | Unified customer master: matching rules (one mobile and a compatible name links; several, another name, another email, another GSTIN or already linked there needs a manager; a name alone never links), conflict rules and back-off; initial import from each business (historical customers pushed nowhere, walk-in never imported, idempotent, without a GSTIN field, business down); customers created in ASFSL, SAI and the POS reaching the others once, with only the shared values and each business's own group and territory; renames both ways (only the name is ever written), mobile changes from ERPNext flagged not applied, both-sides conflicts with last / POS / business values settled either way; disabled and deleted business customers flagged, never deleted; incremental check reads only changes and recovers a missed webhook; full check pages; partial failure retries only the failed business; permission denied; timeout after create resolved by the `customer_pos_id` marker without a duplicate; bounded retries then Retry Failed; concurrent set-up; dead events; the same change processed once; webhook signature, unknown business, stale and future time, malformed and oversized bodies, replay; manager-only endpoints, cashiers cannot read mappings or see business IDs, masked mobiles, bulk sync confirmation; checkout still reads a synced link, Pending is never invoiced, walk-in never created. |
| `test_returns` | 7 | Routing to the original site and invoice, quantity limits and duplicate prevention, original must be completed, foreign lines refused, unsubmitted site lines not returnable, returns disabled on profile, full return. |
| `test_counter` | 34 | Opening and input validation, duplicate active session prevented, cash in and cash out, cash out needing a manager when the cashier limit is 0, cash sales counted and non-cash excluded, no double counting, unallocated cash not split between businesses, checkout refused without an open session (POS counter and profile switches), cash on a failed checkout not counted, refunds, expected closing balance and variance, notes required only on a variance, close blocked while a checkout is in progress, closed session immutable, corrections as adjustment records, role permissions, direct inserts refused, audit history, multiple POS counters and cashiers, partial-checkout recovery leaves a closed session unchanged. |

| `test_denominations` | 22 | Opening count with all denominations and the spec example, zero quantities, negative/decimal/text rejected, server recalculates and refuses a mismatched browser total, unknown/disabled/duplicate denominations, configurable set (₹2000 legacy), duplicate opening refused, closing expected from the ledger, exact match, short and excess with note required and no artificial adjustment, Cash In/Out/refunds, UPI, card and failed payments excluded, payment counted once, another cashier, a user without a POS role and a cashier not assigned to the counter all blocked, manager review of the breakdown, closed count immutable, audit log. |

The mobile layout of the counting dialogs (390px) is checked in a browser run, not by these tests.

| `test_dashboard` | 9 | Only confirmed checkouts count as transactions, dated by confirmation (a cart from yesterday confirmed today counts today); sales dated by invoice submission with credit notes deducted; partial-checkout and recovery counts; cash variances pending review; open counters and every figure scoped to the cashier; no credentials in the response. |
| `test_pagination` | 14 | Paging helpers clamp input; transactions, recovery queue (both sections, totals, unknown section), returnable sales and closed sessions page newest first with no overlap or gap, filters and search apply before paging, past-the-end and empty pages, cashier scope, role checks, issue filter and overview counts over every closed session. |
| `test_concurrency` | 7 | A second prepare, a cart edit, confirm, back-to-cart, cancel or discard arriving while a prepare is talking to a business site is refused; a second confirm during submission and a second retry are refused; one draft and one invoice per site afterwards; the lock is released after success and failure; preview expiry skips a transaction in use and re-checks its state under the lock. |
| `test_lock_heartbeat` | 9 | Against real Redis: the lock outlasts the longest remote call; it is renewed immediately before every request; an action longer than several lock lifetimes keeps it; after the lock expires and another worker takes it, no further request is sent, the successor's lock is neither renewed nor released, and the loss is logged without the token; Redis failing during renewal stops the action; expiry after the last request is logged, not raised; a failing audit log does not hide the loss; a crashed worker's lock expires and recovery replaces drafts without duplicates. |

All **491 tests** pass (Frappe 16.65.0, ERPNext 16.63.0, Python 3.14).

## Acceptance run against real ERPNext (development only)

`dev/acceptance_loopback.py` runs the 15 acceptance steps against a real ERPNext v16 over HTTP. The development
site is used as both the POS site and, through its own REST API, as two business sites bound to two different
companies. It creates demo data on that site (a second company, items, stock, customers, an integration user
with a read-only Item Price role) and refuses to run unless developer mode is on.

```bash
cd frappe-bench/sites     # with `bench start` running
../env/bin/python ../apps/sanvidhi_pos/dev/acceptance_loopback.py sanvidhi.localhost http://sanvidhi.localhost:8005
```

It checks: both connections test successfully; products come from both sites with their own prices; a
five-line cart from two businesses produces two submitted Sales Invoices in two companies; references and the
consolidated receipt; a simulated failure (wrong credentials on one site) gives *Partially Completed*; retry
completes only the failed site with no duplicate invoice; a return creates credit notes against each original
invoice. Last run: **15/15 steps passed**.

## Manual checks

After UI changes, open each page as a cashier, a manager and an auditor:
POS Home, POS Counter, POS Counter Management, Products, Customers, Transactions (and a detail view), Invoice Recovery, Returns.

For promotional schemes, follow the manual steps in [promotional-schemes.md](promotional-schemes.md#manual-testing-development-site-only)
on a development ERPNext only, never on a live business site. Check product cards with offers, the cart with a
free item and a threshold hint, the locked **Discount** button, the bill-scheme notice, the review with free rows
and the scheme breakdown, the receipt, the transaction detail and the returns page with free items, at 1440,
1366, 1024, 768, 390 and 360 px.
