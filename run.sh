#!/usr/bin/env bash
# Start stripe2lexware: check config, optionally update, prepare the venv, run the export.
# Usage:  ./run.sh                     regular run
#         ./run.sh --dry-run           show what would be exported, write nothing
#         ./run.sh --since 2026-01-01  very first run only
set -euo pipefail
cd "$(dirname "$0")"

# 1. Configuration
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env 2>/dev/null || true
  echo "✘ .env was missing and has been created from .env.example."
  echo "  Please fill in STRIPE_API_KEY (and EXPORT_DIR) and run again."
  exit 1
fi
chmod 600 .env 2>/dev/null || true   # API key readable by the current user only

# 2. Optional self-update (AUTO_UPDATE=1 in .env). Only fast-forward pulls, never merges.
#    Off by default: pulling runs whatever is new in the remote repository with your API key.
if grep -qE '^[[:space:]]*AUTO_UPDATE[[:space:]]*=[[:space:]]*"?1"?[[:space:]]*$' .env \
   && [ -d .git ] && [ -n "$(git remote)" ]; then
  echo "→ Checking for updates …"
  before=$(git rev-parse HEAD)
  if git pull --ff-only --quiet; then
    if [ "$before" != "$(git rev-parse HEAD)" ]; then
      echo "  Updated:"; git --no-pager log --oneline "$before..HEAD" | sed 's/^/    /'
    fi
  else
    echo "⚠  git pull failed – continuing with the local version."
  fi
fi

# 3. Virtual environment
if [ ! -x .venv/bin/python ]; then
  echo "→ Creating virtual environment …"
  "${PYTHON:-python3}" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

# 4. Dependencies in the exact versions pinned in requirements.txt.
#    Versions only change when requirements.txt changes – never unreviewed new releases.
echo "→ Checking packages …"
python -m pip install --quiet --disable-pip-version-check -r requirements.txt

# 5. Run (all arguments are passed through)
echo
python stripe2lexware.py "$@"
