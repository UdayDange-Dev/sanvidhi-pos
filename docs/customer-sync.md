# Unified customer master and customer synchronisation

One customer, known once in the POS, linked to their own customer record on every business that exchanges customers. Business sites stay independent: each keeps its own Customer, and nothing business-specific crosses from one business to another.

The code is in `services/customer_sync_service.py`, built on `services/customer_service.py` (matching, linking and creating on one business). The API is in `api/customer_sync.py`, and webhook checks are in `utils/webhook.py`.

## Model

| Record | Role |
|---|---|
| **Customer** on the POS site | The unified customer the cashier selects. New fields: `spos_mobile_normalized` (indexed, set on every save) and `spos_source` (the business it was imported from). |
| **Sanvidhi Customer Mapping** | One per customer per business. Unique on (customer, business) and on (business, business customer). Empty business-customer IDs are stored as NULL, so mappings still being set up don't collide. Holds the status, the business's customer ID, `synced_values` (name, mobile and email both sides last agreed on), `conflict`, `remote_modified`, `sync_version`, `next_retry_on` and `remote_gstin` (read for duplicate checks only). |
| **Sanvidhi Customer Sync Event** | One change reported by a business, queued once: its key is business + customer + modified time. It is also the manager's list of business customers that could not be matched safely. Statuses: Queued, Processing, Done, Skipped, Needs Verification, Failed, Dead, Resolved. |
| **Sanvidhi Customer Sync Run** | One import or check of one business, with counts: scanned, imported, mapped, updated, skipped, duplicate, conflicts, failed. |
| **Sanvidhi Site Connection** | New fields: `auto_customer_sync`, `auto_customer_sync_since` (set when it is switched on), `webhook_secret` (encrypted), `customer_sync_watermark`, `last_customer_reconcile` and `last_full_customer_reconcile`. |

### Mapping statuses

