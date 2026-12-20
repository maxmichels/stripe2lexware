# stripe2lexware

Exportiert Stripe-Umsätze (Zahlungen, Erstattungen, Gebühren, Auszahlungen) als CSV
für den Import in ein „Konto ohne Verbindung“ in Lexware Office.

## Benutzung

```bash
./run.sh              # neue Umsätze exportieren
./run.sh --dry-run    # nur anzeigen, nichts schreiben
```

`run.sh` holt per `git pull` die neueste Version, legt bei Bedarf die virtuelle
Umgebung an, aktualisiert die Pakete und startet den Abruf.

## Einrichtung auf einem neuen Rechner

```bash
git clone <REPO-URL> stripe2lexware
cd stripe2lexware
./run.sh                 # legt .env an und bricht ab
# .env ausfüllen (STRIPE_API_KEY, EXPORT_DIR), dann:
./run.sh
```

## Regeln

- Jede erzeugte CSV genau **einmal** in Lexware importieren.
- Dateien im Export-Ordner nie löschen und nie in Excel/Numbers speichern.
- Nicht gleichzeitig auf zwei Rechnern laufen lassen (erst OneDrive synchronisieren lassen).
- Erster Lauf überhaupt: `./run.sh --since JJJJ-MM-TT`.
