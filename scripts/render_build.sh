#!/usr/bin/env bash
set -euo pipefail

python -m pip install --upgrade pip
pip install -e ".[trajectdb]"

if command -v npm >/dev/null 2>&1 && [ -d "frontend" ]; then
  (cd frontend && npm ci && npm run build)
fi

mkdir -p "$HOME/.veripr/bin"
TDB_TGZ="$HOME/.veripr/bin/trajectdb-v1.12.0-linux-amd64.tar.gz"
TDB_URL="https://github.com/future-agi/trajectdb/releases/download/v1.12.0/trajectdb-v1.12.0-linux-amd64.tar.gz"
TDB_SHA256="e7ba1e628add53450616b94f78d1e763bd42b2c7a728671a87030e819aedda61"

if curl -fsSL "$TDB_URL" -o "$TDB_TGZ"; then
  if echo "$TDB_SHA256  $TDB_TGZ" | sha256sum -c -; then
    tar -xzf "$TDB_TGZ" -C "$HOME/.veripr/bin"
    chmod +x "$HOME/.veripr/bin/trajectdb" || true
  fi
  rm -f "$TDB_TGZ"
fi
