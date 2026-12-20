# stripe2lexware

Export Stripe transactions (payments, refunds, fees, payouts) as CSV files for import into a
**bank account without connection** ("Konto ohne Verbindung") in **Lexware Office** (formerly lexoffice).

Lexware Office has no native Stripe bank connection. Third-party connectors exist but cost a
monthly fee. This tool turns every Stripe transaction into a single line, so Lexware can match
each payment to its invoice — just like a real bank account.

## Quick start

```bash
git clone <REPO-URL> stripe2lexware
cd stripe2lexware
./run.sh                          # creates .env from .env.example and stops
# fill in .env (see "Create the Stripe API key" below), then:
./run.sh --since 2026-01-01 --dry-run   # first run: preview
./run.sh --since 2026-01-01             # first run: export
./run.sh                                # every following run
```

`run.sh` updates the code (`git pull`), creates the virtual environment, installs the pinned
dependencies and starts the export.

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

| Variable | Required | Description |
| --- | --- | --- |
| `STRIPE_API_KEY` | yes | Restricted key, see above |
| `EXPORT_DIR` | no | Folder for the CSV files, default `./export`. Use a synced folder (OneDrive, Nextcloud, …) to run the tool on several computers. |
| `ALLOW_SECRET_KEY` | no | Set to `1` to allow a full secret key. Not recommended. |

## Rules

- Import every generated CSV **exactly once** into Lexware.
- Never delete files in the export folder and never save them in Excel/Numbers — the folder is
  the tool's memory against duplicate exports.
- Don't run the tool on two computers at the same time; let your cloud folder sync first.
- The export files contain customer names and possibly e-mail addresses. Store them like the
  rest of your bookkeeping data (GDPR).
