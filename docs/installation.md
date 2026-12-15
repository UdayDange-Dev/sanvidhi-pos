# Installation

## Requirements

| Component | Version |
|---|---|
| Frappe Framework | v16 (`version-16` branch) |
| ERPNext | v16 (`version-16` branch) — on the POS site **and** on every business site |
| Python | 3.14 |
| Node.js | 24 |
| MariaDB | 11.8 (or as required by Frappe v16) |
| Redis | as required by Frappe v16 |

Sanvidhi POS is installed only on the **POS site**. Business sites need no app, only an integration user
(see [site-connection-guide.md](site-connection-guide.md)).

## Install

```bash
cd /path/to/your/bench
bench get-app https://github.com/UdayDange-Dev/sanvidhi-pos --branch main
bench --site pos.example.com install-app sanvidhi_pos
bench --site pos.example.com migrate
bench build --app sanvidhi_pos   # only needed in production, where assets are not symlinked
bench restart                    # production (supervisor); in development restart `bench start`
```

`install-app` and every `migrate` run `sanvidhi_pos.setup.install`, which creates the four roles:
Sanvidhi POS Administrator, Manager, Cashier and Auditor.

The app needs the **scheduler** and a **worker** (queues `default` and `long`) running: checkout submission,
automatic retries, recovery of interrupted checkouts, expiry of unconfirmed previews and product sync all
run as background jobs.

```bash
bench --site pos.example.com enable-scheduler
```

## Upgrade

```bash
bench update --apps sanvidhi_pos   # or: cd apps/sanvidhi_pos && git pull
bench --site pos.example.com migrate
bench restart
```

## Uninstall

```bash
bench --site pos.example.com uninstall-app sanvidhi_pos
```

This removes the app's DocTypes and their data from the POS site (take a backup first). It never touches
business sites: their Sales Invoices, customers and credit notes are ordinary ERPNext documents and stay.

## After installing

1. Give users their roles (see [configuration.md](configuration.md)).
2. Connect each business site ([site-connection-guide.md](site-connection-guide.md)).
3. Create a POS Profile and, optionally, POS Counters.
4. Open **Sanvidhi POS** in the Desk sidebar or the Apps screen.
