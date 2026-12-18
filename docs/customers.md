# Customers across businesses

The cashier selects a customer **once**. The POS then finds or creates that customer on each business in
the cart. Cashiers never see or type a business's customer IDs.

## The model

- **The logical customer** is the POS site's own ERPNext Customer.
- **Its identity on a business** is one `Sanvidhi Customer Mapping` row per business. A unique index on
  (customer, site connection) allows only one.

### Mapping statuses

| Status | Meaning | Used on an invoice? |
|---|---|---|
| Linked | The business's customer ID is known and was verified on that business. | **Yes. This is the only status that is used.** |
| Creating | A create request is in flight. The row is a claim that keeps another request from creating a second customer. | No |
| Outcome Unknown | A create got no clear answer (timeout or 5xx). The customer may or may not exist on the business. | No |
| Failed | The business refused the create (validation), or too many attempts got no answer. | No |
| Needs Verification | The business has a customer who may be the same person. A person has to choose. | No |

Mappings that existed before this feature were migrated as **Linked**. They had a verified ID already.

## Mobile numbers (`utils/phone.py`)

The mobile number is the main identity key. It is always shown as it was typed, but matching uses one
normalised form: digits only, with the country code and no `+`. For example, `919876543210`.

- **Indian mobiles** are recognised with or without `+91`, `91` or a leading `0`, and with any spaces,
  brackets, dots or hyphens. `+91 98765 43210`, `(+91) 98765.43210`, `098765-43210`, `919876543210` and
  `9876543210` are the same number. The number must have 10 digits and start with 6, 7, 8 or 9.
- **Other countries** must be written with `+` or `00` and the country code, 8 to 15 digits in all (E.164).
- **Anything else never matches anyone.** This covers landlines without a code, too few or too many digits,
  and letters.

Remote sites are searched with a pattern that matches the last ten digits however they are formatted. The
results are then compared on the normalised value.

## Matching on one business

Before anything is created, the POS works through these checks in order:

1. **An existing Linked mapping.** The POS checks that the business still has that customer and that it is
   enabled. If not, the mapping becomes Needs Verification.
2. **The normalised mobile number:**
   - exactly one customer with that number and a compatible name: that customer is linked;
   - several customers with that number, or one under another name: **Needs Verification**.
3. **The same name with no mobile number there: Needs Verification.** A name alone never proves who someone
   is, and the POS never creates a second record next to a possible duplicate.
4. **Nobody matches:** the POS creates the customer on that business.

"Compatible" names have the same words, ignoring case and punctuation. A shorter name also counts if all its
words are in the longer one and the first word is the same: "Ravi" and "Ravi Kumar" match, but "Kumar" and
"Ravi Kumar" do not.

A customer with no mobile number is matched only through an existing mapping or by a person's choice.

### Needs Verification

The cashier sees the candidates, by name and mobile number only. They choose **This is the customer** or
**None of these — create new**. Once a mapping needs verification, a person decides, even if a later search
looks conclusive. Replacing an existing Linked mapping with another customer is for managers only.

## Creating on a business

The new customer gets:

| Field | Value |
|---|---|
| `customer_name` | The local name |
| `customer_type` | Individual |
| `customer_group`, `territory` | Taken from that business's **Site Connection**. They are never guessed. If either is missing, the result is *Not configured* and nothing is created. |
| `mobile_no` | The number as typed. ERPNext creates the primary Contact from it. |
| `email_id` | Only if the local customer has one. |

The **address** entered at the counter is never sent to a business. It is stored only on the POS site's
Customer, in the custom field **Sanvidhi POS Address** (`spos_address`), and printed on the receipt.

Creating is allowed only when the connection has **Customer Lookup** and **Allow Creating Customers on This
Site** turned on. Otherwise the result is *Not allowed*.

## Duplicate prevention and concurrency

- **A Redis lock per customer.** Only one set-up of a customer runs at a time, across counters and workers.
  A second counter is told the customer "is being set up by another counter".
- **A claim before the create.** The POS inserts the Creating mapping and commits it before calling the
  business. The database's unique index refuses a second claim.
- **Search before create, every time.** This includes retries.
- **Nothing is merged, overwritten or deleted on a business.**

## When the answer is lost

A timeout or 5xx during the create leaves the mapping **Outcome Unknown**. The next attempt (Retry, the next
cart, or checkout) **searches the business first**:

- if it finds the customer by mobile number and name, it links it, with the source "Created by POS";
- if it finds nothing, it creates the customer, once;
- if the business is still unreachable, the status stays Outcome Unknown.

After 5 attempts without a clear answer the mapping becomes **Failed**, and a manager should check the
business before anyone tries again.

## Each checkout reads the business again

A Linked mapping is trusted only after the business confirmed the customer in **this** checkout:

1. Checkout resolves the cart's customer on each business in the cart, reading the linked customer there.
2. A business's invoice is prepared only when its result is *linked* or *created*, with a customer ID, and that
   ID is still the mapping's.
3. If the read fails, the mapping **stays Linked** (its history is kept) but that business gets no draft:
   - a timeout or 5xx: *Not reachable*, "… could not be reached. Please retry before checkout.";
   - a permission error: *No permission*, "The POS is not allowed to read customers on … A manager must give its
     integration user read access to Customer." A refusal is never taken as proof that the customer exists.
4. The other businesses go ahead. When the business answers again, the same customer is used; nothing is
   created.

The counter's **Retry** does not read again a business that confirmed the customer in the last 2 minutes, so
only the business that is not ready is asked. Checkout always reads every business.

