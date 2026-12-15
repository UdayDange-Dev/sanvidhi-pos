# Dashboard and workspace

The POS Home page (`/desk/sanvidhi-pos-home`) is the operational dashboard.
The Sanvidhi POS workspace (`/desk/sanvidhi-pos`) and its sidebar group the
same pages for navigation.

## Who sees what

| Viewer | Figures shown |
|---|---|
| POS Manager, POS Administrator, POS Auditor, System Manager | All counters and cashiers ("All counters") |
| POS Cashier | Only their own checkouts, counter sessions and operations ("Your activity") |

Links and tiles are hidden when the viewer's role cannot open the page, but
hiding is only a convenience: every page and API checks permissions on the
server.

## KPI definitions

"Today" is the site's own date (System Settings time zone), from 00:00 up to,
but not including, 00:00 the next day.

| Card | Meaning |
|---|---|
| Today's Sales | Sum of Sales Invoices submitted today on the business sites, per currency, with credit notes (returns) deducted. Figures are as calculated by each business's ERPNext. Not settlement, not consolidated revenue. |
| Today's Transactions | Checkouts **confirmed** today (Processing, Completed, Partially Completed or Failed). Draft carts and returns are not counted. The sub-line shows how many completed. |
| Open POS Counters | Counter sessions open now. |
| Pending Invoice Recovery | Invoice operations that failed and are waiting for retry (any date). |
| Partially Completed | Checkouts where at least one business was invoiced and another was not (any date). |
| Failed Operations | Operation Log entries with status Failed created today. |
| Cash Short / Excess | Closed counter sessions still pending manager review whose variance is outside the tolerance in POS Settings. |
| Connected Businesses | Enabled site connections whose last connection test succeeded, out of all enabled ones. |

A card turns red or amber with a word ("Needs retry", "Action needed",
"Review needed") so status never relies on colour alone.

## Sections

- **Quick Access**: the pages used most, with counts where they are exact.
- **Today's Invoices by Business**: per business and currency: invoices / credit
  notes, sales, and net after returns.
- **Connected Businesses**: connection status, last test, last sync, invoicing on/off.
  Credentials are never sent to the browser.
- **Recent Transactions**: the last 8 non-draft transactions.
- **Workspace**: Operations, Counter & Cash Management, Integrations,
  Administration and Reports link groups.

## Design system

All Sanvidhi POS pages (POS Home, POS Counter, Transactions, Product Browser,
Customers, Returns, Invoice Recovery, POS Counter Management) share one set of
styles in `public/css/sanvidhi_pos.css` and helpers in
`public/js/sanvidhi_pos/common.js` (`page_head`, `section`, `kpi_card`,
`tile`, `link_group`, `panel`, `table`, `empty_state`, `can`, `desk_url`).
Pages keep Frappe's own page header (title, actions, "Go to" menu); their
bodies use:

- `.spos-stack`: the page body, with 16 px between blocks.
- `.spos-split` (main + side, 2:1) and `.spos-split.is-master` (list + detail,
  1:2), which stack below 992 px.
- `S.panel(...)`: a card with a title row, an optional count badge and tools.
- `S.table(...)`: every data table. Each cell carries its column label. A table
  never scrolls sideways: when it does not fit its own box (a side panel, a
  tablet, a phone) `common.js` switches it to stacked rows of "label  value"
  lines. This follows the space the table actually has, not the window width.
- `.spos-toolbar`: filters; full-width controls on phones.

On tablets and phones the POS Counter page shows a "Cart · n" button in the
header that jumps to the cart below the products. Tokens: spacing
4/8/12/16/24 px, radius 10 px (cards) and 6 px (controls), page title
20 px/600, section titles 12 px uppercase, table rows 40 px. Layout breakpoints:
1200 px (KPI grid 4 → 2 columns), 992 px (side-by-side sections stack),
640 px (phone spacing, full-width header actions). KPI values scale to the
card width so long amounts stay readable.
