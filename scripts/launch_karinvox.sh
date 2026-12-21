#!/usr/bin/env sh
# KarinVox v1.3.0 — Native Desktop App Launcher (zero browser required)
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
APP="$REPO_ROOT/apps/native/karinvox_app.py"

if [ ! -f "$APP" ]; then
  echo "ERROR: Native app entrypoint not found: $APP" >&2
  exit 1
fi

if ! python3 -c "import PyQt5" >/dev/null 2>&1; then
  echo "ERROR: PyQt5 is required for the native desktop UI." >&2
  echo "Run: pip3 install --user PyQt5" >&2
  exit 1
fi

exec python3 "$APP" "$@"
