#!/usr/bin/env bash
set -euo pipefail

DB_PATH="${VERIPR_DB_PATH:-/tmp/veripr/veripr.db}"
mkdir -p "$(dirname "$DB_PATH")"

if [[ "${VERIPR_PUBLIC_DEPLOY:-0}" == "1" ]] && [[ "$DB_PATH" == /tmp/* ]]; then
  echo "WARNING: VERIPR_DB_PATH=$DB_PATH is ephemeral (/tmp). Data WILL BE LOST on restart or redeploy." >&2
  echo "WARNING: Use render.persistent.yaml (mounted disk at /var/data/veripr) for durable storage." >&2
fi

TDB_BIN="$HOME/.veripr/bin/trajectdb"
TDB_DATA="${TRAJECTDB_DATA_DIR:-${VERIPR_HOME:-$HOME/.veripr}/trajectdb_data}"

if [ -x "$TDB_BIN" ]; then
  mkdir -p "$TDB_DATA"
  "$TDB_BIN" serve --data "$TDB_DATA" --bind 127.0.0.1:4318 >/tmp/trajectdb.log 2>&1 &
  for _ in $(seq 1 25); do
    if curl -fsS http://127.0.0.1:4318/health >/dev/null 2>&1; then
      break
    fi
    sleep 0.2
  done
fi

exec python -m uvicorn veripr.server:create_app --factory --host 0.0.0.0 --port "${PORT:-8787}" --workers 1