If another counter is setting the same customer up at that moment, every business in the cart is held with "…
is being set up by another counter. Wait a moment and retry."

## Partial failure

Each business is handled on its own:

- a business that worked keeps its mapping;
- Retry handles only what is still missing;
- checkout drafts invoices on the businesses that are ready and blocks only the others, with a friendly
  message such as "Customer setup for SAI is pending. Please retry before checkout."

## Only the businesses in the cart

`customers.prepare_customer(transaction)` and checkout set the customer up only on the businesses that have
items in the cart. The server takes those businesses from the cart and checks them against the POS profile;
it never trusts a list sent by the browser. A cart with only ASFSL items never contacts SAI.

The terminal runs this again whenever the cart's businesses or the customer change.

## Walk-in sales

No customer selected means a walk-in sale. This has not changed.

- Each business uses the **walk-in customer configured on its own connection**.
- The counter shows *Walk-in* (ready) only after the business confirmed that this customer exists there and is
  enabled. A lookup that fails shows *Not reachable* or *No permission*, never Ready. Checkout reads it again.
- Nothing is ever created for a walk-in sale.
- If none is configured, or it no longer exists on the business or is disabled, that business is blocked:
  "No customer selected and SAI has no walk-in customer configured. Ask a manager…". The other businesses
  still go ahead.

## Checkout

`checkout.prepare_checkout` does the following for a sale with a customer:

1. Resolves the customer on the cart's businesses, under the customer lock. Errors are logged and do not stop
   the checkout.
2. For each business, uses only a **Linked** mapping with a customer ID. Any other status holds that business
   (`error_type` = Customer) with a friendly message.

The review shows **Fix customer on …** for those businesses. It retries the set-up, or opens the confirmation
dialog, and then reviews the checkout again. Nothing else in checkout changed.

## What the cashier sees

| Situation | Message |
|---|---|
| Search | One row per person: name, mobile, address, and a chip per business (*Available*, *Will be set up*, *Pending*, *Confirm*). A business that does not answer is named, and the other businesses' results still show. |
| Selected | "Preparing customer records for the businesses in this cart…" |
| Ready | "Customer is ready for checkout." |
| Partly ready | "Customer found. Some businesses still need attention before checkout." The message for each business is shown, with **Retry** and **Confirm customer** where they apply. |
| Not found | "No customer found. Create a new customer below." The typed number or name is filled in. |

The cashier never sees business customer IDs, mappings or technical errors. Managers see the technical
`detail` and, on the Customers page, the IDs and the manual Link/Change tool.

## Selection tokens: no business IDs in the browser

Wherever the counter may choose a business's customer, it gets an **opaque selection token** instead of the
customer's ID (`utils/selection_token.py`):

| Where | Token purpose | Bound to |
|---|---|---|
| A search result found only on businesses (`find_customers` → `sources[].token`) | `select` | user, POS profile, business |
| A candidate to confirm (`prepare_customer`, `resolve_customer_match` → `candidates[].token`) | `match` | user, POS profile, the cart's customer, the cart, business |
| The managers' manual link tool (`search_remote_customers` → `token`) | `link` | user, profile, business |

- The token is encrypted and authenticated with Fernet, using a key derived from the site's encryption key for
  this purpose only. The browser can neither read the customer ID inside nor change it.
- Every token carries the business's customer and expires after **10 minutes**.
- The server refuses a token that has expired, was altered, or is used by another user, with another profile,
  customer, cart, business or purpose. The message never says what was inside.
- `select_customer` and `resolve_customer_match` accept **only** tokens (or `__new__` to create). A bare
  customer ID is refused.
- Candidates show the name and a masked mobile number (`••••••3210`). A search result found only on businesses
  shows its full number only when the cashier searched for that very number.
- **The manual link tool is for managers only:** `search_remote_customers`, `link_remote_customer` and
  `create_remote_customer` refuse anyone else. Managers still see the IDs there, and link with the token.
- Messages a cashier can get name no business customer ID.

## Permissions needed on each business

For the integration user on each business:

| What | Permission |
|---|---|
| Search and verify | **Customer: read** |
| Create | **Customer: create**, and Contact creation, which ERPNext does for `mobile_no` |
| Walk-in sales | The walk-in customer exists and is enabled |

On each **Site Connection**, set:

- Customer Group
- Territory
- Walk-in Customer
- Customer Lookup
- Allow Creating Customers on This Site (only where the POS may create customers)

## API

See [api.md](api.md#apicustomers).

## Rate limits

| Method | Limit |
|---|---|
| `find_customers` | 120 per minute per user |
| `prepare_customer` | 60 per minute per user |
| `create_customer`, `select_customer`, `resolve_customer_match` | 30 per minute per user |

## Logging

Every link, create and verification is written to the integration log:

- **Who:** the user, for verifications.
- **What:** the local customer and the business customer.
- **How:** linked, created or chosen.

Mobile numbers are logged masked, for example `…3210`. Credentials and addresses are never logged.

## Limitations

- **Customer `mobile_no` only.** A business customer whose number is held only on a Contact, not in the
  Customer's `mobile_no`, is not found by mobile. It may be offered for verification by name.
- **The address stays local.** ERPNext addresses need a city and country, which a free-text counter address
  does not reliably give, so the address is not sent to any business.
- **Two searches per business.** Searching and creating run against each business on the request. A slow
  business makes the counter wait up to the connection's timeout when the customer is set up. Search uses a
  shorter timeout.
- **Live connections may need setup.** Connections without a group, territory or walk-in customer show
  *Not configured* or block walk-in sales until a manager sets them up.
