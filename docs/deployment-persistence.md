# Cloud Persistence, Recovery & Single-Instance Operations

VeriPR stores review runs, repository feedback memory, approval challenges/authorizations, paired devices, jobs, synced runs, and notifications in SQLite WAL mode (`VERIPR_DB_PATH`).

## Deployment Blueprints (Truthful Comparison)

| Blueprint | Render Plan | Storage Path | Durability | Intended Use |
|---|---|---|---|---|
| [`render.yaml`](../render.yaml) | `free` | `/tmp/veripr/veripr.db` | **Ephemeral (wiped on restart/redeploy)** | Quick read-only / judge demos only |
| [`render.persistent.yaml`](../render.persistent.yaml) | `starter` (`numInstances: 1`) | `/var/data/veripr/veripr.db` (5 GB Persistent Disk) | **Durable across restarts & redeploys** | Single-instance production/team use |

At runtime, authenticated `/api/health` exposes:
- `storage_mode`: `"ephemeral_tmp"` | `"persistent_disk"` | `"local_disk"`
- `storage_durable`: `true` only when not stored under `/tmp` (or temp dir on public deploys)

## Persistent SQLite Rate Limiting

Sensitive buckets (`auth`, `approval`, `expensive`, `mutation`) are enforced by `SQLiteRateLimiter` in the `rate_limit_events` table of `VERIPR_DB_PATH` (`BEGIN IMMEDIATE` sliding window with periodic expired-row pruning and a hard cap of `50,000` rows). Counts survive server restarts and protect login, local UI unlock, pairing, approval challenges, decisions, and patch application against brute-force abuse on single-instance deployments. Approval challenges also lock out permanently after `3` invalid cryptographic proofs.

## Single-Instance Constraint

[`scripts/render_start.sh`](../scripts/render_start.sh) enforces `--workers 1` and [`render.persistent.yaml`](../render.persistent.yaml) pins `numInstances: 1`. Do **not** run multiple `uvicorn` workers or replicas against SQLite + the in-memory `DeviceConnectionHub`:
- Paired device WebSockets are held in-process.
- Multiple writers against network-mounted SQLite risk WAL corruption.
- Horizontal scaling requires migrating state to Postgres and WebSocket fan-out to Redis pub/sub.

## Online WAL Backups & Integrity Verification

Never copy an active SQLite WAL file directly with `cp` while writes are running. Use VeriPR's consistent online backup helper (`sqlite3.Connection.backup()` + `PRAGMA integrity_check`):

```bash
python -c "from veripr.memory import VeriPRMemoryStore; print(VeriPRMemoryStore('/var/data/veripr/veripr.db').backup_to('/var/data/veripr/backups/veripr-backup.db'))"
```

Or via `sqlite3` CLI:

```bash
sqlite3 /var/data/veripr/veripr.db ".backup '/var/data/veripr/backups/veripr-backup.db'"
sqlite3 /var/data/veripr/backups/veripr-backup.db "PRAGMA integrity_check;"
```

## Recovery Runbook

1. Stop the VeriPR process (`--workers 1`).
2. Move the damaged DB and any stale `-wal` / `-shm` sidecar files aside (`mv veripr.db veripr.db.bak`).
3. Copy the verified backup into `VERIPR_DB_PATH`.
4. Verify `PRAGMA integrity_check;` returns `ok`.
5. Restart VeriPR: startup lifespan automatically runs `recover_expired_remote_jobs()` to requeue interrupted `review_remote_pr` jobs up to `max_attempts`, and paired desktops recover queued/interrupted `local_desktop` jobs upon WSS reconnection.
