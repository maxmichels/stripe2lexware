#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Max Michels
#
# This program is free software: you can redistribute it and/or modify it under the terms of
# the GNU General Public License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version. It is distributed WITHOUT ANY WARRANTY;
# see the LICENSE file or <https://www.gnu.org/licenses/> for details.
"""
stripe2lexware – export Stripe transactions as single-line bank transactions
for the CSV import of Lexware Office ("Konto ohne Verbindung").

The Stripe account in Lexware is kept like a bank account whose balance equals
the Stripe balance (available + pending).

How it works (run as often as you like, e.g. every 2–3 days; no local database):
  1. Reads all previous CSV files in the export folder and collects the Stripe
     transaction IDs (txn_...) they contain. The export folder is the tool's
     memory – keep it in a synced folder to use the tool on several computers.
  2. Fetches all Stripe balance transactions that are not in the folder yet,
     including those that have not been paid out.
  3. Writes ONE new CSV file:
       - one line per payment/refund (gross amount, order number in the reference)
       - one line per payout (book it as a transfer to your bank account in Lexware)
       - one line per fee, directly after its transaction (same txn ID)
  4. Reconciliation: opening balance + sum of all export files must equal the
     current Stripe balance. Nothing is written if it doesn't.
  5. Checks whether new monthly Stripe fee invoices are available and compares
     their total with the exported fee lines.

Rule: import every generated file exactly once into Lexware. Never delete files
in the export folder and never save them with Excel/Numbers.

Requires: pip install -r requirements.txt
Config:   .env with STRIPE_API_KEY=rk_live_... (restricted, read-only key) – see README.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent
LOOKBACK_DAYS = 45  # how far before the last export the tool re-checks for new transactions

# Files in the export folder (legacy German names from early versions are still read)
OPENING_FILE = "opening_balance.txt"
OPENING_FILE_LEGACY = "startsaldo.txt"
FEE_DIR = "fee_invoices"
FEE_MARK = "fee_invoices.txt"
FEE_MARK_LEGACY = "gebuehrenrechnungen.txt"

ORDER_RE = re.compile(r"(?:order|bestellung)\s*(?:no\.?|nr\.?)?\s*#?\s*(\d+)", re.IGNORECASE)
TXN_RE = re.compile(r"\btxn_[A-Za-z0-9]+")
OWN_TXN_RE = re.compile(r"\|\s*(txn_[A-Za-z0-9]+)\s*$")  # the ID always ends the reference field
FEE_NAME = "Stripe Payments Europe Ltd."
PAYOUT_NAME = "Payout to bank account"

LABELS = {
    "charge": "Payment", "payment": "Payment",
    "refund": "Refund", "payment_refund": "Refund",
    "adjustment": "Adjustment", "dispute": "Dispute",
    "payout": "Payout", "payout_cancel": "Payout cancelled",
    "payout_failure": "Payout failed",
}

FEE_REPORT = "all_fees.vat_invoice_v2.summarized.2"
FEE_URL = "https://dashboard.stripe.com/settings/plans-and-fees/invoice-history"
TOTAL_COLS = ("amount", "total_amount", "total", "gross_amount", "gross", "fee_amount", "net_amount", "net")


# ---------------------------------------------------------------- configuration

TZ = ZoneInfo("Europe/Berlin")
CURRENCY = "eur"


def configure() -> None:
    """Read optional settings from the environment (after .env has been loaded)."""
    global TZ, CURRENCY
    TZ = ZoneInfo(os.environ.get("TIMEZONE") or "Europe/Berlin")
    CURRENCY = (os.environ.get("CURRENCY") or "eur").lower()


# ---------------------------------------------------------------- helpers

def to_local(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TZ)


def fmt_date(ts: int) -> str:
    return to_local(ts).strftime("%d.%m.%Y")


def fmt_amount(cents: int) -> str:
    """Cents -> German number format as expected by Lexware, e.g. -1234 -> '-12,34'."""
    return f"{Decimal(cents) / 100:.2f}".replace(".", ",")


def parse_amount(s: str) -> int:
    """'-12,34' / '1199' / '-43,8' -> cents."""
    return int((Decimal(s.strip().replace(".", "").replace(",", ".")) * 100).to_integral_value())


_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_FORMULA_START = ("=", "+", "-", "@", "|", "%")


def clean(text) -> str:
    """Make external text (customer name, description) safe for CSV:
    remove control characters/line breaks and strip formula prefixes (=, +, -, @ …),
    so the file never executes formulas when opened in Excel/Numbers."""
    text = _CTRL_RE.sub(" ", str(text or "")).strip()
    while text.startswith(_FORMULA_START):
        text = text[1:].lstrip()
    return text[:200]


def g(obj, key, default=None):
    """Safe access to dicts (Stripe objects are converted to dicts beforehand)."""
    if not isinstance(obj, dict):
        return default
    val = obj.get(key, default)
    return default if val is None else val


def order_ref(*objs) -> str | None:
    """Order number from metadata (e.g. WooCommerce Stripe plugin) or from the description."""
    for o in objs:
        meta = g(o, "metadata", {}) or {}
        for key in ("order_number", "order_id", "Order ID", "order"):
            if meta.get(key):
                return clean(meta[key])
    for o in objs:
        m = ORDER_RE.search(g(o, "description", "") or "")
        if m:
            return m.group(1)
    return None


def payer_name(charge) -> str:
    bd = g(charge, "billing_details", {}) or {}
    meta = g(charge, "metadata", {}) or {}
    return clean(g(bd, "name") or meta.get("customer_name") or g(bd, "email")
                 or meta.get("customer_email")) or "Stripe customer"


# ---------------------------------------------------------------- core logic

def txn_row(t) -> dict:
    """One CSV line for a Stripe balance transaction (gross amount, fee excluded)."""
    ttype = g(t, "type")
    src = g(t, "source")
    tid = g(t, "id")

    if ttype in ("payout", "payout_cancel", "payout_failure"):
        po_id = g(src, "id") or (src if isinstance(src, str) else "")
        when = g(src, "arrival_date") or g(t, "created")
        return {"ts": when, "name": PAYOUT_NAME,
                "ref": f"{LABELS[ttype]} {po_id} (transfer) | {tid}",
                "amount": int(g(t, "amount", 0))}

    charge = pi = None
    if ttype in ("charge", "payment"):
        charge = src
        pi = g(charge, "payment_intent")
    elif ttype in ("refund", "payment_refund"):
        charge = g(src, "charge")
        pi = g(charge, "payment_intent")

    order = order_ref(charge, pi, src)
    parts = [LABELS.get(ttype, ttype)]
    if order:
        parts.append(f"Order {order}")
    desc = TXN_RE.sub("", clean(g(t, "description", "")))  # never copy foreign txn IDs
    if desc and not (order and order in desc):
        parts.append(desc)
    parts.append(tid)
    return {"ts": g(t, "created"), "name": payer_name(charge) if charge else "Stripe",
            "ref": " | ".join(parts), "amount": int(g(t, "amount", 0))}


def build_rows(txns) -> list[dict]:
    """All lines of one export: one line per transaction, each fee as its own line right after it."""
    rows = []
    for t in txns:
        if g(t, "currency", CURRENCY) != CURRENCY:
            raise ValueError(f"Transaction {g(t, 'id')} is not in {CURRENCY.upper()} – please check manually.")
        amount, fee, net = int(g(t, "amount", 0)), int(g(t, "fee", 0)), int(g(t, "net", 0))
        if amount - fee != net:
            raise ValueError(f"Transaction {g(t, 'id')}: amount, fee and net don't add up.")
        row = txn_row(t)
        row["seq"] = 0
        rows.append(row)
        if fee:
            order = re.search(r"Order \S+", row["ref"])
            ref = "Stripe fee" + (f" | {order.group(0)}" if order else "") + f" | {g(t, 'id')}"
            rows.append({"ts": row["ts"], "name": FEE_NAME, "ref": ref, "amount": -fee, "seq": 1})

    # chronological; each fee directly after its transaction
    rows.sort(key=lambda r: (r["ts"], r["ref"].rsplit("| ", 1)[-1], r["seq"]))
    return rows


# ---------------------------------------------------------------- export folder = memory

def read_exports(export_dir: Path):
    """-> (exported txn IDs, sum of all amounts in cents, latest date)."""
    ids, total, latest = set(), 0, None
    if export_dir.is_dir():
        for f in sorted(export_dir.glob("stripe_*.csv")):
            with f.open(encoding="utf-8") as fh:
                for row in csv.reader(fh, delimiter=";"):
                    if len(row) < 4:
                        continue
                    try:
                        d = datetime.strptime(row[0].strip(), "%d.%m.%Y").replace(tzinfo=TZ)
                        cents = parse_amount(row[3])
                    except (ValueError, ArithmeticError):
                        continue  # e.g. a header line
                    m = OWN_TXN_RE.search(row[2])
                    if m:
                        ids.add(m.group(1))
                    total += cents
                    latest = d if latest is None or d > latest else latest
    return ids, total, latest


def opening_file(export_dir: Path) -> Path:
    legacy = export_dir / OPENING_FILE_LEGACY
    return legacy if legacy.exists() and not (export_dir / OPENING_FILE).exists() else export_dir / OPENING_FILE


def read_opening(export_dir: Path) -> tuple[int, datetime] | None:
    f = opening_file(export_dir)
    if not f.exists():
        return None
    vals = dict(line.split("=", 1) for line in f.read_text(encoding="utf-8").splitlines()
                if "=" in line and not line.startswith("#"))
    return int(vals["cents"]), datetime.strptime(vals["since"], "%Y-%m-%d").replace(tzinfo=TZ)


# ---------------------------------------------------------------- Stripe

def plain(obj):
    """Convert StripeObjects (no longer dicts since stripe-python v15) recursively to dict/list."""
    if hasattr(obj, "to_dict"):
        try:
            obj = obj.to_dict(recursive=True)
        except TypeError:
            obj = obj.to_dict()
    if isinstance(obj, dict):
        return {k: plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [plain(v) for v in obj]
    return obj


def _err(stripe, name):
    """Stripe error class regardless of SDK version (stripe.X or stripe.error.X)."""
    return getattr(stripe, name, None) or getattr(stripe.error, name)


def fetch_txns(stripe, since_ts: int):
    return [plain(t) for t in stripe.BalanceTransaction.list(
        limit=100, created={"gte": since_ts},
        expand=["data.source", "data.source.payment_intent", "data.source.charge"],
    ).auto_paging_iter()]


def stripe_balance(stripe) -> int:
    b = plain(stripe.Balance.retrieve())
    return sum(int(x["amount"]) for k in ("available", "pending")
               for x in b.get(k, []) if x.get("currency") == CURRENCY)


# ---------------------------------------------------------------- Stripe fee invoices

def fee_sums_from_exports(export_dir: Path) -> dict[str, int]:
    """Sum of fee lines per month (YYYY-MM) across all exports, positive, in cents."""
    sums: dict[str, int] = defaultdict(int)
    for f in sorted(export_dir.glob("stripe_*.csv")):
        with f.open(encoding="utf-8") as fh:
            for row in csv.reader(fh, delimiter=";"):
                if len(row) >= 4 and row[1] == FEE_NAME:
                    try:
                        d = datetime.strptime(row[0].strip(), "%d.%m.%Y")
                        sums[f"{d:%Y-%m}"] -= parse_amount(row[3])
                    except (ValueError, ArithmeticError):
                        pass
    return sums


def months_between(first: datetime, until_excl: datetime) -> list[str]:
    y, m, out = first.year, first.month, []
    while (y, m) < (until_excl.year, until_excl.month):
        out.append(f"{y}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def run_fee_report(stripe, month: str):
    """-> (status, CSV text or error message). status: ok | not_available | no_permission"""
    try:
        run = stripe.reporting.ReportRun.create(report_type=FEE_REPORT,
                                                parameters={"tax_invoice_month": month})
        for _ in range(45):
            if run.status != "pending":
                break
            time.sleep(2)
            run = stripe.reporting.ReportRun.retrieve(run.id)
    except _err(stripe, "PermissionError") as e:
        return "no_permission", str(e.user_message or e)
    except _err(stripe, "StripeError") as e:
        return "not_available", str(e.user_message or e)
    if run.status != "succeeded":
        return "not_available", str(getattr(run, "error", "") or run.status)

    import requests
    url = run.result.url
    u = urlparse(url)
    if u.scheme != "https" or u.hostname != "files.stripe.com":  # only send the key to Stripe
        return "not_available", f"unexpected download host ({u.hostname}) – aborted."
    r = requests.get(url, auth=(stripe.api_key, ""), timeout=60, allow_redirects=False)
    if r.status_code in (401, 403):
        return "no_permission", "report created, but download refused (key needs 'Files: Read')."
    r.raise_for_status()
    return "ok", r.content.decode("utf-8-sig")


def report_total(csv_text: str) -> tuple[int | None, list[dict]]:
    rows = list(csv.DictReader(csv_text.splitlines()))
    if not rows:
        return 0, rows
    cols = {c.lower(): c for c in rows[0].keys()}
    for name in TOTAL_COLS:
        if name in cols:
            try:
                total = sum(Decimal(r[cols[name]] or "0") for r in rows)
                return int((abs(total) * 100).to_integral_value()), rows
            except ArithmeticError:
                pass
    return None, rows


def known_fee_months(export_dir: Path) -> set[str]:
    known = set()
    for name in (FEE_MARK, FEE_MARK_LEGACY):
        f = export_dir / name
        if f.exists():
            known |= {l.split(";", 1)[0] for l in f.read_text(encoding="utf-8").splitlines()
                      if l and not l.startswith("#")}
    return known


def check_fee_invoices(stripe, export_dir: Path, dry_run: bool) -> None:
    info = read_opening(export_dir)
    if info is None:
        return
    known = known_fee_months(export_dir)
    exported = fee_sums_from_exports(export_dir)
    # only completed months in which the exports contain fees
    todo = [m for m in months_between(info[1], datetime.now(TZ))
            if m not in known and exported.get(m, 0)]
    if not todo:
        return

    print("\nStripe fee invoices:")
    for month in todo:
        status, data = run_fee_report(stripe, month)
        if status == "no_permission":
            print(f"  ⚠ {month}: no permission – {data}\n"
                  f"    The key needs 'Financial Reports: Read' and 'Files: Read' (see README).")
            return
        if status == "not_available":
            print(f"  · {month}: no invoice yet ({data})")
            continue

        total, rows = report_total(data)
        own = exported.get(month, 0)
        if total is None:
            print(f"  ✱ {month}: invoice available – total not recognised. "
                  f"Columns: {', '.join(rows[0].keys()) if rows else '-'}")
        else:
            match = "✔ matches" if total == own else f"✘ difference {fmt_amount(total - own)}"
            print(f"  ✱ {month}: invoice available – {fmt_amount(total)} "
                  f"(fee lines in exports: {fmt_amount(own)} → {match})")
        print(f"    Download: {FEE_URL}")

        if not dry_run:
            d = export_dir / FEE_DIR
            d.mkdir(parents=True, exist_ok=True)
            (d / f"stripe_fees_{month}.csv").write_text(data, encoding="utf-8")
            mark = export_dir / FEE_MARK
            new = not mark.exists()
            with mark.open("a", encoding="utf-8") as fh:
                if new:
                    fh.write("# month;invoice total;sum of exported fee lines;reported on\n")
                fh.write(f"{month};{fmt_amount(total) if total is not None else '?'};"
                         f"{fmt_amount(own)};{datetime.now(TZ):%Y-%m-%d}\n")


def finish(stripe, export_dir: Path, args) -> int:
    try:
        check_fee_invoices(stripe, export_dir, args.dry_run)
    except Exception as e:  # the fee check must never block the export
        print(f"\n⚠ Checking the fee invoices failed: {e}")
    return 0


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description="Export new Stripe transactions as Lexware Office CSV")
    ap.add_argument("--since", help="first run only: export transactions from this date (YYYY-MM-DD)")
    ap.add_argument("--dry-run", action="store_true", help="show what would be exported, write nothing")
    args = ap.parse_args()

    try:
        import stripe
        from dotenv import load_dotenv
    except ImportError:
        print("Please install the requirements first: pip install -r requirements.txt", file=sys.stderr)
        return 1

    load_dotenv(BASE_DIR / ".env")
    configure()
    export_dir = Path(os.environ.get("EXPORT_DIR") or BASE_DIR / "export").expanduser()

    stripe.api_key = os.environ.get("STRIPE_API_KEY", "")
    if not stripe.api_key.startswith(("rk_", "sk_")):
        print("STRIPE_API_KEY is missing in .env", file=sys.stderr)
        return 1
    if stripe.api_key.startswith("sk_"):
        if os.environ.get("ALLOW_SECRET_KEY") != "1":
            print("✘ Full secret key (sk_...) detected. Please use a restricted key (rk_...).\n"
                  "  Only if you knowingly accept the risk: set ALLOW_SECRET_KEY=1 in .env.", file=sys.stderr)
            return 1
        print("⚠  Warning: using a full secret key.\n")

    done, exported_total, last = read_exports(export_dir)
    opening_info = read_opening(export_dir)
    first_run = opening_info is None

    if first_run:
        if not args.since:
            print(f"First run (no {OPENING_FILE} in {export_dir}).\n"
                  f"Please pass --since YYYY-MM-DD to choose where the export should start.",
                  file=sys.stderr)
            return 1
        if done or exported_total:
            print(f"✘ The export folder already contains CSV files but no {OPENING_FILE}.\n"
                  f"  Please move test files to another folder.", file=sys.stderr)
            return 1
        since = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=TZ)
    else:
        opening, first_since = opening_info
        if args.since:
            print("Note: --since is only needed on the first run and is ignored now.\n")
        since = max(first_since, (last or datetime.now(TZ)) - timedelta(days=LOOKBACK_DAYS))

    try:
        balance_before = stripe_balance(stripe)
        txns = [t for t in fetch_txns(stripe, int(since.timestamp())) if t["id"] not in done]
        balance_after = stripe_balance(stripe)
    except _err(stripe, "PermissionError") as e:
        print(f"✘ The Stripe key is missing a permission:\n  {e.user_message or e}\n"
              f"  Required permissions: see README → \"Create the Stripe API key\".", file=sys.stderr)
        return 1
    except _err(stripe, "AuthenticationError") as e:
        print(f"✘ Stripe key invalid or revoked: {e.user_message or e}", file=sys.stderr)
        return 1
    if balance_before != balance_after:
        print("✘ The Stripe balance changed while fetching. Please run again in a moment.", file=sys.stderr)
        return 1

    try:
        rows = build_rows(txns)
    except ValueError as e:
        print(f"✘ {e}", file=sys.stderr)
        return 2

    new_total = sum(r["amount"] for r in rows)
    if first_run:
        opening = balance_after - new_total  # balance from before --since
    expected = opening + exported_total + new_total

    for r in rows:
        print(f"  {fmt_date(r['ts'])}  {fmt_amount(r['amount']):>10}  {r['name'][:28]:<28}  {r['ref']}")
    print(f"\n  New lines: {len(rows)}   Sum: {fmt_amount(new_total)}")
    print(f"  Stripe balance now: {fmt_amount(balance_after)}   "
          f"expected from exports: {fmt_amount(expected)}")

    if expected != balance_after:
        print(f"\n✘ Difference of {fmt_amount(balance_after - expected)} – something is missing or an export "
              f"file is duplicated/modified. Nothing was written.", file=sys.stderr)
        return 2
    print("  ✔ Reconciliation OK.")
    if first_run and opening:
        print(f"  Opening balance {fmt_amount(opening)} = balance from before {since:%d.%m.%Y} "
              f"(not part of the export).")

    if not rows:
        print("\nNo new transactions. Nothing to do.")
        return finish(stripe, export_dir, args)
    if args.dry_run:
        print("\n(dry run) Nothing was written.")
        return finish(stripe, export_dir, args)

    export_dir.mkdir(parents=True, exist_ok=True)
    os.umask(0o077)  # exports contain customer data: readable by the current user only
    if first_run:
        (export_dir / OPENING_FILE).write_text(
            f"# Stripe balance before the first export (not booked through this tool)\n"
            f"since={since:%Y-%m-%d}\ncents={opening}\n# = {fmt_amount(opening)} {CURRENCY.upper()}\n",
            encoding="utf-8")

    out = export_dir / f"stripe_{datetime.now(TZ):%Y-%m-%d_%H%M%S}.csv"
    n = 2
    while out.exists():  # never overwrite an existing file
        out = export_dir / f"stripe_{datetime.now(TZ):%Y-%m-%d_%H%M%S}_{n}.csv"
        n += 1
    tmp = export_dir / f".{out.name}.tmp"
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
        # No header line: Lexware expects data lines only.
        # Columns: booking date ; payer/payee ; reference ; amount
        for r in rows:
            w.writerow([fmt_date(r["ts"]), r["name"], r["ref"], fmt_amount(r["amount"])])
    tmp.rename(out)

    print(f"\n→ {out}\n  Import this file exactly once into Lexware.")
    return finish(stripe, export_dir, args)


if __name__ == "__main__":
    sys.exit(main())
