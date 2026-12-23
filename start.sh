#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if command -v python3 >/dev/null 2>&1; then
  exec python3 start.py "$@"
elif [ -x ".venv/bin/python" ]; then
  exec .venv/bin/python start.py "$@"
elif command -v python >/dev/null 2>&1; then
  exec python start.py "$@"
else
  echo "[VeriPR] Python 3.12+ was not found. Install Python 3 and retry ./start.sh." >&2
  exit 1
fi
