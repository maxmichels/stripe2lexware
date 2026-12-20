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

# 3. Pakete installieren/aktualisieren (im Rahmen von requirements.txt)
echo "→ Prüfe Pakete …"
python -m pip install --quiet --disable-pip-version-check --upgrade -r requirements.txt

# 4. Konfiguration prüfen
if [ ! -f .env ]; then
  cp .env.example .env
  echo "✘ .env fehlte und wurde aus .env.example angelegt."
  echo "  Bitte STRIPE_API_KEY und EXPORT_DIR in .env eintragen und erneut starten."
  exit 1
fi

# 5. Abruf starten (alle Argumente werden durchgereicht)
echo
python stripe2lexware.py "$@"
