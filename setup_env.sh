#!/usr/bin/env bash
# One-command environment setup for Linux / macOS / WSL.
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
  if command -v python3 >/dev/null 2>&1; then
    PYTHON="python3"
  elif command -v python >/dev/null 2>&1; then
    PYTHON="python"
  else
    echo "[ERROR] Python 3.10+ not found." >&2
    exit 1
  fi
fi

"$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)' || {
  echo "[ERROR] $PYTHON is older than Python 3.10." >&2
  exit 1
}

echo "Using Python: $("$PYTHON" --version)"
VENV_PY=".venv/bin/python"

if [ -x "$VENV_PY" ] && ! "$VENV_PY" --version >/dev/null 2>&1; then
  echo "[WARN] Existing .venv is broken. Recreating it..."
  rm -rf .venv
fi

if [ ! -x "$VENV_PY" ]; then
  echo "[1/3] Creating virtual environment .venv ..."
  "$PYTHON" -m venv .venv
fi

echo "[2/3] Installing runtime and test dependencies ..."
"$VENV_PY" -m pip install --upgrade pip
"$VENV_PY" -m pip install -r requirements-dev.txt

echo "[3/3] Running test suite self-check ..."
"$VENV_PY" -m pytest tests -q

echo
echo "Done. Next steps:"
echo "  Activate:  source .venv/bin/activate"
echo "  Extract:   .venv/bin/python scripts/run_extraction.py"
echo "  Web UI:    .venv/bin/python scripts/serve_webui.py"
echo "  LAN mode:  add --host 0.0.0.0 --token <strong-token>"
