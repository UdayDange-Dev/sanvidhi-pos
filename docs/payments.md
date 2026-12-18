# Payments

## Methods

*POS Settings → Payment Methods* lists what the cashier can choose, in order. Defaults: Cash, UPI, Debit Card,
Credit Card and Bank Transfer (NEFT / RTGS / IMPS). They are created on install or migrate only while the list is
empty. Each is an ERPNext **Mode of Payment**; other modes (Cheque, Bank Draft) stay in ERPNext and are not offered.

- **Drawer cash** is decided by the mode's ERPNext *Type*: only `Cash` counts.
- **Transaction ID Required** is on for every default method except Cash.
- *Wire Transfer* was renamed to *Bank Transfer* with Frappe's rename, so old payments keep their record, amount,
  date and session and show the new name.

## Taking payment

1. The cashier reviews the checkout and presses **Take payment**.
2. They enter what the customer pays, in one or more methods. The server shares it between the businesses in
   proportion to their invoices and shows what each one gets ([payment-allocation.md](payment-allocation.md)).
3. If less than the total is paid, the cashier confirms that the customer owes the rest. Walk-in sales must be paid in
   full. More than the total is refused.
4. **Confirm and create invoices** saves the payments and the confirmation in one step, so neither exists without
   the other. The same click arriving twice changes nothing.

**Save for later** keeps the entries while a payment is pending; the checkout stays under review (and expires as
usual). A transaction ID already used for the same method gives a warning.

Unpaid amounts are collected later on **Collect Dues**.

## Two separate facts

| Payment status | Meaning |
|---|---|
| Pending | Started, money not confirmed. The sale cannot be confirmed. |
| Recorded | Received at the counter. |
| Settled | A manager verified that the money reached the business. |
| Failed | The attempt failed. Kept for reference, never counted. |
| Reversed | Replaced by a correction, or its due collection was reversed. Never counted. |

**ERPNext posting** (*Not Posted*, *Posting*, *Posted*, *Failed*, *Outcome Unknown*, *Verification Failed*) says whether a Payment Entry exists
on the business site. It is **off by default** for every connection and never changes the payment status. See
[payment-allocation.md](payment-allocation.md#9-payment-entries-on-the-business-sites).

`Recorded (Not Settled)` is the older name of *Recorded*. It stays stored on old payments and is shown as *Recorded*.

## Settling (managers)

On the transaction or due collection, **Mark as settled** asks for evidence and records who settled it and when. It sends nothing
to a business site and cannot be undone.

- **Cash:** only after its counter session is closed (the drawer was counted) and *Mark Reviewed* by a manager.
- **Other methods:** the bank or settlement report reference is required.

## Corrections, failures and refunds

- **Correct payments** (managers) enters the payments of a sale again. The old rows stay as *Reversed* and the new ones are
  added. It is refused once a payment is settled or posted, or its counter session is closed.
- If an invoice fails, its payments are kept and a retry does not record them again. Cash of a checkout that failed
  completely is listed as *not counted* on the counter session. If a retry completes it after the session was closed,
  the closed figures stay as they are and the session shows the cash, so a manager can record an adjustment.
- Refunds are recorded on the return after its credit notes exist, per business. Only money that was received and is no
  longer owed can be paid back. Only cash refunds leave the drawer.

## Payment accounts per business

*ERPNext Site Connection → Actions → Set Payment Accounts* maps each method to a Mode of Payment and an account **of
that business site**. The list and the suggestions are read from the site; a suggestion is the default account its
own Mode of Payment has for the company. Without one the field stays empty: no account is ever guessed.

Accounts are checked on the business site when they are saved and on every connection test: they must exist, belong to
the connection's company, be enabled, not be a group, use the connection's currency, and have account type `Cash` for
cash or `Bank` for everything else. If the site cannot be reached they are saved as *Not Checked*. The integration user
needs read access to Account and Mode of Payment, which *Accounts User* has.

While *Post Payments to ERPNext* is off, a missing or invalid mapping is only a warning. It can be switched on only when
every method has a valid account; a method without one is then refused at the counter.
