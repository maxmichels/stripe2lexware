# stripe2lexware

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)

Export Stripe transactions — payments, refunds, fees and payouts — as CSV files for the
**bank account without connection** ("Konto ohne Verbindung") in **Lexware Office**
(formerly lexoffice).

Lexware Office can't connect to Stripe directly. Stripe pays out in batches, so your bank account
only shows one lump sum for many orders, and matching invoices by hand takes ages. Paid
connectors exist, but cost a monthly fee.

stripe2lexware turns every Stripe transaction into its own line. You import the file into a
Stripe account in Lexware, and Lexware matches each payment to its invoice — just like a real
bank account. The account balance in Lexware then equals your Stripe balance.

## Features

- One line per payment and refund, with customer name and order number (e.g. from the
  WooCommerce Stripe plugin) — Lexware can suggest the matching invoice.
- One line per Stripe fee, right after its payment, and one line per payout.
- Payments show up before they are paid out, so you see paid invoices within days.
- **No duplicates:** the export folder is the tool's memory. Already exported transactions are
  never exported again — run it as often as you like, on several computers.
- **Reconciliation on every run:** opening balance + all exports must equal the current Stripe
  balance. Otherwise nothing is written.
- **Fee invoices:** tells you when Stripe's monthly fee invoice is available and checks that
  it matches the exported fee lines.
- Read-only Stripe key, no database, no server, no monthly fee.

## Requirements

- macOS or Linux with Python 3.10+ and Git (Windows: use WSL)
- A Stripe account and Lexware Office (any plan with bank CSV import)

## Quick start

```bash
git clone https://github.com/maxmichels/stripe2lexware.git
cd stripe2lexware
./run.sh                                  # creates .env from .env.example and stops
# fill in .env (see "Create the Stripe API key"), then:
./run.sh --since 2026-01-01 --dry-run     # first run: preview
./run.sh --since 2026-01-01               # first run: export
./run.sh                                  # every following run
```

`run.sh` creates the virtual environment, installs the pinned dependencies and starts the export.
With `AUTO_UPDATE=1` in `.env` it also pulls the latest version from Git first.

**Choosing `--since`:** pick the first day you have **not** booked Stripe payments in Lexware yet.
Any balance that was already in Stripe before that day is stored as the *opening balance*
(`opening_balance.txt`) and excluded from the export.

## Create the Stripe API key

The tool only needs a **restricted key with read-only permissions**. It cannot move money,
issue refunds or change anything in your Stripe account.

> Never use your full secret key (`sk_live_…`). The tool refuses it unless you explicitly set
> `ALLOW_SECRET_KEY=1`.

