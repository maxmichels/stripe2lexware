#!/usr/bin/env python3
"""
stripe2lexware – Stripe-Umsätze als Einzelumsätze für Lexware Office (CSV-Import)

Das Stripe-Konto in Lexware wird wie ein Bankkonto geführt, dessen Saldo dem
Stripe-Guthaben entspricht (verfügbar + noch nicht ausgezahlt).

Ablauf (beliebig oft aufrufbar, z. B. alle 2–3 Tage, ohne lokale Datenbank):
  1. Liest alle bisherigen CSV-Dateien im Export-Ordner und sammelt die darin
     enthaltenen Transaktions-IDs (txn_...). Der Export-Ordner ist das "Gedächtnis"
     (z. B. per Nextcloud synchronisiert -> läuft auf jedem Rechner gleich).
  2. Holt alle Stripe-Transaktionen, die dort noch nicht vorkommen – auch solche,
     die noch nicht ausgezahlt sind.
  3. Schreibt EINE neue Datei:
       - je Zahlung/Erstattung eine Zeile (Bruttobetrag, Bestellnummer im Verwendungszweck)
       - je Auszahlung eine Zeile (-> in Lexware als Geldtransit zur Bank buchen)
       - je Gebühr eine eigene Zeile direkt hinter ihrem Umsatz (gleiche txn-ID)
  4. Abgleich: Startsaldo + Summe aller Export-Dateien muss dem aktuellen
     Stripe-Guthaben entsprechen. Der Startsaldo wird beim ersten Lauf in
     startsaldo.txt im Export-Ordner festgehalten.

Regel: Jede erzeugte Datei genau einmal in Lexware importieren. Dateien nie löschen
und nie in Excel/Numbers speichern.

Benötigt: pip install stripe python-dotenv
Konfiguration: .env mit STRIPE_API_KEY=rk_live_... (eingeschränkter Key, nur Lesen)
               optional EXPORT_DIR=/Pfad/zum/Nextcloud/Ordner
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent
TZ = ZoneInfo("Europe/Berlin")
LOOKBACK_DAYS = 45      # so weit vor dem letzten Export wird erneut auf Neues geprüft
START_FILE = "startsaldo.txt"

ORDER_RE = re.compile(r"(?:order|bestellung)\s*(?:nr\.?\s*)?#?\s*(\d+)", re.IGNORECASE)
TXN_RE = re.compile(r"\btxn_[A-Za-z0-9]+")
OWN_TXN_RE = re.compile(r"\|\s*(txn_[A-Za-z0-9]+)\s*$")  # ID steht immer am Ende des Verwendungszwecks
FEE_NAME = "Stripe Payments Europe Ltd."
PAYOUT_NAME = "Auszahlung Bankkonto"

LABELS = {
    "charge": "Zahlung", "payment": "Zahlung",
    "refund": "Erstattung", "payment_refund": "Erstattung",
    "adjustment": "Korrektur", "dispute": "Rückbuchung",
    "payout": "Auszahlung", "payout_cancel": "Auszahlung storniert",
    "payout_failure": "Auszahlung fehlgeschlagen",
}


# ---------------------------------------------------------------- Hilfsfunktionen

def to_local(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TZ)


def fmt_date(ts: int) -> str:
    return to_local(ts).strftime("%d.%m.%Y")


def fmt_amount(cents: int) -> str:
    """Cent -> deutsches Format, z. B. -1234 -> '-12,34'."""
    return f"{Decimal(cents) / 100:.2f}".replace(".", ",")


def parse_amount(s: str) -> int:
    """'-12,34' / '1199' / '-43,8' -> Cent."""
    return int((Decimal(s.strip().replace(".", "").replace(",", ".")) * 100).to_integral_value())


_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_FORMULA_START = ("=", "+", "-", "@", "|", "%")


def clean(text) -> str:
    """Externe Texte (Kundenname, Beschreibung) CSV-sicher machen:
    Steuerzeichen/Zeilenumbrüche entfernen und Formel-Präfixe (=, +, -, @ …) abschneiden,
    damit die Datei auch in Excel/Numbers keine Formeln ausführt."""
    text = _CTRL_RE.sub(" ", str(text or "")).strip()
    while text.startswith(_FORMULA_START):
        text = text[1:].lstrip()
    return text[:200]


def g(obj, key, default=None):
    """Sicherer Zugriff auf dicts (Stripe-Objekte werden vorher umgewandelt)."""
    if not isinstance(obj, dict):
        return default
    val = obj.get(key, default)
    return default if val is None else val


def order_ref(*objs) -> str | None:
    """Bestellnummer aus Metadaten (WooCommerce-Plugin) oder Beschreibung ermitteln."""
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
                 or meta.get("customer_email")) or "Stripe-Kunde"


# ---------------------------------------------------------------- Kernlogik

def txn_row(t) -> dict:
    """Eine CSV-Zeile für eine Stripe-Transaktion (Bruttobetrag, ohne Gebühr)."""
    ttype = g(t, "type")
    src = g(t, "source")
    tid = g(t, "id")

    if ttype in ("payout", "payout_cancel", "payout_failure"):
        po_id = g(src, "id") or (src if isinstance(src, str) else "")
        when = g(src, "arrival_date") or g(t, "created")
        return {"ts": when, "name": PAYOUT_NAME,
                "zweck": f"{LABELS[ttype]} {po_id} (Geldtransit) | {tid}",
                "betrag": int(g(t, "amount", 0))}

    charge = pi = None
    if ttype in ("charge", "payment"):
        charge = src
        pi = g(charge, "payment_intent")
    elif ttype in ("refund", "payment_refund"):
        charge = g(src, "charge")
        pi = g(charge, "payment_intent")

    ref = order_ref(charge, pi, src)
    parts = [LABELS.get(ttype, ttype)]
    if ref:
        parts.append(f"Bestellung {ref}")
    desc = TXN_RE.sub("", clean(g(t, "description", "")))  # keine fremden txn-IDs übernehmen
    if desc and not (ref and ref in desc):
        parts.append(desc)
    parts.append(tid)
    return {"ts": g(t, "created"), "name": payer_name(charge) if charge else "Stripe",
            "zweck": " | ".join(parts), "betrag": int(g(t, "amount", 0))}


def build_rows(txns) -> list[dict]:
    """Alle Zeilen eines Exports: je Transaktion eine Zeile, Gebühr jeweils als eigene Zeile direkt danach."""
    rows = []
    for t in txns:
        if g(t, "currency", "eur") != "eur":
            raise ValueError(f"Transaktion {g(t, 'id')} nicht in EUR – bitte manuell prüfen.")
        amount, fee, net = int(g(t, "amount", 0)), int(g(t, "fee", 0)), int(g(t, "net", 0))
        if amount - fee != net:
            raise ValueError(f"Transaktion {g(t, 'id')}: Betrag/Gebühr/Netto passen nicht zusammen.")
        row = txn_row(t)
        row["seq"] = 0
        rows.append(row)
        if fee:
            ref = re.search(r"Bestellung \S+", row["zweck"])
            zweck = "Stripe-Gebühr" + (f" | {ref.group(0)}" if ref else "") + f" | {g(t, 'id')}"
            rows.append({"ts": row["ts"], "name": FEE_NAME, "zweck": zweck, "betrag": -fee, "seq": 1})

    # chronologisch; Gebühr direkt hinter ihrem Umsatz
    rows.sort(key=lambda r: (r["ts"], r["zweck"].rsplit("| ", 1)[-1], r["seq"]))
    return rows


# ---------------------------------------------------------------- Export-Ordner = Gedächtnis

def read_exports(export_dir: Path):
    """-> (exportierte txn-IDs, Summe aller Beträge in Cent, spätestes Datum)."""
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
                        continue  # z. B. alte Kopfzeile
                    m = OWN_TXN_RE.search(row[2])
                    if m:
                        ids.add(m.group(1))
                    total += cents
                    latest = d if latest is None or d > latest else latest
    return ids, total, latest


def read_start(export_dir: Path) -> tuple[int, datetime] | None:
    f = export_dir / START_FILE
    if not f.exists():
        return None
    vals = dict(line.split("=", 1) for line in f.read_text(encoding="utf-8").splitlines()
                if "=" in line and not line.startswith("#"))
    return int(vals["cents"]), datetime.strptime(vals["since"], "%Y-%m-%d").replace(tzinfo=TZ)


# ---------------------------------------------------------------- Stripe

def plain(obj):
    """StripeObject (ab stripe-python v15 kein dict mehr) rekursiv in dict/list umwandeln."""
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


def fetch_txns(stripe, since_ts: int):
    return [plain(t) for t in stripe.BalanceTransaction.list(
        limit=100, created={"gte": since_ts},
        expand=["data.source", "data.source.payment_intent", "data.source.charge"],
    ).auto_paging_iter()]


def stripe_balance_eur(stripe) -> int:
    b = plain(stripe.Balance.retrieve())
    return sum(int(x["amount"]) for k in ("available", "pending")
               for x in b.get(k, []) if x.get("currency") == "eur")


# ---------------------------------------------------------------- Stripe-Gebührenrechnungen

FEE_DIR = "gebuehrenrechnungen"
FEE_MARK = "gebuehrenrechnungen.txt"
FEE_REPORT = "all_fees.vat_invoice_v2.summarized.2"
FEE_URL = "https://dashboard.stripe.com/settings/plans-and-fees/invoice-history"
TOTAL_COLS = ("total_amount", "total", "gross_amount", "gross", "amount", "fee_amount", "net_amount", "net")


def fee_sums_from_exports(export_dir: Path) -> dict[str, int]:
    """Summe der Gebührenzeilen je Monat (JJJJ-MM) aus allen Exporten, positiv in Cent."""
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


def _err(stripe, name):
    """Fehlerklasse unabhängig von der SDK-Version (stripe.X oder stripe.error.X)."""
    return getattr(stripe, name, None) or getattr(stripe.error, name)


def run_fee_report(stripe, month: str):
    """-> (Status, CSV-Text oder Fehlermeldung). Status: ok | nicht_verfuegbar | keine_rechte"""
    import time
    try:
        run = stripe.reporting.ReportRun.create(report_type=FEE_REPORT,
                                                parameters={"tax_invoice_month": month})
        for _ in range(45):
            if run.status != "pending":
                break
            time.sleep(2)
            run = stripe.reporting.ReportRun.retrieve(run.id)
    except _err(stripe, "PermissionError") as e:
        return "keine_rechte", str(e.user_message or e)
    except _err(stripe, "StripeError") as e:
        return "nicht_verfuegbar", str(e.user_message or e)
    if run.status != "succeeded":
        return "nicht_verfuegbar", str(getattr(run, "error", "") or run.status)
    import requests
    from urllib.parse import urlparse
    url = run.result.url
    u = urlparse(url)
    if u.scheme != "https" or u.hostname != "files.stripe.com":
        return "nicht_verfuegbar", f"unerwartete Download-Adresse ({u.hostname}) – abgebrochen."
    r = requests.get(url, auth=(stripe.api_key, ""), timeout=60, allow_redirects=False)
    if r.status_code in (401, 403):
        return "keine_rechte", "Bericht erstellt, aber Download verweigert (Key braucht Leserecht 'Files')."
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


def check_fee_invoices(stripe, export_dir: Path, dry_run: bool) -> None:
    info = read_start(export_dir)
    if info is None:
        return
    mark = export_dir / FEE_MARK
    known = set()
    if mark.exists():
        known = {l.split(";", 1)[0] for l in mark.read_text(encoding="utf-8").splitlines() if l and not l.startswith("#")}
    exported = fee_sums_from_exports(export_dir)
    # nur abgeschlossene Monate, in denen laut Exporten Gebühren angefallen sind
    todo = [m for m in months_between(info[1], datetime.now(TZ))
            if m not in known and exported.get(m, 0)]
    if not todo:
        return

    print("\nStripe-Gebührenrechnungen:")
    for month in todo:
        status, data = run_fee_report(stripe, month)
        if status == "keine_rechte":
            print(f"  ⚠ {month}: keine Berechtigung – {data}\n"
                  f"    Key braucht Leserecht für „Report Runs and Report Types“ und „Files“ (siehe README).")
            return
        if status == "nicht_verfuegbar":
            print(f"  · {month}: noch keine Rechnung ({data})")
            continue

        total, rows = report_total(data)
        own = exported.get(month, 0)
        if total is None:
            print(f"  ✱ {month}: Rechnung verfügbar – Summe nicht automatisch erkannt. "
                  f"Spalten: {', '.join(rows[0].keys()) if rows else '-'}")
            match = "?"
        else:
            match = "✔ passt" if total == own else f"✘ Abweichung {fmt_amount(total - own)} €"
            print(f"  ✱ {month}: Rechnung verfügbar – {fmt_amount(total)} € "
                  f"(Gebührenzeilen in Exporten: {fmt_amount(own)} € → {match})")
        print(f"    Herunterladen: {FEE_URL}")

        if not dry_run:
            d = export_dir / FEE_DIR
            d.mkdir(parents=True, exist_ok=True)
            (d / f"stripe_gebuehren_{month}.csv").write_text(data, encoding="utf-8")
            new = not mark.exists()
            with mark.open("a", encoding="utf-8") as fh:
                if new:
                    fh.write("# Monat;Rechnungssumme;Summe Exporte;gemeldet am\n")
                fh.write(f"{month};{fmt_amount(total) if total is not None else '?'};"
                         f"{fmt_amount(own)};{datetime.now(TZ):%Y-%m-%d}\n")


def finish(stripe, export_dir: Path, args) -> int:
    try:
        check_fee_invoices(stripe, export_dir, args.dry_run)
    except Exception as e:  # Gebührenprüfung darf den Export nie verhindern
        print(f"\n⚠ Prüfung der Gebührenrechnungen fehlgeschlagen: {e}")
    return 0


# ---------------------------------------------------------------- Main

def main() -> int:
    ap = argparse.ArgumentParser(description="Neue Stripe-Umsätze -> Lexware-Office-CSV")
    ap.add_argument("--since", help="nur beim ersten Lauf: Umsätze ab Datum JJJJ-MM-TT")
    ap.add_argument("--dry-run", action="store_true", help="nichts schreiben, nur anzeigen")
    args = ap.parse_args()

    try:
        import stripe
        from dotenv import load_dotenv
    except ImportError:
        print("Bitte zuerst installieren: pip install -r requirements.txt", file=sys.stderr)
        return 1

    load_dotenv(BASE_DIR / ".env")
    export_dir = Path(os.environ.get("EXPORT_DIR") or BASE_DIR / "export").expanduser()

    stripe.api_key = os.environ.get("STRIPE_API_KEY", "")
    if not stripe.api_key.startswith(("rk_", "sk_")):
        print("STRIPE_API_KEY fehlt in .env", file=sys.stderr)
        return 1
    if stripe.api_key.startswith("sk_"):
        if os.environ.get("ALLOW_SECRET_KEY") != "1":
            print("✘ Voller Secret Key (sk_...) erkannt. Bitte einen eingeschränkten Key (rk_...) verwenden.\n"
                  "  Nur wenn du das Risiko bewusst trägst: ALLOW_SECRET_KEY=1 in .env setzen.", file=sys.stderr)
            return 1
        print("⚠  Achtung: voller Secret Key in Benutzung.\n")

    done, exported_total, last = read_exports(export_dir)
    start_info = read_start(export_dir)
    first_run = start_info is None

    if first_run:
        if not args.since:
            print(f"Erster Lauf (keine {START_FILE} in {export_dir}).\n"
                  f"Bitte mit --since JJJJ-MM-TT angeben, ab wann Umsätze exportiert werden sollen.",
                  file=sys.stderr)
            return 1
        if done or exported_total:
            print(f"✘ Im Export-Ordner liegen schon CSV-Dateien, aber keine {START_FILE}.\n"
                  f"  Testdateien bitte in einen anderen Ordner verschieben.", file=sys.stderr)
            return 1
        since = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=TZ)
    else:
        start, first_since = start_info
        if args.since:
            print("Hinweis: --since wird nur beim ersten Lauf benötigt und hier ignoriert.\n")
        since = max(first_since, (last or datetime.now(TZ)) - timedelta(days=LOOKBACK_DAYS))

    try:
        balance_before = stripe_balance_eur(stripe)
        txns = [t for t in fetch_txns(stripe, int(since.timestamp())) if t["id"] not in done]
        balance_after = stripe_balance_eur(stripe)
    except _err(stripe, "PermissionError") as e:
        print(f"✘ Fehlende Berechtigung am Stripe-Key:\n  {e.user_message or e}\n"
              f"  Benötigte Rechte: siehe README → \"Create the Stripe API key\".", file=sys.stderr)
        return 1
    except _err(stripe, "AuthenticationError") as e:
        print(f"✘ Stripe-Key ungültig oder widerrufen: {e.user_message or e}", file=sys.stderr)
        return 1
    if balance_before != balance_after:
        print("✘ Während des Abrufs hat sich das Stripe-Guthaben geändert. Bitte gleich nochmal starten.",
              file=sys.stderr)
        return 1

    try:
        rows = build_rows(txns)
    except ValueError as e:
        print(f"✘ {e}", file=sys.stderr)
        return 2

    new_total = sum(r["betrag"] for r in rows)
    if first_run:
        start = balance_after - new_total   # Guthaben aus der Zeit vor --since
    expected = start + exported_total + new_total

    for r in rows:
        print(f"  {fmt_date(r['ts'])}  {fmt_amount(r['betrag']):>10}  {r['name'][:28]:<28}  {r['zweck']}")
    print(f"\n  Neue Zeilen: {len(rows)}   Summe: {fmt_amount(new_total)} €")
    print(f"  Stripe-Guthaben jetzt: {fmt_amount(balance_after)} €   "
          f"erwartet laut Exporten: {fmt_amount(expected)} €")

    if expected != balance_after:
        print(f"\n✘ Abweichung {fmt_amount(balance_after - expected)} € – es fehlt etwas oder eine Export-Datei "
              f"ist doppelt/verändert. Es wurde nichts geschrieben.", file=sys.stderr)
        return 2
    print("  ✔ Abgleich stimmt.")
    if first_run and start:
        print(f"  Startsaldo {fmt_amount(start)} € = Guthaben aus der Zeit vor dem {since:%d.%m.%Y} "
              f"(nicht im Export).")

    if not rows:
        print("\nKeine neuen Umsätze. Nichts zu tun.")
        return finish(stripe, export_dir, args)
    if args.dry_run:
        print("\n(dry-run) Es wurde nichts geschrieben.")
        return finish(stripe, export_dir, args)

    export_dir.mkdir(parents=True, exist_ok=True)
    os.umask(0o077)  # Exporte enthalten Kundendaten: nur für den eigenen Benutzer lesbar
    if first_run:
        (export_dir / START_FILE).write_text(
            f"# Stripe-Guthaben vor dem ersten Export (nicht über dieses Skript gebucht)\n"
            f"since={since:%Y-%m-%d}\ncents={start}\n# = {fmt_amount(start)} EUR\n", encoding="utf-8")

    out = export_dir / f"stripe_{datetime.now(TZ):%Y-%m-%d_%H%M%S}.csv"
    n = 2
    while out.exists():  # niemals eine vorhandene Datei überschreiben
        out = export_dir / f"stripe_{datetime.now(TZ):%Y-%m-%d_%H%M%S}_{n}.csv"
        n += 1
    tmp = export_dir / f".{out.name}.tmp"
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";", quoting=csv.QUOTE_MINIMAL)
        # Keine Kopfzeile: Lexware erwartet ausschließlich Datenzeilen.
        # Spalten: Buchungsdatum ; Auftraggeber/Empfänger ; Verwendungszweck ; Betrag
        for r in rows:
            w.writerow([fmt_date(r["ts"]), r["name"], r["zweck"], fmt_amount(r["betrag"])])
    tmp.rename(out)

    print(f"\n→ {out}\n  Diese Datei genau einmal in Lexware importieren.")
    return finish(stripe, export_dir, args)


if __name__ == "__main__":
    sys.exit(main())
