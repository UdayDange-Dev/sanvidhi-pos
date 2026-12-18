# Connecting an ERPNext site

Each business that sells through Sanvidhi POS keeps its own ERPNext site. Sanvidhi POS reaches it only
through that site's REST API, as a dedicated integration user. This guide is for the administrator of a
business site and for the Sanvidhi POS administrator.

## 1. On the business site (done by its administrator)

### 1.1 Integration role (least privilege)

Create one user just for Sanvidhi POS. Do not use Administrator or a person's account.

| What Sanvidhi POS does | DocTypes | Standard ERPNext v16 role that grants it |
|---|---|---|
| Read company, warehouse, price list | Company, Warehouse, Price List | Sales User / Stock User |
| Read items, barcodes, UOMs | Item | Sales User / Stock User |
| Read stock levels | Bin | Sales User / Stock User |
| Read customers | Customer | Sales User / Stock User / Accounts User |
| Create customers (only if enabled on the connection) | Customer, Contact (ERPNext makes the primary Contact from the mobile number) | Sales User (read, write, create) |
| Create, submit and read Sales Invoices and returns | Sales Invoice | Accounts User (no cancel) |
| **Read selling prices** | **Item Price** | **None of the above** — see below |
| **Delete its own unconfirmed draft invoices** (abandoned previews) | **Sales Invoice** | **None of the above** — see below |
| Read promotional schemes (offers on cards and in the cart; optional) | **Pricing Rule** | **None of the above** — see below |

In ERPNext v16, **Item Price** is readable only by *Sales Master Manager* and *Purchase Master Manager*
(which can also edit item masters), and deleting a Sales Invoice is allowed only to *Accounts Manager*.
Don't grant those roles. Instead:

1. Create a role, for example **Sanvidhi POS Integration** (Desk access on).
2. In **Role Permission Manager**, choose DocType *Item Price*, add the role at level 0 with **Read** only.
3. Choose DocType *Sales Invoice*, add the role at level 0 with **Read** and **Delete** only.
   Sanvidhi POS deletes only draft invoices it created for a preview that was abandoned or changed;
   ERPNext itself never allows a submitted invoice to be deleted.
4. Optional, for scheme offers: choose DocType *Pricing Rule*, add the role at level 0 with **Read** only.
   In ERPNext v16 only manager roles that can also edit pricing rules may read them. Never give write access:
   Sanvidhi POS does not change pricing rules or promotional schemes.
5. Give the integration user: *Sales User*, *Stock User*, *Accounts User* and *Sanvidhi POS Integration*.

Until this is done the connection test reports `Missing read access to: Item Price` or
`Missing Sales Invoice permission: delete`.

Narrower custom roles are fine if they cover the table above.

### 1.2 API key

Open the integration user → **Settings → API Access → Generate Keys**. Copy the API key and secret once
and hand them to the Sanvidhi POS administrator through a secure channel. Never by chat, e-mail body or ticket.

### 1.3 What the site must already have

- The **Company** that sells these items.
- A **Warehouse** of that company holding the stock.
- A selling **Price List** with Item Prices for every item sold at the POS.
- A **walk-in Customer** used when the cashier does not choose a customer.
- Optional: a **Sales Taxes and Charges Template** for the company. GST and taxes are always applied by
  ERPNext on the business site; Sanvidhi POS only displays them.

## 2. In Sanvidhi POS (done by a Sanvidhi POS Administrator)

Open **Sanvidhi POS → Site Connections → New**.

| Field | Notes |
|---|---|
| Site Name / Site Code | Display name and a short unique code (e.g. `ASFSL`). The code is part of every idempotency key, so do not reuse a code for a different site. |
| Base URL | `https://erp.example.com` — scheme and host (and port) only. No path, query, user info or fragment. |
| API Key / API Secret | Stored encrypted. Never shown again, never sent to the browser, never logged. |
| Company, Default Warehouse, Selling Price List | Names exactly as on the business site. Verified by the test. |
| Walk-in Customer, Customer Group, Territory | Walk-in Customer: used when no customer is selected; without one, walk-in sales are blocked on this business only. Customer Group and Territory: given to every customer the POS creates there; without both, customers are not created (*Not configured*), nothing is guessed. See [customers.md](customers.md). |
| Sales Taxes and Charges Template | Optional. Passed to ERPNext, which applies it. |
| Update Stock on Invoice | On: the Sales Invoice reduces stock directly (no Delivery Note). |
| Product Sync / Customer Lookup / Invoice Creation | Feature switches. Invoice creation off = items are visible but cannot be sold. |
| Allow Creating Customers on This Site | Off by default. |
| Request Timeout, Max Retry Attempts, Automatic Retry, Retry Backoff | Reliability settings. |

Then press **Test Connection**. It checks, without creating anything:

1. **Transport** — HTTPS, certificate valid, no redirects, the host resolves to a public address.
2. **Authentication** — the key and secret are accepted; reports which user they belong to.
3. **API** — the Frappe API answers and reports its version.
4. **Company** — exists.
5. **Read permissions** — Item, Item Price, Bin, Customer, Sales Invoice.
6. **Invoice permissions** — create, submit and delete (drafts) rights on Sales Invoice (a warning if it cannot be proven
   because the site has no invoices yet).
7. **Warehouse** — exists and belongs to the company.
8. **Price list** — exists, is enabled and is a selling list.
9. **Walk-in customer** — exists.
10. **Promotional schemes** — read access to Pricing Rule. Without it the test passes with a warning: offers are
    shown as unavailable, and each business still applies its schemes at checkout. See `promotional-schemes.md`.

A passed test records the verified host and remote company. Then press **Synchronise Products**.

## 3. Rotating or revoking credentials

- **Rotate:** generate new keys on the business site, paste them into the connection, save. The connection
  goes back to *Not Tested* (invoicing stops) until the test passes again. `credentials_rotated_on` is stamped.
- **Revoke:** press **Revoke Credentials** on the connection. Both fields are cleared and the connection is
  disabled. Also delete or regenerate the keys on the business site.
- **Changing the Base URL, company, warehouse, price list, walk-in customer or tax template** also resets
  the connection to *Not Tested*.

## 4. Private networks and development

By default a host that resolves to a private, loopback or link-local address is refused (SSRF protection),
and this is re-checked on every request.

To allow one, a Sanvidhi POS Administrator adds it to **Sanvidhi POS Settings → Trusted Hosts**.
Plain `http://` is additionally accepted for trusted hosts only when
*Allow plain HTTP for trusted hosts* is on **and** the POS site runs in developer mode. Never enable this in production.

## Payment accounts (optional)

After the connection works, *Actions → Set Payment Accounts* maps each payment method to a Mode of Payment and an
account of this business. The account must be that Mode of Payment's **default account for the company** on the
business site (*Mode of Payment → Accounts*); set it there first. The integration user needs read access to **Account**
and **Mode of Payment** (*Accounts User* has both).

**Collecting dues** reads Customer, Sales Invoice and, for partly paid invoices, **Payment Entry** (read access, also while
posting is off; *Journal Entry* only when one has to be confirmed). *Accounts User* has them. Without this access the
dues of that business cannot be collected.

Payments are sent to these accounts only after an administrator switches on **Post Payments to ERPNext** (default off).
The integration user then also needs to read, create and submit **Payment Entry** (*Accounts User* has this). See
[payment-allocation.md](payment-allocation.md#9-payment-entries-on-the-business-sites).