1. Open the Stripe Dashboard → **Developers** → **API keys**
   (direct link: <https://dashboard.stripe.com/apikeys>).
2. Make sure you are in **live mode** (not sandbox/test mode), otherwise the key cannot see your real transactions.
3. Click **Create restricted key**. If Stripe asks how the key will be used, choose
   **Building your own integration**.
4. Name it e.g. `stripe2lexware (read-only)`.
5. Set **every permission to `None`**, except the following, which you set to **`Read`**:

   | Permission (as shown in the Dashboard) | Level | Permission ID | Used for |
   | --- | --- | --- | --- |
   | Balance | Read | `balance_read` | Balance and balance transactions |
   | Balance Transaction Sources | Read | `balance_transaction_source_read` | Loading the payment/refund/payout behind each transaction |
   | Charges and Refunds | Read | `charge_read` | Customer name, order number, refunds |
   | Payment Intents | Read | `payment_intent_read` | Order number from the WooCommerce plugin |
   | Payouts | Read | `payout_read` | Payout date and ID |
   | Payment Disputes | Read | `dispute_read` | Details of chargebacks, if any |
   | Files | Read | `file_read` | Downloading the fee invoice report |
   | Financial Reports | Read | `report_runs_and_report_types_read` | Checking for new Stripe fee invoices |

   Stripe renames permissions in the Dashboard from time to time (older names: *Charges*,
   *Disputes*, *Report Runs and Report Types*). If a name doesn't match, search for the
   permission ID instead.

   *Financial Reports* only needs **Read** — Stripe allows creating report runs with read access.

6. Click **Create key** and copy the key (`rk_live_…`) right away.
7. Put it into `.env`:

   ```dotenv
   STRIPE_API_KEY=rk_live_...
   ```

**Checking the key:** run `./run.sh --dry-run`. A missing permission shows up as a Stripe
*permission error* that names the missing permission ID and links to the key's edit page. Missing reporting/file permissions only
disable the fee invoice check; the export itself still works.

**Good practice**

- One key per tool and per person, so you can revoke it independently.
- Revoke the key in the Dashboard as soon as you stop using the tool or a computer is lost.
- `.env` is excluded from Git and set to `chmod 600` by `run.sh`. Do not store the key anywhere else.
- Stripe can restrict a key to specific IP addresses. That only helps if you run the tool from a
  fixed IP (e.g. a server), not from a laptop at home.

## Configuration (`.env`)

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `STRIPE_API_KEY` | yes | – | Restricted read-only key, see above |
| `EXPORT_DIR` | no | `./export` | Folder for the CSV files. Use a synced folder (OneDrive, Nextcloud, Dropbox …) to run the tool on several computers, and keep it available offline. |
| `TIMEZONE` | no | `Europe/Berlin` | Time zone for booking dates and months |
| `CURRENCY` | no | `eur` | Stripe balance currency to export |
| `AUTO_UPDATE` | no | off | `1` = `run.sh` runs `git pull --ff-only` before each run |
| `ALLOW_SECRET_KEY` | no | off | `1` = allow a full secret key. Not recommended. |

## Set up Lexware Office

1. **Finanzen → Konten → Konto hinzufügen → Konto ohne Verbindung**, name it e.g. *Stripe*.
2. Run `./run.sh` and import the new CSV via the account's menu → **Umsätze importieren**.
   On the first import, map the columns:

   | Column | Content | Lexware field |
   | --- | --- | --- |
   | 1 | `DD.MM.YYYY` | Buchungsdatum |
   | 2 | Customer name / Stripe | Auftraggeber/Empfänger |
   | 3 | Reference incl. order number and `txn_…` ID | Verwendungszweck |
   | 4 | Amount, decimal comma, no thousands separator | Betrag |

   The file has no header line and uses `;` as separator. Texts are in English
   (`Payment | Order 2929 | txn_…`).
3. Book the lines:
   - **Payments / refunds** → assign to the invoice (Lexware suggests it via amount, name and order number).
   - **Payouts** → *Geldtransit* to your bank account; book the incoming payout on the bank side as *Geldtransit* as well.
   - **Stripe fees** → assign all fee lines of a month to Stripe's monthly fee invoice. Stripe
     invoices from Ireland, so this is usually booked as reverse charge (§13b UStG), e.g.
     *Sonstige Leistungen eines im anderen EU-Land ansässigen Unternehmers 19 % Vorsteuer und 19 % Umsatzsteuer*.
     Check this with your tax advisor.

Note: Lexware shows no balance for accounts without connection. Check the booked balance under
**Buchhaltung → Kontenübersicht** instead — it should equal your Stripe balance (minus the opening balance).

## Stripe fee invoices

Stripe issues a monthly tax invoice for its fees (available by the 10th of the following month).
The API cannot download the PDF, but stripe2lexware checks via Stripe's fee report whether the
invoice exists and compares its total with your exported fee lines:

```
Stripe fee invoices:
  ✱ 2026-11: invoice available – 36,20 (fee lines in exports: 36,20 → ✔ matches)
    Download: https://dashboard.stripe.com/settings/plans-and-fees/invoice-history
```

Reported months are stored in `fee_invoices.txt` in the export folder.

## Rules

- Import every generated CSV **exactly once** into Lexware.
- Never delete files in the export folder and never save them in Excel/Numbers.
- Don't run the tool on two computers at the same time; let your cloud folder sync first.
- If a run reports a difference, don't import anything and find the cause first.

## Security & privacy

- The Stripe key is read-only. Full secret keys are refused by default.
- `.env` is excluded from Git and set to `chmod 600`; export files are created owner-only.
- Customer-provided text is sanitised (no CSV/formula injection when opened in a spreadsheet).
- Dependencies are pinned to exact versions; nothing is upgraded automatically.
- `AUTO_UPDATE=1` runs new code from the Git remote with your API key — only enable it for a
  repository you control (e.g. your own fork).
- The export files contain customer names and possibly e-mail addresses. Store them like the
  rest of your bookkeeping data (GDPR).

## Limitations

- One currency per run (default EUR).
- Manual payouts are exported as one payout line like automatic ones; nothing else changes.
- The order number is read from the metadata keys `order_number`, `order_id`, `Order ID`, `order`
  or from descriptions like `Order 123` / `Bestellung 123`.

## Disclaimer

Not affiliated with Stripe or Lexware. No tax advice. Check the results and how to book them with
your tax advisor. Provided as is, without warranty.

## License

Copyright (C) 2026 Max Michels

stripe2lexware is free software: you can redistribute it and/or modify it under the terms of the
[GNU General Public License v3.0](LICENSE) or (at your option) any later version.
If you distribute a modified version, you must publish its source code under the same license.
