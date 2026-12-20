#!/usr/bin/env bash
# stripe2lexware starten: venv anlegen/aktivieren, Updates holen, Abruf ausführen.
# Aufruf:  ./run.sh            (normaler Lauf)
#          ./run.sh --dry-run  (nur anzeigen)
#          ./run.sh --since 2026-12-01   (nur beim allerersten Lauf)
set -euo pipefail
cd "$(dirname "$0")"

# 1. Neueste Skript-Version holen (nur wenn ein Git-Remote eingerichtet ist)
if [ -d .git ] && [ -n "$(git remote)" ]; then
  echo "→ Prüfe auf neue Version …"
  git pull --ff-only --quiet || echo "⚠  git pull nicht möglich – fahre mit lokaler Version fort."
fi

# 2. Virtuelle Umgebung anlegen bzw. aktivieren
if [ ! -x .venv/bin/python ]; then
  echo "→ Lege virtuelle Umgebung an …"
  "${PYTHON:-python3}" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

# 3. Pakete in den in requirements.txt festgelegten Versionen installieren.
#    Updates kommen nur, wenn requirements.txt (per git pull) neue Versionen festlegt –
#    nie automatisch ungeprüfte neue Releases.
echo "→ Prüfe Pakete …"
python -m pip install --quiet --disable-pip-version-check -r requirements.txt

# 4. Konfiguration prüfen
if [ ! -f .env ]; then
  cp .env.example .env
  echo "✘ .env fehlte und wurde aus .env.example angelegt."
  echo "  Bitte STRIPE_API_KEY und EXPORT_DIR in .env eintragen und erneut starten."
  exit 1
fi

chmod 600 .env 2>/dev/null || true   # API-Key nur für den eigenen Benutzer lesbar

# 5. Abruf starten (alle Argumente werden durchgereicht)
echo
python stripe2lexware.py "$@"