| Status | Meaning |
|---|---|
| Linked | Usable on an invoice, after checkout reads it on the business again. |
| Pending | Queued for a business, not linked yet. |
| Creating / Outcome Unknown | A create is under way, or its answer was lost. The next attempt looks for the marker first. |
| Failed | Retries are used up, or the business blocks it (for example, creating customers isn't allowed there). A manager retries. |
| Needs Verification | A person decides which customer it is. |
| Unavailable / No Permission | The business didn't answer, or refused to let the POS read customers. Retried with back-off. |
| Disabled | The business disabled its customer. It is never replaced by a new one. |

Only Linked is ever used on an invoice. A stale or unverified mapping is never ready for checkout.

## Which businesses take part

A business takes part when its connection has **Customer Lookup** and **Automatic Customer Sync** switched on. New and changed customers flow between the POS and every taking-part business. A change is pushed to a business only if it happened after that business, and the business it came from, switched automatic sync on. Customers from before that are moved only by a manager's **Bulk sync** of that business, which asks for the business code to be typed.

## Flows

**Business → POS.** These flows never write to the business they read from.

1. **Webhook (optional, fastest).** The business's ERPNext Webhook tells the POS a customer changed.
   - The POS checks the signature, the time window and replay, then queues an event.
   - A background job reads the customer from that business (the payload is never trusted for data) and processes it.
2. **Every 15 minutes:** customers changed since the watermark, minus a 10-minute overlap. This catches webhooks that never arrived.
3. **Daily at 02:30:** every customer. Linked customers the business no longer lists are read once more. Customers really gone become Needs Verification; disabled ones become Disabled. Nothing is deleted.
4. **Sync Customers (manager):** imports a business's customers into the POS. Nothing is pushed anywhere.

Paging uses the connection page size (POS Settings → `sync_page_size`). Each customer is committed on its own, and one failing customer never stops a run.

**POS → businesses**

- A customer created in the POS, or renamed there, is queued for each taking-part business.
- The job runs under the customer's lock and does one of these:
  - finds the customer there by the POS marker, then by mobile number and name, and links it;
  - or creates it, only when nothing there could be the same person and the business allows creation.
- A failure on one business never touches another. Only that business is retried, after 5, 15, 45 and 135 minutes, then at most every 6 hours, up to the connection's **Max Retry Attempts**. After that a manager uses **Retry Failed**.

**No duplicates after a timeout.** A customer the POS creates carries a marker in ERPNext's own `customer_pos_id` field: `SPOS-` + a hash of POS site, customer and business.
- ERPNext doesn't use that field otherwise, and nothing else on the customer is touched.
- A create whose answer was lost becomes Outcome Unknown. The next attempt looks for the marker before it searches or creates.
- Every check of the business also recognises the marker.

## Matching (customer new to the POS)

1. **Normalised mobile number** (`+91 98765 43210`, `91 9876543210`, `09876543210` and `9876543210` are the same). Exactly one POS customer has that number and a compatible name, so it is the same person, unless:
   - their emails differ;
   - their GSTINs differ (compared with the GSTIN the customer has on another business);
   - or that POS customer is already linked to a different customer of this business.
2. Several POS customers with the number, or a different name: **Needs Verification**, with the candidates (masked mobile numbers) for a manager. The manager links one, imports the business customer as a new POS customer, or leaves it unlinked.
3. **A name alone never matches.** A business customer without a mobile number who shares a name with a POS customer needs a manager.
4. **Without a mobile number:** imported into the POS, never linked or pushed to another business (there is no safe way to find them there).
5. A business's configured **walk-in customer** is never imported or linked.

ERPNext customers are never merged.

## What is shared, and what is not

| Shared (logical customer) | How it moves |
|---|---|
| Name | Both ways. The only field the POS ever changes on an existing business customer. |
| Mobile, email | On ERPNext's Contact. A change on either side is **shown to a manager and never written** to a Contact. When creating a customer, the POS sends them as ERPNext's insert expects. |

| Business-specific: never copied between businesses | |
|---|---|
| Customer group, territory | Each business's own configured defaults are used when the POS creates a customer there. A business missing them is **blocked**, not invented. |
| GSTIN, tax ID, tax category, taxes | Stay on each business. GSTIN is read only to detect a possible wrong match. |
| Credit limit, receivable accounts, price lists, addresses, contacts | Stay on each business. The POS address stays on the POS. |

## Conflicts

Each mapping keeps `synced_values`, the name, mobile and email both sides last agreed on.
- A side changed a field when its value differs from those values.
- Only the business changed the name: taken into the POS, then sent to the other businesses.
- Both changed it to different values: nothing is overwritten. The manager sees **last synchronized**, **POS** and **business** values and chooses: keep the POS value (sent to the business) or use the business value (taken into the POS and sent on).
- Mobile or email changed on the business: shown with the same three values, and only acknowledged. The Contact is changed by people, in ERPNext.

## Manager dashboard

**POS Customers → Synchronization** (managers only):
- **Counts:** unified customers, linked, pending, failed, needs review, last check.
- **Businesses:** automatic sync on or off, last check, last run, **Sync Customers**, **Bulk sync**.
- **Sync All Customers** and **Retry Failed**.
- **Needs review:** unmatched business customers with candidates; conflicts with before and after values; failed, disabled or unverified links with **Verify**.
- **Customers:** a searchable table with masked mobile, state on each business, last synced and overall state, plus **Sync Selected** and **History** (links, last synchronized values, activity).

## Security

- Every remote call is made by the server, with the connection's encrypted credentials, HTTPS and certificate checks, no redirects and the connection's timeout.
- Every dashboard endpoint is checked for a manager on the server.
- Cashiers can no longer read the mapping DocType, and their responses never contain business customer IDs.
- Mobile numbers in lists are masked.
- Every manager decision is written to the Operation Log with the user.
- **Webhook** (`/api/method/sanvidhi_pos.api.customer_sync.customer_webhook`). It is open to callers without a login, but accepts a call only when **all** of these hold:
  - the body is 4 KB or less and is a JSON object with `site`, `customer` and `sent_at`;
  - `site` is the code of an enabled connection with Customer Lookup and Automatic Customer Sync on;
  - the `X-Frappe-Webhook-Signature` header is the base64 HMAC-SHA256 of the exact body with that connection's webhook secret;
  - `sent_at` (inside the signed body) is within 5 minutes of the POS's time;
  - the signature hasn't been seen before. Signatures are kept in Redis for 11 minutes, and recording one is atomic across workers.

  Every refusal gets the same HTTP 403 `{"ok": false}`. The reason goes only to the Operation Log, and secrets are never logged.

## Setting up a business (done by that business's administrator)

The POS never configures a business site. On each business:

1. Give the POS integration user **read** on Customer. Give it **create** and **write** too if the POS may create and rename customers there, then switch on **Allow Creating Customers on This Site** on the connection.
2. Set **Customer Group** and **Territory** on the connection (names as they exist on that business).
3. *(Optional, for changes within seconds)* Create an ERPNext **Webhook**:
   - Document type **Customer**, events **after_insert** and **on_update**.
   - Request URL: `https://<pos-site>/api/method/sanvidhi_pos.api.customer_sync.customer_webhook`, method POST, request structure JSON.
   - Turn on **Enable Security** and set a long random **Webhook Secret**. Enter the same secret as the connection's **Webhook Secret** on the POS.
   - JSON body:

     ```json
     {"site": "<connection site code>", "customer": "{{ doc.name }}", "modified": "{{ doc.modified }}", "sent_at": "{{ frappe.utils.now() }}"}
     ```

   - Both sites must use the same system time zone, or `sent_at` must carry a UTC offset. Otherwise calls are refused and the 15-minute check still picks the change up.
4. On the POS connection, switch on **Automatic Customer Sync**. Changes from then on flow automatically. Use **Sync Customers** to import the business's existing customers, and **Bulk sync** only if existing POS customers should be created there.

## Limits

- A customer whose mobile number exists only on a secondary Contact, not the primary one, isn't matched by mobile.
- Webhook times are compared without a time zone unless they carry an offset, so both sites must share one.
- Paging through a business uses offsets. A customer changed during a run may be read twice (harmless) or caught by the next run's overlap.
- Renames are the only change written to a business. Mobile and email changes are reported, never applied.
