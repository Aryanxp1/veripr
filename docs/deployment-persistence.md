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

## Persistent SQLite Rate Limiting, Session Revocation & Approval Enrollment

Sensitive buckets (`auth`, `approval`, `expensive`, `mutation`) are enforced by `SQLiteRateLimiter` in the `rate_limit_events` table of `VERIPR_DB_PATH` (`BEGIN IMMEDIATE` sliding window with periodic expired-row pruning and a hard cap of `50,000` rows). Logged-out session cookie SHA-256 digests are persisted in `revoked_sessions` by `SQLiteSessionRevocationStore` (WAL-mode, bounded at `50,000` rows, expired-row pruning) so logout survives server restarts.

- **One-time expiring WebAuthn enrollment (owner-controlled ceremony):** Every account type (local, interactive, desktop, multi-user API-key, and cloud) must present a short-lived (`30-300s`, default `180s`), owner-bound, single-use enrollment token (`vpenr_...`, SHA-256 hashed in `approval_enrollment_tokens` / `cp_approval_enrollment_tokens`). Issuing a new token atomically invalidates any earlier unconsumed token for that owner. **Automatic startup token printing is removed** — `veripr serve` never mints or emits `vpenr_` tokens. Mint tokens interactively via `veripr auth issue-enrollment-token --owner <user>` (requires a TTY and exact confirmation phrase `ENROLL <owner>`, or explicit `--non-interactive-ack-owner` for scripted admin provisioning). Static reusable enrollment secrets and caller-supplied `public_key_pem` fallbacks are removed.
- **Honest attestation, X.509 hardware attestation (4 formats + CRL) & mobile key limits:** `fmt: "none"` credentials report `attestation_trust_level: "unattested_none"`, self-attested `fmt: "packed"` credentials report `"self_attested_key_only"`, and default paired mobile keys report `"mobile_secure_store_exportable"` — all with `hardware_attestation_verified: false` and `hardware_assurance_claimed: false`. To enable verified hardware attestation, set `VERIPR_WEBAUTHN_ATTESTATION_ROOTS_PEM` to a trusted CA PEM bundle or file path. VeriPR validates full X.509 chains, validity windows, BasicConstraints, and signatures for **`packed` `x5c`** (plus FIDO AAGUID OID `1.3.6.1.4.1.45724.1.1.4`), **`fido-u2f`**, **`apple` anonymous attestation** (`OID 1.2.840.113635.100.8.2`), and **`android-key`** (`OID 1.3.6.1.4.1.11129.2.1.17`, verifying `attestationChallenge`, rejecting `allApplications [600]`, requiring `teeEnforced` `origin=0` & `purpose=SIGN`). Set `VERIPR_WEBAUTHN_ATTESTATION_CRL_PEM` (PEM text or file path) to enforce issuer-signed X.509 CRL revocation checks against attested chains (forged CRLs are ignored). Set `VERIPR_WEBAUTHN_REQUIRE_HARDWARE_ATTESTATION=1` to reject unattested `none` and `packed_self` credentials. Local desktop plaintext/DPAPI key enrollment (`POST /api/auth/approval-credentials/device-key`) returns HTTP `410 Gone`. See [`docs/mobile-approval-security.md`](mobile-approval-security.md).
- **Approval challenge & pairing-code lockout:** Approval challenges lock out permanently after `3` invalid cryptographic proofs. Pairing sessions (`cp_pairing_sessions`) lock out permanently after `5` failed attempts (wrong code for `pairing_id` or invalid approval payload), in addition to per-IP `auth` rate limiting and a global SQLite `pairing_fail` rate limit (`VERIPR_RATE_LIMIT_PAIRING_GLOBAL`, default `30/min`).
- **Remote job & reservation invariants:** `apply_patch` jobs have `max_attempts = 1` (never auto-requeued on disconnect), require `synced_run` Docker proof on completion, cannot be created with `decision='approved'` via `/api/cloud/jobs`, and release reserved authorizations atomically if cancelled while `queued`. Remote worker lease renewals/completions/failures reject stale workers after `lease_expires_at`.

## Single-Instance Constraint

[`scripts/render_start.sh`](../scripts/render_start.sh) enforces `--workers 1` and [`render.persistent.yaml`](../render.persistent.yaml) pins `numInstances: 1`. Do **not** run multiple `uvicorn` workers or replicas against SQLite + the in-memory `DeviceConnectionHub`:
- Paired device WebSockets are held in-process.
- Multiple writers against network-mounted SQLite risk WAL corruption.
- Horizontal scaling requires migrating state to Postgres and WebSocket fan-out to Redis pub/sub.

## Online WAL Backups, Retention & Integrity Verification

Never copy an active SQLite WAL file directly with `cp` while writes are running. On persistent deployments (`render.persistent.yaml`), [`scripts/render_start.sh`](../scripts/render_start.sh) launches a background scheduled backup loop (`VERIPR_AUTO_BACKUP_INTERVAL_SECS: "86400"`, `VERIPR_BACKUP_KEEP: "7"`, strictly skipped when `$DB_PATH` is under `/tmp/*`). You can also invoke VeriPR's CLI backup/restore commands manually (backed by `sqlite3.Connection.backup()`, `.sha256` sidecars, retention pruning, and `PRAGMA integrity_check`):

```bash
# Create verified online backup with SHA-256 sidecar and keep only newest 7 .db backups
veripr --db /var/data/veripr/veripr.db db backup --dest /var/data/veripr/backups/veripr-$(date -u +%Y%m%dT%H%M%SZ).db --keep 7

# Verify checksum and SQLite integrity without modifying the live DB
veripr --db /var/data/veripr/veripr.db db restore --from /var/data/veripr/backups/veripr-backup.db --verify-only
```

## Recovery Runbook

1. Stop the VeriPR process (`--workers 1`).
2. Run `veripr --db /var/data/veripr/veripr.db db restore --from /var/data/veripr/backups/veripr-backup.db` (saves the previous DB to `*.pre-restore-<timestamp>.bak`, cleans stale `-wal`/`-shm` files, verifies SHA-256 & `PRAGMA integrity_check`).
3. Restart VeriPR: startup lifespan automatically runs `recover_expired_remote_jobs()` to requeue interrupted `review_remote_pr` jobs up to `max_attempts`; persisted `revoked_sessions` and `rate_limit_events` remain intact, and paired desktops recover queued/interrupted `local_desktop` jobs upon WSS reconnection.
