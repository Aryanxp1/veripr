from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import httpx
from fastapi import WebSocket

from .control_plane_models import (
    DeviceCapabilities,
    DevicePlatform,
    DeviceRecord,
    DeviceScope,
    ExecutionTarget,
    JobEvent,
    JobRecord,
    JobStatus,
    JobType,
    NotificationRecord,
    PairingCompleteResponse,
    PairingStartResponse,
    PushTokenRecord,
    SyncedFindingSummary,
    SyncedObservationSummary,
    SyncedRunPayload,
)
from .approval_auth import (
    approval_challenge_digest_b64url,
    b64url_encode,
    canonical_approval_message,
    classify_attestation_assurance,
    load_public_key_pem,
    verify_device_key_proof,
    verify_webauthn_assertion,
)
from .models import ReviewRun

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _utcnow_iso() -> str:
    return _utcnow().isoformat()


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


from .paths import candidate_db_paths


def _default_db_path() -> Path:
    path = candidate_db_paths()[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _generate_pairing_code(length: int = 6) -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))


def build_minimal_synced_run(run: ReviewRun, *, device_id: str) -> SyncedRunPayload:
    """Project a ReviewRun to a minimal synced payload without full source file contents."""
    m = run.metrics
    quarantined = max(0, m.total_candidates - m.verified_count)
    findings = [
        SyncedFindingSummary(
            id=f.id,
            path=f.path,
            title=f.title,
            content=f.content[:2000],
            category=f.category,
            severity=f.severity,
            rule_matched=f.rule_matched,
            status=f.status,
            check_label=f.eval_verdict.check_label,
            turing_used=f.eval_verdict.turing_used,
            faithfulness_score=f.eval_verdict.faithfulness_score,
            groundedness_score=f.eval_verdict.groundedness_score,
            start_line=f.anchor.start_line,
            end_line=f.anchor.end_line,
            existing_code=f.existing_code[:2000],
            suggestion_code=f.suggestion_code[:2000],
            patch_diff=f.patch_diff[:4000],
            patch_valid=f.patch_valid,
            citations=list(f.citations),
            human_decision=f.human_decision,
            sandbox_ran=bool(f.sandbox_verification.ran) if f.sandbox_verification else False,
            sandbox_ok=bool(f.sandbox_verification.ok) if f.sandbox_verification else False,
            sandbox_status=f.sandbox_verification.verification_status if f.sandbox_verification else "unverified",
            sandbox_mode=f.sandbox_verification.sandbox_mode if f.sandbox_verification else "unverified",
            sandbox_summary=(f.sandbox_verification.summary[:400] if f.sandbox_verification else ""),
            filter_reason=f.filter_reason[:400],
            evidence_tier=f.evidence_tier,
            confidence=f.confidence,
            calibrated_confidence=f.calibrated_confidence,
            regression_verification_status=f.regression_verification_status,
        )
        for f in run.findings
    ]
    observations = [
        SyncedObservationSummary(
            obs_id=obs.obs_id,
            tool_name=obs.tool_name,
            target=obs.target,
            summary=obs.summary[:300],
            excerpt=obs.excerpt[:800],
            ok=obs.ok,
        )
        for obs in run.observations[:60]
    ]
    repo_name = Path(run.repo_path).name or run.repo_path
    return SyncedRunPayload(
        run_id=run.run_id,
        owner_id=run.owner_id or "local",
        device_id=device_id,
        repo_name=repo_name,
        target_label=run.target_label,
        created_at=run.created_at,
        model=run.model,
        eval_engine=run.eval_engine,
        trace_id=run.trace_id,
        verified_count=m.verified_count,
        quarantined_count=quarantined,
        total_tokens=m.total_tokens,
        estimated_cost_usd=m.estimated_cost_usd,
        duration_ms=m.duration_ms,
        summary_markdown=run.summary_markdown[:3000],
        findings=findings,
        observations=observations,
    )


def dispatch_expo_push_notifications(
    tokens: list[str],
    title: str,
    body: str,
    *,
    data: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Send real Expo push messages only when VERIPR_ENABLE_EXPO_PUSH=1."""
    if os.getenv("VERIPR_ENABLE_EXPO_PUSH") != "1":
        return False, "VERIPR_ENABLE_EXPO_PUSH is disabled; stored in-app notification only."
    valid_tokens = [t for t in tokens if t.startswith("ExponentPushToken[") or t.startswith("ExpoPushToken[")]
    if not valid_tokens:
        return False, "No valid Expo push tokens registered."
    messages = [
        {
            "to": tok,
            "title": title,
            "body": body,
            "sound": "default",
            "data": data or {},
        }
        for tok in valid_tokens
    ]
    try:
        resp = httpx.post(
            "https://exp.host/--/api/v2/push/send",
            json=messages,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            timeout=10.0,
        )
        if 200 <= resp.status_code < 300:
            return True, f"Sent {len(messages)} Expo push notification(s)."
        return False, f"Expo Push HTTP {resp.status_code}: {resp.text[:200]}"
    except Exception as exc:
        return False, f"Expo Push error: {exc}"


class ControlPlaneStore:
    """SQLite WAL storage for device pairing, jobs, minimal synced runs, push tokens, and notifications."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        explicit = db_path is not None or bool((os.getenv("VERIPR_DB_PATH") or "").strip())
        candidates = [Path(db_path)] if db_path is not None else candidate_db_paths()
        last_err: Exception | None = None
        for candidate in candidates:
            try:
                candidate.parent.mkdir(parents=True, exist_ok=True)
                self.db_path = candidate
                self._init_schema()
                return
            except (PermissionError, OSError, sqlite3.OperationalError) as exc:
                last_err = exc
                if explicit:
                    raise
        assert last_err is not None
        raise last_err

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextlib.contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._session() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS cp_pairing_sessions (
                    pairing_id TEXT PRIMARY KEY,
                    pairing_code TEXT UNIQUE NOT NULL,
                    owner_id TEXT NOT NULL,
                    device_name TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    requested_scopes_json TEXT NOT NULL,
                    failed_attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    locked_at TEXT,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cp_devices (
                    device_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    device_name TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    token_hash TEXT UNIQUE NOT NULL,
                    scopes_json TEXT NOT NULL,
                    capabilities_json TEXT NOT NULL,
                    allowed_repos_json TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    revoked_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_cp_devices_owner ON cp_devices(owner_id);
                CREATE TABLE IF NOT EXISTS cp_jobs (
                    job_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    job_type TEXT NOT NULL,
                    execution_target TEXT NOT NULL,
                    target_device_id TEXT,
                    status TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    dispatch_token TEXT NOT NULL DEFAULT '',
                    dedupe_event_ids_json TEXT NOT NULL DEFAULT '[]',
                    payload_json TEXT NOT NULL,
                    result_run_id TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    events_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cp_jobs_owner ON cp_jobs(owner_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS cp_synced_runs (
                    run_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cp_runs_owner ON cp_synced_runs(owner_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS cp_push_tokens (
                    token_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    device_id TEXT,
                    platform TEXT NOT NULL,
                    expo_push_token TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(owner_id, expo_push_token)
                );
                CREATE TABLE IF NOT EXISTS cp_notifications (
                    notification_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    run_id TEXT,
                    job_id TEXT,
                    read INTEGER NOT NULL DEFAULT 0,
                    push_sent INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cp_notifs_owner ON cp_notifications(owner_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS cp_approval_credentials (
                    credential_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    public_key_pem TEXT NOT NULL,
                    algorithm TEXT NOT NULL,
                    rp_id TEXT NOT NULL DEFAULT '',
                    sign_count INTEGER NOT NULL DEFAULT 0,
                    device_id TEXT NOT NULL DEFAULT '',
                    require_biometric INTEGER NOT NULL DEFAULT 0,
                    attestation_format TEXT NOT NULL DEFAULT 'none',
                    hardware_attestation_verified INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    revoked_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_cp_approval_creds_owner ON cp_approval_credentials(owner_id);
                CREATE TABLE IF NOT EXISTS cp_approval_enrollment_tokens (
                    token_id TEXT PRIMARY KEY,
                    token_hash TEXT UNIQUE NOT NULL,
                    owner_id TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cp_approval_enroll_tokens_owner ON cp_approval_enrollment_tokens(owner_id);
                CREATE TABLE IF NOT EXISTS cp_approval_registration_challenges (
                    challenge_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    rp_id TEXT NOT NULL,
                    challenge_b64url TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    enrollment_token_id TEXT NOT NULL DEFAULT '',
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cp_approval_challenges (
                    challenge_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    finding_id TEXT NOT NULL,
                    patch_hash TEXT NOT NULL,
                    code_hash TEXT NOT NULL DEFAULT '',
                    nonce TEXT NOT NULL DEFAULT '',
                    channel_id TEXT NOT NULL DEFAULT '',
                    failed_attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cp_patch_authorizations (
                    auth_id TEXT PRIMARY KEY,
                    token_hash TEXT UNIQUE NOT NULL,
                    owner_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    finding_id TEXT NOT NULL,
                    patch_hash TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    channel_id TEXT NOT NULL DEFAULT '',
                    credential_id TEXT NOT NULL DEFAULT '',
                    proof_type TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'available',
                    reserved_by_job_id TEXT NOT NULL DEFAULT '',
                    reserved_at TEXT,
                    reservation_expires_at TEXT,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cp_patch_auth_lookup
                    ON cp_patch_authorizations(owner_id, run_id, finding_id);
                """
            )
            # Safe idempotent migrations for existing SQLite databases
            existing_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(cp_jobs)").fetchall()
            }
            for col_name, col_def in (
                ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
                ("max_attempts", "INTEGER NOT NULL DEFAULT 3"),
                ("dispatch_token", "TEXT NOT NULL DEFAULT ''"),
                ("dedupe_event_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("worker_id", "TEXT NOT NULL DEFAULT ''"),
                ("lease_token", "TEXT NOT NULL DEFAULT ''"),
                ("lease_expires_at", "TEXT"),
                ("next_retry_at", "TEXT"),
                ("idempotency_key", "TEXT NOT NULL DEFAULT ''"),
                ("request_fingerprint", "TEXT NOT NULL DEFAULT ''"),
                ("apply_run_id", "TEXT NOT NULL DEFAULT ''"),
                ("apply_finding_id", "TEXT NOT NULL DEFAULT ''"),
                ("approval_auth_id", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE cp_jobs ADD COLUMN {col_name} {col_def}")
            cp_ac_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(cp_approval_challenges)").fetchall()}
            for cname, cdef in (
                ("nonce", "TEXT NOT NULL DEFAULT ''"),
                ("channel_id", "TEXT NOT NULL DEFAULT ''"),
                ("failed_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("max_attempts", "INTEGER NOT NULL DEFAULT 3"),
            ):
                if cname not in cp_ac_cols:
                    conn.execute(f"ALTER TABLE cp_approval_challenges ADD COLUMN {cname} {cdef}")
            cp_pa_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(cp_patch_authorizations)").fetchall()}
            for cname, cdef in (
                ("channel_id", "TEXT NOT NULL DEFAULT ''"),
                ("credential_id", "TEXT NOT NULL DEFAULT ''"),
                ("proof_type", "TEXT NOT NULL DEFAULT ''"),
                ("state", "TEXT NOT NULL DEFAULT 'available'"),
                ("reserved_by_job_id", "TEXT NOT NULL DEFAULT ''"),
                ("reserved_at", "TEXT"),
                ("reservation_expires_at", "TEXT"),
            ):
                if cname not in cp_pa_cols:
                    conn.execute(f"ALTER TABLE cp_patch_authorizations ADD COLUMN {cname} {cdef}")
            cp_cred_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(cp_approval_credentials)").fetchall()}
            for cname, cdef in (
                ("attestation_format", "TEXT NOT NULL DEFAULT 'none'"),
                ("hardware_attestation_verified", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if cname not in cp_cred_cols:
                    conn.execute(f"ALTER TABLE cp_approval_credentials ADD COLUMN {cname} {cdef}")
            cp_pair_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(cp_pairing_sessions)").fetchall()}
            for cname, cdef in (
                ("failed_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("max_attempts", "INTEGER NOT NULL DEFAULT 5"),
                ("locked_at", "TEXT"),
            ):
                if cname not in cp_pair_cols:
                    conn.execute(f"ALTER TABLE cp_pairing_sessions ADD COLUMN {cname} {cdef}")
            cp_rc_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(cp_approval_registration_challenges)").fetchall()}
            if "enrollment_token_id" not in cp_rc_cols:
                conn.execute("ALTER TABLE cp_approval_registration_challenges ADD COLUMN enrollment_token_id TEXT NOT NULL DEFAULT ''")
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_cp_jobs_idempotency
                ON cp_jobs(owner_id, idempotency_key)
                WHERE idempotency_key IS NOT NULL AND idempotency_key != ''
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_cp_jobs_unique_apply
                ON cp_jobs(owner_id, apply_run_id, apply_finding_id)
                WHERE job_type = 'apply_patch' AND apply_run_id != '' AND apply_finding_id != ''
                  AND status IN ('queued', 'dispatched', 'running', 'completed')
                """
            )

    def _row_to_device(self, row: sqlite3.Row, *, online_ids: set[str] | None = None) -> DeviceRecord:
        did = str(row["device_id"])
        return DeviceRecord(
            device_id=did,
            owner_id=str(row["owner_id"]),
            device_name=str(row["device_name"]),
            platform=row["platform"],
            scopes=json.loads(row["scopes_json"]),
            capabilities=DeviceCapabilities.model_validate_json(row["capabilities_json"]),
            allowed_repos=json.loads(row["allowed_repos_json"]),
            online=(did in online_ids) if online_ids is not None else False,
            last_seen_at=str(row["last_seen_at"]),
            created_at=str(row["created_at"]),
            revoked_at=row["revoked_at"],
        )

    def create_pairing_session(
        self,
        *,
        owner_id: str,
        device_name: str,
        platform: DevicePlatform,
        requested_scopes: list[DeviceScope],
        ttl_seconds: int = 600,
        cloud_url: str = "",
    ) -> PairingStartResponse:
        pairing_id = f"pair-{uuid.uuid4().hex[:12]}"
        code = _generate_pairing_code(6)
        now = _utcnow()
        expires = now + timedelta(seconds=max(60, min(3600, int(ttl_seconds))))
        with self._session() as conn:
            for _ in range(5):
                exists = conn.execute(
                    "SELECT 1 FROM cp_pairing_sessions WHERE pairing_code = ?",
                    (code,),
                ).fetchone()
                if not exists:
                    break
                code = _generate_pairing_code(6)
            conn.execute(
                """
                INSERT INTO cp_pairing_sessions
                    (pairing_id, pairing_code, owner_id, device_name, platform, requested_scopes_json, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pairing_id,
                    code,
                    owner_id,
                    device_name.strip(),
                    platform,
                    json.dumps(requested_scopes),
                    expires.isoformat(),
                    now.isoformat(),
                ),
            )
        qr_payload: dict[str, Any] = {
            "v": 1,
            "type": "veripr_pair",
            "pairing_code": code,
            "cloud_url": cloud_url,
            "device_name": device_name.strip(),
            "platform": platform,
            "expires_at": expires.isoformat(),
        }
        return PairingStartResponse(
            pairing_id=pairing_id,
            pairing_code=code,
            device_name=device_name.strip(),
            platform=platform,
            requested_scopes=requested_scopes,
            expires_at=expires.isoformat(),
            qr_payload=qr_payload,
        )

    def complete_pairing(
        self,
        *,
        pairing_code: str,
        pairing_id: str = "",
        capabilities: DeviceCapabilities,
        allowed_repos: list[str],
        cloud_url: str = "",
        approval_public_key_pem: str = "",
        approval_key_algorithm: str = "",
        approval_require_biometric: bool = False,
        approval_key_label: str = "",
    ) -> PairingCompleteResponse:
        norm_code = (pairing_code or "").strip().upper()
        norm_pid = (pairing_id or "").strip()
        key_pem = (approval_public_key_pem or "").strip()
        now = _utcnow()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if norm_pid:
                row = conn.execute(
                    "SELECT * FROM cp_pairing_sessions WHERE pairing_id = ?",
                    (norm_pid,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM cp_pairing_sessions WHERE pairing_code = ?",
                    (norm_code,),
                ).fetchone()
            if not row:
                conn.rollback()
                raise ValueError("Invalid pairing code.")
            row_pid = str(row["pairing_id"])
            if row["locked_at"]:
                conn.rollback()
                raise ValueError("Pairing session is locked due to too many failed attempts.")
            if row["consumed_at"]:
                conn.rollback()
                raise ValueError("Pairing code has already been used.")
            expires = datetime.fromisoformat(str(row["expires_at"]))
            if expires < now:
                conn.rollback()
                raise ValueError("Pairing code has expired.")

            def _record_pair_failure(reason: str) -> None:
                fails = int(row["failed_attempts"] or 0) + 1
                max_f = max(1, int(row["max_attempts"] or 5))
                if fails >= max_f:
                    conn.execute(
                        "UPDATE cp_pairing_sessions SET failed_attempts = ?, locked_at = ? WHERE pairing_id = ?",
                        (fails, now.isoformat(), row_pid),
                    )
                    conn.commit()
                    raise ValueError(f"{reason} Pairing session locked after {fails} failed attempts.")
                conn.execute(
                    "UPDATE cp_pairing_sessions SET failed_attempts = ? WHERE pairing_id = ?",
                    (fails, row_pid),
                )
                conn.commit()
                raise ValueError(reason)

            if not hmac.compare_digest(str(row["pairing_code"]).upper(), norm_code):
                _record_pair_failure("Invalid pairing code.")

            detected_alg = ""
            if key_pem:
                try:
                    _, detected_alg = load_public_key_pem(key_pem)
                except ValueError as exc:
                    _record_pair_failure(str(exc))
                if approval_key_algorithm.strip() and approval_key_algorithm.strip() != detected_alg:
                    _record_pair_failure(
                        f"approval_key_algorithm {approval_key_algorithm!r} does not match public key ({detected_alg})."
                    )
            platform_val = str(row["platform"])
            if key_pem:
                if platform_val in {"windows", "macos", "linux", "web"}:
                    _record_pair_failure(
                        "Desktop and web clients cannot enroll device_key credentials during pairing; "
                        "use WebAuthn passkeys (UV=1) with a one-time enrollment token."
                    )
                if not approval_require_biometric:
                    _record_pair_failure(
                        "Mobile device approval keys must require biometric confirmation (approval_require_biometric=true)."
                    )

            device_id = f"dev-{uuid.uuid4().hex[:12]}"
            secret = secrets.token_urlsafe(32)
            raw_token = f"vprd_{device_id}.{secret}"
            token_hash = _hash_token(raw_token)
            scopes = json.loads(row["requested_scopes_json"])
            owner_id = str(row["owner_id"])

            cur = conn.execute(
                "UPDATE cp_pairing_sessions SET consumed_at = ? WHERE pairing_id = ? AND consumed_at IS NULL AND locked_at IS NULL",
                (now.isoformat(), row_pid),
            )
            if cur.rowcount != 1:
                conn.rollback()
                raise ValueError("Pairing code has already been used or locked.")
            conn.execute(
                """
                INSERT INTO cp_devices
                    (device_id, owner_id, device_name, platform, token_hash, scopes_json, capabilities_json, allowed_repos_json, last_seen_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_id,
                    owner_id,
                    str(row["device_name"]),
                    platform_val,
                    token_hash,
                    json.dumps(scopes),
                    capabilities.model_dump_json(),
                    json.dumps(allowed_repos),
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            if key_pem:
                cred_id = f"dkey-{device_id}"
                conn.execute(
                    """
                    INSERT INTO cp_approval_credentials
                        (credential_id, owner_id, kind, label, public_key_pem, algorithm, rp_id, sign_count, device_id, require_biometric, attestation_format, hardware_attestation_verified, created_at, revoked_at)
                    VALUES (?, ?, 'device_key', ?, ?, ?, '', 0, ?, 1, 'mobile_secure_store_exportable', 0, ?, NULL)
                    """,
                    (
                        cred_id,
                        owner_id,
                        (approval_key_label or f"{row['device_name']} approval key")[:120],
                        key_pem,
                        detected_alg,
                        device_id,
                        now.isoformat(),
                    ),
                )
            dev_row = conn.execute("SELECT * FROM cp_devices WHERE device_id = ?", (device_id,)).fetchone()
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()
        return PairingCompleteResponse(
            device=self._row_to_device(dev_row),
            device_token=raw_token,
            cloud_url=cloud_url,
        )

    def authenticate_device_token(self, raw_token: str) -> tuple[DeviceRecord, str, list[str]] | None:
        candidate = (raw_token or "").strip()
        if not candidate.startswith("vprd_") or "." not in candidate:
            return None
        cand_hash = _hash_token(candidate)
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM cp_devices WHERE revoked_at IS NULL",
            ).fetchall()
        matched: sqlite3.Row | None = None
        for row in rows:
            if hmac.compare_digest(cand_hash, str(row["token_hash"])):
                matched = row
        if matched is None:
            return None
        dev = self._row_to_device(matched)
        return dev, dev.owner_id, list(dev.scopes)

    def list_devices(self, owner_id: str, *, online_ids: set[str] | None = None) -> list[DeviceRecord]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM cp_devices WHERE owner_id = ? ORDER BY created_at DESC",
                (owner_id,),
            ).fetchall()
        return [self._row_to_device(r, online_ids=online_ids) for r in rows]

    def get_device(
        self,
        device_id: str,
        owner_id: str,
        *,
        online_ids: set[str] | None = None,
    ) -> DeviceRecord | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_devices WHERE device_id = ? AND owner_id = ?",
                (device_id, owner_id),
            ).fetchone()
        if not row:
            return None
        return self._row_to_device(row, online_ids=online_ids)

    def revoke_device(self, device_id: str, owner_id: str) -> bool:
        now = _utcnow_iso()
        with self._session() as conn:
            cur = conn.execute(
                "UPDATE cp_devices SET revoked_at = ? WHERE device_id = ? AND owner_id = ? AND revoked_at IS NULL",
                (now, device_id, owner_id),
            )
            if cur.rowcount > 0:
                conn.execute(
                    "UPDATE cp_approval_credentials SET revoked_at = ? WHERE device_id = ? AND owner_id = ? AND revoked_at IS NULL",
                    (now, device_id, owner_id),
                )
            return cur.rowcount > 0

    def resolve_target_device(
        self,
        owner_id: str,
        *,
        target_device_id: str | None,
        online_ids: set[str],
        require_scope: str = "worker:execute",
    ) -> tuple[DeviceRecord | None, int, str]:
        """Unified validation for BOTH explicit and automatic target-device selection."""
        if target_device_id:
            dev = self.get_device(target_device_id, owner_id, online_ids=online_ids)
            if dev is None:
                return None, 404, "Target desktop device not found."
            if dev.revoked_at is not None:
                return None, 403, "Target desktop device has been revoked."
            if require_scope and require_scope not in dev.scopes:
                return None, 403, f"Target device {dev.device_id} lacks required scope: {require_scope}."
            if not dev.online:
                return None, 409, f"Target desktop device {dev.device_id} is offline and cannot accept work."
            return dev, 200, ""
        devs = self.list_devices(owner_id, online_ids=online_ids)
        chosen = next(
            (d for d in devs if d.revoked_at is None and d.online and (not require_scope or require_scope in d.scopes)),
            None,
        )
        if chosen is None:
            return None, 409, "No online desktop device with worker:execute scope is available for local execution."
        return chosen, 200, ""

    def update_device_heartbeat(
        self,
        device_id: str,
        owner_id: str,
        *,
        capabilities: DeviceCapabilities | None = None,
        allowed_repos: list[str] | None = None,
    ) -> None:
        now = _utcnow_iso()
        with self._session() as conn:
            if capabilities is not None and allowed_repos is not None:
                conn.execute(
                    "UPDATE cp_devices SET last_seen_at = ?, capabilities_json = ?, allowed_repos_json = ? WHERE device_id = ? AND owner_id = ?",
                    (now, capabilities.model_dump_json(), json.dumps(allowed_repos), device_id, owner_id),
                )
            elif capabilities is not None:
                conn.execute(
                    "UPDATE cp_devices SET last_seen_at = ?, capabilities_json = ? WHERE device_id = ? AND owner_id = ?",
                    (now, capabilities.model_dump_json(), device_id, owner_id),
                )
            else:
                conn.execute(
                    "UPDATE cp_devices SET last_seen_at = ? WHERE device_id = ? AND owner_id = ?",
                    (now, device_id, owner_id),
                )

    def _row_to_job(self, row: sqlite3.Row) -> JobRecord:
        raw_events = json.loads(row["events_json"] or "[]")
        keys = set(row.keys())
        return JobRecord(
            job_id=str(row["job_id"]),
            owner_id=str(row["owner_id"]),
            job_type=row["job_type"],
            execution_target=row["execution_target"],
            target_device_id=row["target_device_id"],
            status=row["status"],
            attempt_count=int(row["attempt_count"]) if "attempt_count" in keys else 0,
            max_attempts=int(row["max_attempts"]) if "max_attempts" in keys else 3,
            payload=json.loads(row["payload_json"] or "{}"),
            result_run_id=row["result_run_id"],
            error=str(row["error"] or ""),
            events=[JobEvent.model_validate(ev) for ev in raw_events],
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def create_job(
        self,
        *,
        owner_id: str,
        job_type: JobType,
        execution_target: ExecutionTarget,
        target_device_id: str | None,
        payload: dict[str, Any],
    ) -> JobRecord:
        job_id = f"job-{uuid.uuid4().hex[:12]}"
        now = _utcnow_iso()
        events = [JobEvent(seq=1, kind="queued", message=f"Queued {job_type} ({execution_target}).", created_at=now).model_dump()]
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO cp_jobs
                    (job_id, owner_id, job_type, execution_target, target_device_id, status, payload_json, events_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)
                """,
                (
                    job_id,
                    owner_id,
                    job_type,
                    execution_target,
                    target_device_id,
                    json.dumps(payload),
                    json.dumps(events),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(row)

    def get_job(self, job_id: str, owner_id: str) -> JobRecord | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ?",
                (job_id, owner_id),
            ).fetchone()
        if not row:
            return None
        return self._row_to_job(row)

    def list_jobs(self, owner_id: str, limit: int = 50) -> list[JobRecord]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM cp_jobs WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?",
                (owner_id, limit),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def update_job_status(
        self,
        job_id: str,
        owner_id: str,
        status: JobStatus,
        *,
        error: str | None = None,
        result_run_id: str | None = None,
    ) -> JobRecord | None:
        now = _utcnow_iso()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ?",
                (job_id, owner_id),
            ).fetchone()
            if not row:
                return None
            new_err = str(row["error"] or "") if error is None else error
            new_run = row["result_run_id"] if result_run_id is None else result_run_id
            conn.execute(
                "UPDATE cp_jobs SET status = ?, error = ?, result_run_id = ?, updated_at = ? WHERE job_id = ? AND owner_id = ?",
                (status, new_err, new_run, now, job_id, owner_id),
            )
            updated = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(updated)

    def append_job_event(
        self,
        job_id: str,
        owner_id: str,
        *,
        kind: str,
        message: str,
        data: dict[str, Any] | None = None,
        new_status: JobStatus | None = None,
    ) -> JobRecord | None:
        now = _utcnow_iso()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ?",
                (job_id, owner_id),
            ).fetchone()
            if not row:
                return None
            events = json.loads(row["events_json"] or "[]")
            events.append(
                JobEvent(
                    seq=len(events) + 1,
                    kind=kind,
                    message=message[:500],
                    created_at=now,
                    data=data or {},
                ).model_dump()
            )
            events = events[-100:]
            status = new_status or row["status"]
            conn.execute(
                "UPDATE cp_jobs SET events_json = ?, status = ?, updated_at = ? WHERE job_id = ? AND owner_id = ?",
                (json.dumps(events), status, now, job_id, owner_id),
            )
            updated = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(updated)

    def cancel_job(self, job_id: str, owner_id: str) -> JobRecord | None:
        now = _utcnow_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ?",
                (job_id, owner_id),
            ).fetchone()
            if not row:
                conn.rollback()
                return None
            cur_status = str(row["status"])
            if cur_status in {"completed", "failed", "cancelled"}:
                conn.commit()
                return self._row_to_job(row)
            events = json.loads(row["events_json"] or "[]")
            events.append(
                JobEvent(
                    seq=len(events) + 1,
                    kind="cancelled",
                    message="Cancellation requested by user.",
                    created_at=now,
                ).model_dump()
            )
            events = events[-100:]
            conn.execute(
                """
                UPDATE cp_jobs
                SET status = 'cancelled', dispatch_token = '', worker_id = '', lease_token = '',
                    lease_expires_at = NULL, next_retry_at = NULL, events_json = ?, updated_at = ?
                WHERE job_id = ? AND owner_id = ? AND status IN ('queued', 'dispatched', 'running')
                """,
                (json.dumps(events), now, job_id, owner_id),
            )
            auth_id = str(row["approval_auth_id"] or "") if "approval_auth_id" in row.keys() else ""
            if auth_id and cur_status == "queued":
                conn.execute(
                    """
                    UPDATE cp_patch_authorizations
                    SET state = 'available', reserved_by_job_id = '', reserved_at = NULL, reservation_expires_at = NULL
                    WHERE auth_id = ? AND state = 'reserved' AND reserved_by_job_id = ? AND consumed_at IS NULL
                    """,
                    (auth_id, job_id),
                )
            updated = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
            conn.commit()
            return self._row_to_job(updated)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def mark_job_dispatched(
        self,
        job_id: str,
        owner_id: str,
        device_id: str,
    ) -> tuple[JobRecord | None, str]:
        """Atomically move a queued job targeting device_id to dispatched with a fresh dispatch_token."""
        now = _utcnow_iso()
        dispatch_token = secrets.token_hex(16)
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ? AND target_device_id = ?",
                (job_id, owner_id, device_id),
            ).fetchone()
            if not row or str(row["status"]) != "queued":
                return None, ""
            if str(row["execution_target"]) != "local_desktop":
                return None, ""
            next_attempt = int(row["attempt_count"] or 0) + 1
            events = json.loads(row["events_json"] or "[]")
            events.append(
                JobEvent(
                    seq=len(events) + 1,
                    kind="dispatched",
                    message=f"Dispatched attempt {next_attempt} to desktop {device_id}.",
                    created_at=now,
                    data={"attempt": next_attempt},
                ).model_dump()
            )
            events = events[-100:]
            cur = conn.execute(
                """
                UPDATE cp_jobs
                SET status = 'dispatched', attempt_count = ?, dispatch_token = ?, events_json = ?, updated_at = ?
                WHERE job_id = ? AND owner_id = ? AND target_device_id = ? AND status = 'queued'
                """,
                (next_attempt, dispatch_token, json.dumps(events), now, job_id, owner_id, device_id),
            )
            if cur.rowcount != 1:
                return None, ""
            updated = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(updated), dispatch_token

    def list_queued_jobs_for_device(self, owner_id: str, device_id: str, limit: int = 50) -> list[JobRecord]:
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM cp_jobs
                WHERE owner_id = ? AND target_device_id = ? AND execution_target = 'local_desktop' AND status = 'queued'
                ORDER BY created_at ASC LIMIT ?
                """,
                (owner_id, device_id, limit),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def requeue_interrupted_jobs_for_device(
        self,
        owner_id: str,
        device_id: str,
        *,
        reason: str = "Desktop disconnected while job was in flight.",
    ) -> list[JobRecord]:
        """Requeue interrupted dispatched/running jobs up to max_attempts; fail permanently if exhausted."""
        now = _utcnow_iso()
        changed: list[JobRecord] = []
        exhausted: list[JobRecord] = []
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM cp_jobs
                WHERE owner_id = ? AND target_device_id = ? AND execution_target = 'local_desktop'
                  AND status IN ('dispatched', 'running')
                ORDER BY created_at ASC
                """,
                (owner_id, device_id),
            ).fetchall()
            for row in rows:
                attempts = int(row["attempt_count"] or 0)
                max_att = max(1, int(row["max_attempts"] or 3))
                is_apply = str(row["job_type"]) == "apply_patch"
                events = json.loads(row["events_json"] or "[]")
                if not is_apply and attempts < max_att:
                    next_status = "queued"
                    events.append(
                        JobEvent(
                            seq=len(events) + 1,
                            kind="requeued",
                            message=f"{reason} Requeued for retry ({attempts}/{max_att}).",
                            created_at=now,
                        ).model_dump()
                    )
                    err_val = ""
                else:
                    next_status = "failed"
                    err_val = (
                        f"{reason} Interrupted apply_patch jobs are never auto-requeued to prevent double application."
                        if is_apply
                        else f"{reason} Exceeded max attempts ({attempts}/{max_att})."
                    )
                    events.append(
                        JobEvent(
                            seq=len(events) + 1,
                            kind="failed",
                            message=err_val,
                            created_at=now,
                        ).model_dump()
                    )
                events = events[-100:]
                conn.execute(
                    """
                    UPDATE cp_jobs
                    SET status = ?, dispatch_token = '', error = ?, events_json = ?, updated_at = ?
                    WHERE job_id = ? AND owner_id = ? AND status IN ('dispatched', 'running')
                    """,
                    (next_status, err_val, json.dumps(events), now, str(row["job_id"]), owner_id),
                )
                upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (str(row["job_id"]),)).fetchone()
                if upd:
                    rec = self._row_to_job(upd)
                    changed.append(rec)
                    if next_status == "failed":
                        exhausted.append(rec)
        for job in exhausted:
            self.create_notification(
                owner_id=owner_id,
                kind="job_failed",
                title=f"{job.job_type} failed",
                body=job.error,
                job_id=job.job_id,
            )
        return changed

    def fail_jobs_for_revoked_device(self, owner_id: str, device_id: str) -> list[JobRecord]:
        now = _utcnow_iso()
        failed: list[JobRecord] = []
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM cp_jobs
                WHERE owner_id = ? AND target_device_id = ? AND status IN ('queued', 'dispatched', 'running')
                """,
                (owner_id, device_id),
            ).fetchall()
            for row in rows:
                events = json.loads(row["events_json"] or "[]")
                msg = f"Target device {device_id} was revoked."
                events.append(
                    JobEvent(seq=len(events) + 1, kind="failed", message=msg, created_at=now).model_dump()
                )
                events = events[-100:]
                conn.execute(
                    """
                    UPDATE cp_jobs
                    SET status = 'failed', dispatch_token = '', error = ?, events_json = ?, updated_at = ?
                    WHERE job_id = ? AND owner_id = ?
                    """,
                    (msg, json.dumps(events), now, str(row["job_id"]), owner_id),
                )
                upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (str(row["job_id"]),)).fetchone()
                if upd:
                    failed.append(self._row_to_job(upd))
        return failed

    def claim_next_remote_job(
        self,
        worker_id: str,
        *,
        lease_seconds: int = 120,
        now: datetime | None = None,
    ) -> tuple[JobRecord, str] | None:
        """Atomically claim the oldest eligible queued remote_worker job with a bounded lease."""
        eff_now = now or _utcnow()
        now_iso = eff_now.isoformat()
        lease_exp = (eff_now + timedelta(seconds=max(5, int(lease_seconds)))).isoformat()
        lease_token = secrets.token_hex(16)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """
                SELECT * FROM cp_jobs
                WHERE execution_target = 'remote_worker'
                  AND status = 'queued'
                  AND attempt_count < COALESCE(max_attempts, 3)
                ORDER BY created_at ASC
                """
            ).fetchall()
            chosen: sqlite3.Row | None = None
            for row in rows:
                nra = row["next_retry_at"]
                if nra and datetime.fromisoformat(str(nra)) > eff_now:
                    continue
                chosen = row
                break
            if chosen is None:
                conn.rollback()
                return None
            next_attempt = int(chosen["attempt_count"] or 0) + 1
            events = json.loads(chosen["events_json"] or "[]")
            events.append(
                JobEvent(
                    seq=len(events) + 1,
                    kind="claimed",
                    message=f"Claimed attempt {next_attempt} by remote worker {worker_id}.",
                    created_at=now_iso,
                    data={"worker_id": worker_id, "attempt": next_attempt, "lease_expires_at": lease_exp},
                ).model_dump()
            )
            events = events[-100:]
            cur = conn.execute(
                """
                UPDATE cp_jobs
                SET status = 'running', attempt_count = ?, worker_id = ?, lease_token = ?,
                    lease_expires_at = ?, next_retry_at = NULL, events_json = ?, updated_at = ?
                WHERE job_id = ? AND status = 'queued'
                """,
                (next_attempt, worker_id, lease_token, lease_exp, json.dumps(events), now_iso, str(chosen["job_id"])),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return None
            upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (str(chosen["job_id"]),)).fetchone()
            conn.commit()
            return self._row_to_job(upd), lease_token
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def claim_specific_remote_job(
        self,
        job_id: str,
        owner_id: str,
        worker_id: str,
        *,
        lease_seconds: int = 120,
        now: datetime | None = None,
    ) -> tuple[JobRecord, str] | None:
        """Atomically claim a specific queued remote_worker job by ID with a bounded lease."""
        eff_now = now or _utcnow()
        now_iso = eff_now.isoformat()
        lease_exp = (eff_now + timedelta(seconds=max(5, int(lease_seconds)))).isoformat()
        lease_token = secrets.token_hex(16)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM cp_jobs
                WHERE job_id = ? AND owner_id = ?
                  AND execution_target = 'remote_worker'
                  AND status = 'queued'
                  AND attempt_count < COALESCE(max_attempts, 3)
                """,
                (job_id, owner_id),
            ).fetchone()
            if row is None:
                conn.rollback()
                return None
            nra = row["next_retry_at"]
            if nra and datetime.fromisoformat(str(nra)) > eff_now:
                conn.rollback()
                return None
            next_attempt = int(row["attempt_count"] or 0) + 1
            events = json.loads(row["events_json"] or "[]")
            events.append(
                JobEvent(
                    seq=len(events) + 1,
                    kind="claimed",
                    message=f"Claimed attempt {next_attempt} by remote worker {worker_id}.",
                    created_at=now_iso,
                    data={"worker_id": worker_id, "attempt": next_attempt, "lease_expires_at": lease_exp},
                ).model_dump()
            )
            events = events[-100:]
            cur = conn.execute(
                """
                UPDATE cp_jobs
                SET status = 'running', attempt_count = ?, worker_id = ?, lease_token = ?,
                    lease_expires_at = ?, next_retry_at = NULL, events_json = ?, updated_at = ?
                WHERE job_id = ? AND owner_id = ? AND status = 'queued'
                """,
                (next_attempt, worker_id, lease_token, lease_exp, json.dumps(events), now_iso, job_id, owner_id),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return None
            upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
            conn.commit()
            return self._row_to_job(upd), lease_token
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def renew_remote_job_lease(
        self,
        job_id: str,
        worker_id: str,
        lease_token: str,
        *,
        lease_seconds: int = 120,
    ) -> bool:
        now = _utcnow()
        lease_exp = (now + timedelta(seconds=max(5, int(lease_seconds)))).isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT lease_expires_at FROM cp_jobs
                WHERE job_id = ? AND execution_target = 'remote_worker'
                  AND status = 'running' AND worker_id = ? AND lease_token = ?
                """,
                (job_id, worker_id, lease_token),
            ).fetchone()
            if row is None:
                conn.rollback()
                return False
            exp_raw = row["lease_expires_at"]
            if exp_raw:
                try:
                    if datetime.fromisoformat(str(exp_raw)) <= now:
                        conn.rollback()
                        return False
                except ValueError:
                    conn.rollback()
                    return False
            cur = conn.execute(
                """
                UPDATE cp_jobs
                SET lease_expires_at = ?, updated_at = ?
                WHERE job_id = ? AND execution_target = 'remote_worker'
                  AND status = 'running' AND worker_id = ? AND lease_token = ?
                """,
                (lease_exp, now.isoformat(), job_id, worker_id, lease_token),
            )
            conn.commit()
            return cur.rowcount == 1
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def recover_expired_remote_jobs(
        self,
        *,
        now: datetime | None = None,
        reason: str = "Remote worker lease expired before completion.",
    ) -> list[JobRecord]:
        """Requeue remote_worker jobs whose lease expired; fail permanently when max_attempts exhausted."""
        eff_now = now or _utcnow()
        now_iso = eff_now.isoformat()
        changed: list[JobRecord] = []
        exhausted: list[JobRecord] = []
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM cp_jobs
                WHERE execution_target = 'remote_worker'
                  AND status IN ('dispatched', 'running')
                ORDER BY created_at ASC
                """
            ).fetchall()
            for row in rows:
                exp_raw = row["lease_expires_at"]
                if exp_raw:
                    try:
                        if datetime.fromisoformat(str(exp_raw)) > eff_now:
                            continue
                    except ValueError:
                        pass
                attempts = int(row["attempt_count"] or 0)
                max_att = max(1, int(row["max_attempts"] or 3))
                events = json.loads(row["events_json"] or "[]")
                if attempts < max_att:
                    next_status = "queued"
                    err_val = ""
                    events.append(
                        JobEvent(
                            seq=len(events) + 1,
                            kind="requeued",
                            message=f"{reason} Requeued for retry ({attempts}/{max_att}).",
                            created_at=now_iso,
                        ).model_dump()
                    )
                else:
                    next_status = "failed"
                    err_val = f"{reason} Exceeded max attempts ({attempts}/{max_att})."
                    events.append(
                        JobEvent(
                            seq=len(events) + 1,
                            kind="failed",
                            message=err_val,
                            created_at=now_iso,
                        ).model_dump()
                    )
                events = events[-100:]
                cur = conn.execute(
                    """
                    UPDATE cp_jobs
                    SET status = ?, worker_id = '', lease_token = '', lease_expires_at = NULL,
                        next_retry_at = NULL, error = ?, events_json = ?, updated_at = ?
                    WHERE job_id = ? AND status IN ('dispatched', 'running')
                    """,
                    (next_status, err_val, json.dumps(events), now_iso, str(row["job_id"])),
                )
                if cur.rowcount == 1:
                    upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (str(row["job_id"]),)).fetchone()
                    if upd:
                        rec = self._row_to_job(upd)
                        changed.append(rec)
                        if next_status == "failed":
                            exhausted.append(rec)
        for job in exhausted:
            self.create_notification(
                owner_id=job.owner_id,
                kind="job_failed",
                title=f"{job.job_type} failed",
                body=job.error,
                job_id=job.job_id,
            )
        return changed

    def complete_remote_job(
        self,
        job_id: str,
        owner_id: str,
        worker_id: str,
        lease_token: str,
        synced: SyncedRunPayload,
        *,
        message: str = "",
    ) -> tuple[JobRecord | None, bool]:
        """Lease-bound idempotent completion of a remote PR job (returns (job, newly_completed))."""
        eff_now = _utcnow()
        now_iso = eff_now.isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ? AND execution_target = 'remote_worker'",
                (job_id, owner_id),
            ).fetchone()
            if row is None:
                conn.rollback()
                return None, False
            if str(row["status"]) == "completed" and str(row["result_run_id"] or "") == synced.run_id:
                conn.commit()
                return self._row_to_job(row), False
            if str(row["status"]) != "running":
                conn.rollback()
                return None, False
            if str(row["worker_id"] or "") != worker_id or not lease_token or not hmac.compare_digest(str(row["lease_token"] or ""), lease_token):
                conn.rollback()
                return None, False
            exp_raw = row["lease_expires_at"]
            if exp_raw:
                try:
                    if datetime.fromisoformat(str(exp_raw)) <= eff_now:
                        conn.rollback()
                        return None, False
                except ValueError:
                    conn.rollback()
                    return None, False
            existing_run = conn.execute(
                "SELECT owner_id, device_id FROM cp_synced_runs WHERE run_id = ?",
                (synced.run_id,),
            ).fetchone()
            if existing_run is not None and (str(existing_run["owner_id"]) != owner_id or str(existing_run["device_id"]) != "remote-worker"):
                conn.rollback()
                return None, False
            synced.owner_id = owner_id
            synced.device_id = "remote-worker"
            conn.execute(
                """
                INSERT OR REPLACE INTO cp_synced_runs (run_id, owner_id, device_id, created_at, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (synced.run_id, owner_id, "remote-worker", synced.created_at, synced.model_dump_json()),
            )
            events = json.loads(row["events_json"] or "[]")
            note = message or f"Completed remote review: {synced.verified_count} verified, {synced.quarantined_count} quarantined."
            events.append(JobEvent(seq=len(events) + 1, kind="completed", message=note[:500], created_at=now_iso).model_dump())
            events = events[-100:]
            cur = conn.execute(
                """
                UPDATE cp_jobs
                SET status = 'completed', result_run_id = ?, error = '', worker_id = '',
                    lease_token = '', lease_expires_at = NULL, next_retry_at = NULL,
                    events_json = ?, updated_at = ?
                WHERE job_id = ? AND owner_id = ? AND status = 'running' AND worker_id = ? AND lease_token = ?
                """,
                (synced.run_id, json.dumps(events), now_iso, job_id, owner_id, worker_id, lease_token),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return None, False
            upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
            job = self._row_to_job(upd)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        self.create_notification(
            owner_id=owner_id,
            kind="review_completed",
            title=f"Remote PR Review Complete: {job.payload.get('pr_ref') or synced.target_label}",
            body=f"{synced.verified_count} verified, {synced.quarantined_count} quarantined ({synced.model}).",
            run_id=synced.run_id,
            job_id=job_id,
        )
        return job, True

    def fail_remote_job(
        self,
        job_id: str,
        owner_id: str,
        worker_id: str,
        lease_token: str,
        error: str,
        *,
        retryable: bool = True,
        retry_backoff_seconds: float = 1.0,
    ) -> JobRecord | None:
        """Lease-bound failure recording with bounded retry scheduling and permanent failure notification."""
        eff_now = _utcnow()
        now_iso = eff_now.isoformat()
        err_text = (error or "Remote worker execution error")[:500]
        exhausted = False
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ? AND execution_target = 'remote_worker'",
                (job_id, owner_id),
            ).fetchone()
            if row is None or str(row["status"]) != "running":
                conn.rollback()
                return None
            if str(row["worker_id"] or "") != worker_id or not lease_token or not hmac.compare_digest(str(row["lease_token"] or ""), lease_token):
                conn.rollback()
                return None
            exp_raw = row["lease_expires_at"]
            if exp_raw:
                try:
                    if datetime.fromisoformat(str(exp_raw)) <= eff_now:
                        conn.rollback()
                        return None
                except ValueError:
                    conn.rollback()
                    return None
            attempts = int(row["attempt_count"] or 0)
            max_att = max(1, int(row["max_attempts"] or 3))
            events = json.loads(row["events_json"] or "[]")
            if retryable and attempts < max_att:
                next_status = "queued"
                delay = max(0.0, float(retry_backoff_seconds)) * (2 ** max(0, attempts - 1))
                next_retry_at = (eff_now + timedelta(seconds=min(delay, 60.0))).isoformat() if delay > 0 else None
                events.append(
                    JobEvent(
                        seq=len(events) + 1,
                        kind="retry_scheduled",
                        message=f"Attempt {attempts}/{max_att} failed ({err_text}); requeued.",
                        created_at=now_iso,
                    ).model_dump()
                )
            else:
                next_status = "failed"
                next_retry_at = None
                exhausted = True
                events.append(
                    JobEvent(
                        seq=len(events) + 1,
                        kind="failed",
                        message=f"Remote PR review failed: {err_text}",
                        created_at=now_iso,
                    ).model_dump()
                )
            events = events[-100:]
            cur = conn.execute(
                """
                UPDATE cp_jobs
                SET status = ?, error = ?, worker_id = '', lease_token = '',
                    lease_expires_at = NULL, next_retry_at = ?, events_json = ?, updated_at = ?
                WHERE job_id = ? AND owner_id = ? AND status = 'running' AND worker_id = ? AND lease_token = ?
                """,
                (next_status, err_text, next_retry_at, json.dumps(events), now_iso, job_id, owner_id, worker_id, lease_token),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return None
            upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
            job = self._row_to_job(upd)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if exhausted:
            self.create_notification(
                owner_id=owner_id,
                kind="review_failed",
                title=f"Remote PR Review Failed: {job.payload.get('pr_ref') or job.job_id}",
                body=err_text[:300],
                job_id=job_id,
            )
        return job

    def _validate_device_job_row(
        self,
        row: sqlite3.Row | None,
        *,
        owner_id: str,
        device_id: str,
        job_type: str | None = None,
        attempt: int | None = None,
        dispatch_token: str = "",
    ) -> str | None:
        if row is None:
            return "Job not found for authenticated owner."
        if str(row["owner_id"]) != owner_id:
            return "Job owner mismatch."
        if str(row["execution_target"]) != "local_desktop":
            return "Device cannot report status for non-desktop job."
        if str(row["target_device_id"] or "") != device_id:
            return "Job is not assigned to this device."
        if str(row["status"]) not in {"dispatched", "running"}:
            return f"Job is not active/dispatched (current status={row['status']})."
        if job_type is not None and str(row["job_type"]) != str(job_type):
            return f"Job type mismatch (expected={row['job_type']}, got={job_type})."
        expected_tok = str(row["dispatch_token"] or "")
        if expected_tok:
            if not dispatch_token or not hmac.compare_digest(expected_tok, dispatch_token):
                return "Invalid or stale dispatch_token for job."
        if attempt is not None and int(row["attempt_count"] or 0) > 0 and int(attempt) != int(row["attempt_count"]):
            return f"Job attempt mismatch (expected={row['attempt_count']}, got={attempt})."
        return None

    def validate_and_record_device_progress(
        self,
        job_id: str,
        owner_id: str,
        device_id: str,
        *,
        job_type: str | None = None,
        attempt: int | None = None,
        dispatch_token: str = "",
        event_id: str = "",
        kind: str = "step",
        message: str = "",
        data: dict[str, Any] | None = None,
    ) -> tuple[JobRecord | None, str]:
        now = _utcnow_iso()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ?",
                (job_id, owner_id),
            ).fetchone()
            err = self._validate_device_job_row(
                row,
                owner_id=owner_id,
                device_id=device_id,
                job_type=job_type,
                attempt=attempt,
                dispatch_token=dispatch_token,
            )
            if err:
                return None, err
            dedupe = json.loads(row["dedupe_event_ids_json"] or "[]")
            if event_id and event_id in dedupe:
                return self._row_to_job(row), ""
            if event_id:
                dedupe.append(event_id)
                dedupe = dedupe[-200:]
            events = json.loads(row["events_json"] or "[]")
            events.append(
                JobEvent(
                    seq=len(events) + 1,
                    kind=kind,
                    message=message[:500],
                    created_at=now,
                    data=data or {},
                ).model_dump()
            )
            events = events[-100:]
            cur = conn.execute(
                """
                UPDATE cp_jobs
                SET events_json = ?, dedupe_event_ids_json = ?, status = 'running', updated_at = ?
                WHERE job_id = ? AND owner_id = ? AND target_device_id = ? AND status IN ('dispatched', 'running')
                """,
                (json.dumps(events), json.dumps(dedupe), now, job_id, owner_id, device_id),
            )
            if cur.rowcount != 1:
                return None, "Job state changed concurrently."
            upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(upd), ""

    def validate_and_complete_device_job(
        self,
        job_id: str,
        owner_id: str,
        device_id: str,
        *,
        ok: bool,
        message: str = "",
        job_type: str | None = None,
        attempt: int | None = None,
        dispatch_token: str = "",
        synced_run: SyncedRunPayload | None = None,
    ) -> tuple[JobRecord | None, SyncedRunPayload | None, str]:
        now = _utcnow_iso()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ?",
                (job_id, owner_id),
            ).fetchone()
            err = self._validate_device_job_row(
                row,
                owner_id=owner_id,
                device_id=device_id,
                job_type=job_type,
                attempt=attempt,
                dispatch_token=dispatch_token,
            )
            if err:
                return None, None, err

            actual_job_type = str(row["job_type"])
            job_payload = json.loads(row["payload_json"] or "{}")
            expected_run_id = str(job_payload.get("run_id") or "")
            expected_finding_id = str(job_payload.get("finding_id") or "")
            result_run_id: str | None = None
            saved_run: SyncedRunPayload | None = None

            if actual_job_type == "apply_patch" and ok and synced_run is None:
                return None, None, "apply_patch completion requires synced_run with server-verified Docker proof."

            if synced_run is not None:
                if synced_run.owner_id not in {"", "local", owner_id}:
                    return None, None, "Synced run owner_id mismatch."
                if synced_run.device_id not in {"", device_id}:
                    return None, None, "Synced run device_id mismatch."
                if actual_job_type in {"verify_sandbox", "decision", "apply_patch"} and expected_run_id:
                    if synced_run.run_id != expected_run_id:
                        return None, None, f"Synced run_id mismatch (expected={expected_run_id}, got={synced_run.run_id})."
                if actual_job_type == "apply_patch" and ok:
                    target_f = next((f for f in synced_run.findings if f.id == expected_finding_id), None)
                    if target_f is None:
                        return None, None, "apply_patch result missing target finding."
                    if not (
                        target_f.human_decision == "applied"
                        and target_f.sandbox_mode == "docker"
                        and target_f.sandbox_ran is True
                        and target_f.sandbox_ok is True
                        and target_f.sandbox_status == "verified"
                    ):
                        return None, None, "apply_patch result failed server-side Docker-verified proof check."
                existing_run = conn.execute(
                    "SELECT owner_id, device_id FROM cp_synced_runs WHERE run_id = ?",
                    (synced_run.run_id,),
                ).fetchone()
                if existing_run is not None:
                    if str(existing_run["owner_id"]) != owner_id or str(existing_run["device_id"]) != device_id:
                        return None, None, "Synced run_id belongs to a different owner or device."
                synced_run.owner_id = owner_id
                synced_run.device_id = device_id
                conn.execute(
                    """
                    INSERT OR REPLACE INTO cp_synced_runs (run_id, owner_id, device_id, created_at, payload_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (synced_run.run_id, owner_id, device_id, synced_run.created_at, synced_run.model_dump_json()),
                )
                result_run_id = synced_run.run_id
                saved_run = synced_run

            status_val: JobStatus = "completed" if ok else "failed"
            events = json.loads(row["events_json"] or "[]")
            events.append(
                JobEvent(
                    seq=len(events) + 1,
                    kind=status_val,
                    message=(message or status_val)[:500],
                    created_at=now,
                ).model_dump()
            )
            events = events[-100:]
            cur = conn.execute(
                """
                UPDATE cp_jobs
                SET status = ?, error = ?, result_run_id = COALESCE(?, result_run_id),
                    dispatch_token = '', events_json = ?, updated_at = ?
                WHERE job_id = ? AND owner_id = ? AND target_device_id = ? AND status IN ('dispatched', 'running')
                """,
                (status_val, "" if ok else message, result_run_id, json.dumps(events), now, job_id, owner_id, device_id),
            )
            if cur.rowcount != 1:
                return None, None, "Duplicate or stale terminal job result rejected."
            upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(upd), saved_run, ""

    def validate_and_fail_device_job(
        self,
        job_id: str,
        owner_id: str,
        device_id: str,
        *,
        error: str,
        job_type: str | None = None,
        attempt: int | None = None,
        dispatch_token: str = "",
    ) -> tuple[JobRecord | None, str]:
        now = _utcnow_iso()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ?",
                (job_id, owner_id),
            ).fetchone()
            err = self._validate_device_job_row(
                row,
                owner_id=owner_id,
                device_id=device_id,
                job_type=job_type,
                attempt=attempt,
                dispatch_token=dispatch_token,
            )
            if err:
                return None, err
            events = json.loads(row["events_json"] or "[]")
            events.append(
                JobEvent(seq=len(events) + 1, kind="error", message=(error or "Execution error")[:500], created_at=now).model_dump()
            )
            events = events[-100:]
            cur = conn.execute(
                """
                UPDATE cp_jobs
                SET status = 'failed', error = ?, dispatch_token = '', events_json = ?, updated_at = ?
                WHERE job_id = ? AND owner_id = ? AND target_device_id = ? AND status IN ('dispatched', 'running')
                """,
                ((error or "Execution error")[:500], json.dumps(events), now, job_id, owner_id, device_id),
            )
            if cur.rowcount != 1:
                return None, "Duplicate or stale job error rejected."
            upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(upd), ""

    def save_synced_run(self, owner_id: str, device_id: str, payload: SyncedRunPayload) -> SyncedRunPayload:
        if payload.owner_id not in {"", "local", owner_id}:
            raise ValueError("Synced run owner_id does not match authenticated owner.")
        if payload.device_id not in {"", device_id}:
            raise ValueError("Synced run device_id does not match authenticated device.")
        payload.owner_id = owner_id
        payload.device_id = device_id
        with self._session() as conn:
            existing = conn.execute(
                "SELECT owner_id, device_id FROM cp_synced_runs WHERE run_id = ?",
                (payload.run_id,),
            ).fetchone()
            if existing is not None:
                if str(existing["owner_id"]) != owner_id or str(existing["device_id"]) != device_id:
                    raise ValueError("Refusing to overwrite synced run owned by another user or device.")
            conn.execute(
                """
                INSERT OR REPLACE INTO cp_synced_runs (run_id, owner_id, device_id, created_at, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (payload.run_id, owner_id, device_id, payload.created_at, payload.model_dump_json()),
            )
        return payload

    def list_synced_runs(self, owner_id: str, limit: int = 50) -> list[SyncedRunPayload]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM cp_synced_runs WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?",
                (owner_id, limit),
            ).fetchall()
        return [SyncedRunPayload.model_validate_json(r["payload_json"]) for r in rows]

    def get_synced_run(self, run_id: str, owner_id: str) -> SyncedRunPayload | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT payload_json FROM cp_synced_runs WHERE run_id = ? AND owner_id = ?",
                (run_id, owner_id),
            ).fetchone()
        if not row:
            return None
        return SyncedRunPayload.model_validate_json(row["payload_json"])

    def update_synced_finding_decision(
        self,
        run_id: str,
        finding_id: str,
        owner_id: str,
        decision: str,
    ) -> SyncedRunPayload | None:
        run = self.get_synced_run(run_id, owner_id)
        if run is None:
            return None
        found = False
        for f in run.findings:
            if f.id == finding_id:
                f.human_decision = decision  # type: ignore[assignment]
                found = True
                break
        if not found:
            return None
        return self.save_synced_run(owner_id, run.device_id, run)

    def register_push_token(
        self,
        *,
        owner_id: str,
        expo_push_token: str,
        platform: str,
        device_id: str | None = None,
    ) -> PushTokenRecord:
        now = _utcnow_iso()
        token_id = f"pt-{uuid.uuid4().hex[:12]}"
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO cp_push_tokens (token_id, owner_id, device_id, platform, expo_push_token, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_id, expo_push_token) DO UPDATE SET
                    device_id = excluded.device_id,
                    platform = excluded.platform
                """,
                (token_id, owner_id, device_id, platform, expo_push_token.strip(), now),
            )
            row = conn.execute(
                "SELECT * FROM cp_push_tokens WHERE owner_id = ? AND expo_push_token = ?",
                (owner_id, expo_push_token.strip()),
            ).fetchone()
        return PushTokenRecord(
            token_id=str(row["token_id"]),
            owner_id=str(row["owner_id"]),
            device_id=row["device_id"],
            platform=row["platform"],
            expo_push_token=str(row["expo_push_token"]),
            created_at=str(row["created_at"]),
        )

    def list_push_tokens(self, owner_id: str) -> list[PushTokenRecord]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM cp_push_tokens WHERE owner_id = ? ORDER BY created_at DESC",
                (owner_id,),
            ).fetchall()
        return [
            PushTokenRecord(
                token_id=str(r["token_id"]),
                owner_id=str(r["owner_id"]),
                device_id=r["device_id"],
                platform=r["platform"],
                expo_push_token=str(r["expo_push_token"]),
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    def create_notification(
        self,
        *,
        owner_id: str,
        kind: str,
        title: str,
        body: str,
        run_id: str | None = None,
        job_id: str | None = None,
        send_push: bool = True,
    ) -> NotificationRecord:
        notif_id = f"notif-{uuid.uuid4().hex[:12]}"
        now = _utcnow_iso()
        push_sent = False
        if send_push:
            tokens = [t.expo_push_token for t in self.list_push_tokens(owner_id)]
            if tokens:
                push_sent, _ = dispatch_expo_push_notifications(
                    tokens,
                    title,
                    body,
                    data={"run_id": run_id, "job_id": job_id, "kind": kind},
                )
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO cp_notifications
                    (notification_id, owner_id, kind, title, body, run_id, job_id, read, push_sent, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (notif_id, owner_id, kind, title[:200], body[:600], run_id, job_id, int(push_sent), now),
            )
        return NotificationRecord(
            notification_id=notif_id,
            owner_id=owner_id,
            kind=kind,
            title=title[:200],
            body=body[:600],
            run_id=run_id,
            job_id=job_id,
            read=False,
            push_sent=push_sent,
            created_at=now,
        )

    def list_notifications(self, owner_id: str, limit: int = 50) -> list[NotificationRecord]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM cp_notifications WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?",
                (owner_id, limit),
            ).fetchall()
        return [
            NotificationRecord(
                notification_id=str(r["notification_id"]),
                owner_id=str(r["owner_id"]),
                kind=str(r["kind"]),
                title=str(r["title"]),
                body=str(r["body"]),
                run_id=r["run_id"],
                job_id=r["job_id"],
                read=bool(r["read"]),
                push_sent=bool(r["push_sent"]),
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    def mark_notification_read(self, notification_id: str, owner_id: str) -> bool:
        with self._session() as conn:
            cur = conn.execute(
                "UPDATE cp_notifications SET read = 1 WHERE notification_id = ? AND owner_id = ?",
                (notification_id, owner_id),
            )
            return cur.rowcount > 0

    def register_approval_credential(
        self,
        *,
        credential_id: str,
        owner_id: str,
        kind: str,
        public_key_pem: str,
        algorithm: str = "",
        label: str = "",
        rp_id: str = "",
        sign_count: int = 0,
        device_id: str = "",
        require_biometric: bool = False,
        attestation_format: str = "none",
        hardware_attestation_verified: bool = False,
    ) -> dict[str, object]:
        if kind not in {"webauthn", "device_key"}:
            raise ValueError(f"Unsupported approval credential kind: {kind!r}")
        _, detected_alg = load_public_key_pem(public_key_pem)
        eff_alg = algorithm.strip() or detected_alg
        if eff_alg != detected_alg:
            raise ValueError(f"Algorithm {eff_alg!r} does not match public key ({detected_alg}).")
        cid = (credential_id or "").strip() or f"cpcred-{uuid.uuid4().hex[:12]}"
        now = _utcnow_iso()
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO cp_approval_credentials
                    (credential_id, owner_id, kind, label, public_key_pem, algorithm, rp_id, sign_count, device_id, require_biometric, attestation_format, hardware_attestation_verified, created_at, revoked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT(credential_id) DO UPDATE SET
                    public_key_pem = excluded.public_key_pem,
                    algorithm = excluded.algorithm,
                    label = excluded.label,
                    rp_id = excluded.rp_id,
                    sign_count = excluded.sign_count,
                    device_id = excluded.device_id,
                    require_biometric = excluded.require_biometric,
                    attestation_format = excluded.attestation_format,
                    hardware_attestation_verified = excluded.hardware_attestation_verified,
                    revoked_at = NULL
                WHERE cp_approval_credentials.owner_id = excluded.owner_id
                """,
                (
                    cid,
                    owner_id,
                    kind,
                    label[:120],
                    public_key_pem.strip(),
                    eff_alg,
                    rp_id.strip(),
                    int(sign_count),
                    device_id.strip(),
                    int(bool(require_biometric)),
                    (attestation_format or "none")[:40],
                    int(bool(hardware_attestation_verified)),
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM cp_approval_credentials WHERE credential_id = ? AND owner_id = ?",
                (cid, owner_id),
            ).fetchone()
            if row is None:
                raise ValueError("Credential ID is already registered to another user.")
        att_fmt = str(row["attestation_format"])
        hw_ok = bool(row["hardware_attestation_verified"])
        return {
            "credential_id": str(row["credential_id"]),
            "owner_id": str(row["owner_id"]),
            "kind": str(row["kind"]),
            "label": str(row["label"]),
            "algorithm": str(row["algorithm"]),
            "rp_id": str(row["rp_id"]),
            "sign_count": int(row["sign_count"]),
            "device_id": str(row["device_id"]),
            "require_biometric": bool(row["require_biometric"]),
            "attestation_format": att_fmt,
            "hardware_attestation_verified": hw_ok,
            **classify_attestation_assurance(att_fmt, hw_ok),
            "created_at": str(row["created_at"]),
            "revoked_at": row["revoked_at"],
        }

    def list_approval_credentials(
        self,
        owner_id: str,
        *,
        kind: str | None = None,
        device_id: str | None = None,
    ) -> list[dict[str, object]]:
        clauses = ["owner_id = ?", "revoked_at IS NULL"]
        params: list[object] = [owner_id]
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if device_id is not None:
            clauses.append("device_id = ?")
            params.append(device_id)
        with self._session() as conn:
            rows = conn.execute(
                f"SELECT * FROM cp_approval_credentials WHERE {' AND '.join(clauses)} ORDER BY created_at DESC",
                params,
            ).fetchall()
        return [
            {
                "credential_id": str(r["credential_id"]),
                "owner_id": str(r["owner_id"]),
                "kind": str(r["kind"]),
                "label": str(r["label"]),
                "algorithm": str(r["algorithm"]),
                "rp_id": str(r["rp_id"]),
                "sign_count": int(r["sign_count"]),
                "device_id": str(r["device_id"]),
                "require_biometric": bool(r["require_biometric"]),
                "attestation_format": str(r["attestation_format"]) if "attestation_format" in r.keys() else "none",
                "hardware_attestation_verified": bool(r["hardware_attestation_verified"]) if "hardware_attestation_verified" in r.keys() else False,
                **classify_attestation_assurance(
                    str(r["attestation_format"]) if "attestation_format" in r.keys() else "none",
                    bool(r["hardware_attestation_verified"]) if "hardware_attestation_verified" in r.keys() else False,
                ),
                "created_at": str(r["created_at"]),
                "revoked_at": r["revoked_at"],
            }
            for r in rows
        ]

    def issue_enrollment_token(
        self,
        owner_id: str,
        *,
        label: str = "",
        ttl_seconds: int = 180,
    ) -> dict[str, str]:
        owner = (owner_id or "").strip()
        if not owner:
            raise ValueError("owner_id is required to issue a cloud enrollment token.")
        now = _utcnow()
        expires = now + timedelta(seconds=max(30, min(300, int(ttl_seconds))))
        token_id = f"cpenr-{uuid.uuid4().hex[:12]}"
        secret = secrets.token_urlsafe(32)
        raw_token = f"vpenr_{token_id}.{secret}"
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE cp_approval_enrollment_tokens SET consumed_at = ? WHERE owner_id = ? AND consumed_at IS NULL",
                (now.isoformat(), owner),
            )
            conn.execute(
                """
                INSERT INTO cp_approval_enrollment_tokens
                    (token_id, token_hash, owner_id, label, expires_at, consumed_at, created_at)
                VALUES (?, ?, ?, ?, ?, NULL, ?)
                """,
                (token_id, _hash_token(raw_token), owner, label[:120], expires.isoformat(), now.isoformat()),
            )
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "token_id": token_id,
            "enrollment_token": raw_token,
            "owner_id": owner,
            "expires_at": expires.isoformat(),
        }

    def validate_enrollment_token(self, raw_token: str, owner_id: str) -> tuple[str | None, str]:
        cand = (raw_token or "").strip()
        if not cand.startswith("vpenr_") or "." not in cand:
            return None, "Missing or malformed one-time enrollment_token (expected vpenr_...)."
        cand_hash = _hash_token(cand)
        now = _utcnow()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_approval_enrollment_tokens WHERE token_hash = ?",
                (cand_hash,),
            ).fetchone()
        if row is None:
            return None, "Invalid cloud WebAuthn enrollment token."
        if row["consumed_at"]:
            return None, "Cloud WebAuthn enrollment token has already been used."
        if str(row["owner_id"]) != owner_id:
            return None, "Cloud WebAuthn enrollment token owner mismatch."
        if datetime.fromisoformat(str(row["expires_at"])) < now:
            return None, "Cloud WebAuthn enrollment token has expired."
        return str(row["token_id"]), ""

    def revoke_approval_credential(self, credential_id: str, owner_id: str) -> bool:
        with self._session() as conn:
            cur = conn.execute(
                "UPDATE cp_approval_credentials SET revoked_at = ? WHERE credential_id = ? AND owner_id = ? AND revoked_at IS NULL",
                (_utcnow_iso(), credential_id, owner_id),
            )
            return cur.rowcount > 0

    def create_webauthn_registration_challenge(
        self,
        *,
        owner_id: str,
        rp_id: str,
        enrollment_token_id: str,
        label: str = "",
        ttl_seconds: int = 180,
    ) -> dict[str, object]:
        if not (enrollment_token_id or "").strip():
            raise ValueError("enrollment_token_id is required for cloud WebAuthn registration challenge.")
        now = _utcnow()
        expires = now + timedelta(seconds=max(60, min(600, int(ttl_seconds))))
        cid = f"cpwreg-{uuid.uuid4().hex[:12]}"
        challenge = b64url_encode(secrets.token_bytes(32))
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO cp_approval_registration_challenges
                    (challenge_id, owner_id, rp_id, challenge_b64url, label, enrollment_token_id, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, owner_id, rp_id, challenge, label[:120], enrollment_token_id.strip(), expires.isoformat(), now.isoformat()),
            )
        return {
            "challenge_id": cid,
            "challenge": challenge,
            "rp": {"id": rp_id, "name": "VeriPR Cloud"},
            "user": {
                "id": b64url_encode(owner_id.encode("utf-8")),
                "name": owner_id,
                "displayName": owner_id,
            },
            "pubKeyCredParams": [
                {"type": "public-key", "alg": -7},
                {"type": "public-key", "alg": -8},
                {"type": "public-key", "alg": -257},
            ],
            "authenticatorSelection": {"userVerification": "required"},
            "attestation": "direct" if (os.getenv("VERIPR_WEBAUTHN_ATTESTATION_ROOTS_PEM") or "").strip() else "none",
            "timeout": int(ttl_seconds * 1000),
            "expires_at": expires.isoformat(),
        }

    def consume_webauthn_registration_challenge(
        self,
        challenge_id: str,
        owner_id: str,
        raw_enrollment_token: str,
    ) -> tuple[dict[str, str] | None, str]:
        cand = (raw_enrollment_token or "").strip()
        if not cand.startswith("vpenr_") or "." not in cand:
            return None, "Missing or malformed one-time enrollment_token (expected vpenr_...)."
        cand_hash = _hash_token(cand)
        now = _utcnow()
        now_iso = now.isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM cp_approval_registration_challenges WHERE challenge_id = ?",
                (challenge_id.strip(),),
            ).fetchone()
            if row is None:
                conn.rollback()
                return None, "Invalid WebAuthn registration challenge."
            if row["consumed_at"]:
                conn.rollback()
                return None, "WebAuthn registration challenge already used."
            if str(row["owner_id"]) != owner_id:
                conn.rollback()
                return None, "WebAuthn registration challenge owner mismatch."
            if datetime.fromisoformat(str(row["expires_at"])) < now:
                conn.rollback()
                return None, "WebAuthn registration challenge expired."
            bound_tok_id = str(row["enrollment_token_id"] or "")
            tok_row = conn.execute(
                "SELECT * FROM cp_approval_enrollment_tokens WHERE token_hash = ?",
                (cand_hash,),
            ).fetchone()
            if tok_row is None:
                conn.rollback()
                return None, "Invalid cloud WebAuthn enrollment token."
            if tok_row["consumed_at"]:
                conn.rollback()
                return None, "Cloud WebAuthn enrollment token has already been used."
            if str(tok_row["owner_id"]) != owner_id:
                conn.rollback()
                return None, "Cloud WebAuthn enrollment token owner mismatch."
            if datetime.fromisoformat(str(tok_row["expires_at"])) < now:
                conn.rollback()
                return None, "Cloud WebAuthn enrollment token has expired."
            if not bound_tok_id or str(tok_row["token_id"]) != bound_tok_id:
                conn.rollback()
                return None, "Cloud WebAuthn enrollment token does not match the registration challenge."
            c_upd = conn.execute(
                "UPDATE cp_approval_registration_challenges SET consumed_at = ? WHERE challenge_id = ? AND consumed_at IS NULL",
                (now_iso, challenge_id.strip()),
            )
            t_upd = conn.execute(
                "UPDATE cp_approval_enrollment_tokens SET consumed_at = ? WHERE token_id = ? AND consumed_at IS NULL",
                (now_iso, bound_tok_id),
            )
            if c_upd.rowcount != 1 or t_upd.rowcount != 1:
                conn.rollback()
                return None, "WebAuthn registration challenge or enrollment token already used."
            conn.commit()
            return {
                "challenge": str(row["challenge_b64url"]),
                "rp_id": str(row["rp_id"]),
                "label": str(row["label"]),
            }, ""
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def create_approval_challenge(
        self,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        channel_id: str,
        allowed_credentials: list[dict[str, object]],
        rp_id: str = "127.0.0.1",
        ttl_seconds: int = 120,
    ) -> dict[str, object]:
        if not channel_id:
            raise ValueError("Cloud approval challenge requires a non-empty channel_id.")
        if not allowed_credentials:
            raise ValueError("Cloud approval challenge requires at least one enrolled step-up credential.")
        now = _utcnow()
        expires = now + timedelta(seconds=max(30, min(300, int(ttl_seconds))))
        expires_iso = expires.isoformat()
        challenge_id = f"cpach-{uuid.uuid4().hex[:12]}"
        nonce = b64url_encode(secrets.token_bytes(32))
        canon_msg = canonical_approval_message(
            challenge_id=challenge_id,
            nonce=nonce,
            owner_id=owner_id,
            run_id=run_id,
            finding_id=finding_id,
            patch_hash=patch_hash,
            channel_id=channel_id,
            expires_at=expires_iso,
        )
        challenge_digest = approval_challenge_digest_b64url(canon_msg)
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO cp_approval_challenges
                    (challenge_id, owner_id, run_id, finding_id, patch_hash, code_hash, nonce, channel_id, failed_attempts, max_attempts, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, '', ?, ?, 0, 3, ?, ?)
                """,
                (challenge_id, owner_id, run_id, finding_id, patch_hash, nonce, channel_id, expires_iso, now.isoformat()),
            )
        return {
            "challenge_id": challenge_id,
            "nonce": nonce,
            "challenge_digest": challenge_digest,
            "canonical_message": canon_msg.decode("utf-8"),
            "patch_hash": patch_hash,
            "channel_id": channel_id,
            "rp_id": rp_id,
            "expires_at": expires_iso,
            "allowed_credentials": [
                {
                    "credential_id": c["credential_id"],
                    "kind": c["kind"],
                    "algorithm": c["algorithm"],
                    "label": c.get("label", ""),
                    "require_biometric": bool(c.get("require_biometric", False)),
                }
                for c in allowed_credentials
            ],
        }

    def confirm_approval_challenge(
        self,
        challenge_id: str,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        channel_id: str,
        actor: str,
        proof: dict[str, object],
        allowed_origins: set[str] | None = None,
        require_webauthn_only: bool = False,
        device_id: str = "",
        auth_ttl_seconds: int = 300,
    ) -> tuple[dict[str, str] | None, str]:
        cid = (challenge_id or "").strip()
        if not cid:
            return None, "Approval challenge_id is required."
        if not channel_id:
            return None, "Cloud approval confirmation requires a bound channel_id."
        proof_type = str(proof.get("proof_type") or "").strip()
        cred_id = str(proof.get("credential_id") or "").strip()
        sig_b64 = str(proof.get("signature_b64") or "").strip()
        if proof_type not in {"webauthn", "device_key"} or not cred_id or not sig_b64:
            return None, "Cryptographic approval_proof (proof_type, credential_id, signature_b64) is required."
        if require_webauthn_only and proof_type != "webauthn":
            return None, "API-key-derived sessions require a WebAuthn passkey assertion with user verification (UV=1)."
        now = _utcnow()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM cp_approval_challenges WHERE challenge_id = ?", (cid,)).fetchone()
            if row is None:
                conn.rollback()
                return None, "Invalid approval challenge."
            if row["consumed_at"]:
                conn.rollback()
                return None, "Approval challenge has already been consumed or locked out."
            if datetime.fromisoformat(str(row["expires_at"])) < now:
                conn.rollback()
                return None, "Approval challenge has expired."
            if str(row["owner_id"]) != owner_id:
                conn.rollback()
                return None, "Approval challenge owner mismatch."
            if str(row["run_id"]) != run_id or str(row["finding_id"]) != finding_id:
                conn.rollback()
                return None, "Approval challenge does not match target run or finding."
            if str(row["channel_id"]) != channel_id:
                conn.rollback()
                return None, "Approval challenge channel mismatch (must confirm on the same session/device)."
            if not hmac.compare_digest(str(row["patch_hash"]), patch_hash):
                conn.rollback()
                return None, "Approval challenge patch hash mismatch."

            def _record_failure(reason: str) -> tuple[dict[str, str] | None, str]:
                fails = int(row["failed_attempts"] or 0) + 1
                max_f = max(1, int(row["max_attempts"] or 3))
                if fails >= max_f:
                    conn.execute(
                        "UPDATE cp_approval_challenges SET failed_attempts = ?, consumed_at = ? WHERE challenge_id = ?",
                        (fails, now.isoformat(), cid),
                    )
                    conn.commit()
                    return None, f"{reason} Challenge locked out after {fails} failed attempts."
                conn.execute(
                    "UPDATE cp_approval_challenges SET failed_attempts = ? WHERE challenge_id = ?",
                    (fails, cid),
                )
                conn.commit()
                return None, reason

            cred_row = conn.execute(
                "SELECT * FROM cp_approval_credentials WHERE credential_id = ? AND owner_id = ? AND revoked_at IS NULL",
                (cred_id, owner_id),
            ).fetchone()
            if cred_row is None:
                return _record_failure("Unknown or revoked approval credential.")
            if str(cred_row["kind"]) != proof_type:
                return _record_failure("Approval credential kind mismatch.")
            if device_id and str(cred_row["device_id"] or "") != device_id:
                return _record_failure("Approval credential is not bound to this device.")

            canon_msg = canonical_approval_message(
                challenge_id=cid,
                nonce=str(row["nonce"]),
                owner_id=owner_id,
                run_id=run_id,
                finding_id=finding_id,
                patch_hash=patch_hash,
                channel_id=channel_id,
                expires_at=str(row["expires_at"]),
            )
            new_sign_count: int | None = None
            try:
                if proof_type == "webauthn":
                    new_sign_count = verify_webauthn_assertion(
                        canonical_msg=canon_msg,
                        expected_rp_id=str(cred_row["rp_id"] or "127.0.0.1"),
                        allowed_origins=allowed_origins,
                        public_key_pem=str(cred_row["public_key_pem"]),
                        algorithm=str(cred_row["algorithm"]),
                        stored_sign_count=int(cred_row["sign_count"] or 0),
                        authenticator_data_b64=str(proof.get("authenticator_data_b64") or ""),
                        client_data_json_b64=str(proof.get("client_data_json_b64") or ""),
                        signature_b64=sig_b64,
                    )
                else:
                    verify_device_key_proof(
                        canonical_msg=canon_msg,
                        public_key_pem=str(cred_row["public_key_pem"]),
                        algorithm=str(cred_row["algorithm"]),
                        signature_b64=sig_b64,
                        user_presence_confirmed=bool(proof.get("user_presence_confirmed")),
                        confirmation_method=str(proof.get("confirmation_method") or ""),
                        require_biometric=bool(cred_row["require_biometric"]),
                    )
            except Exception as exc:
                return _record_failure(f"Step-up verification failed: {exc}")

            cur = conn.execute(
                "UPDATE cp_approval_challenges SET consumed_at = ? WHERE challenge_id = ? AND consumed_at IS NULL",
                (now.isoformat(), cid),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return None, "Approval challenge has already been consumed."
            if new_sign_count is not None:
                conn.execute(
                    "UPDATE cp_approval_credentials SET sign_count = ? WHERE credential_id = ?",
                    (new_sign_count, cred_id),
                )
            auth_id = f"cpauth-{uuid.uuid4().hex[:12]}"
            secret = secrets.token_urlsafe(32)
            raw_token = f"vpra_{auth_id}.{secret}"
            expires = now + timedelta(seconds=max(30, min(900, int(auth_ttl_seconds))))
            conn.execute(
                """
                INSERT INTO cp_patch_authorizations
                    (auth_id, token_hash, owner_id, run_id, finding_id, patch_hash, actor, channel_id, credential_id, proof_type, state, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'available', ?, ?)
                """,
                (auth_id, _hash_token(raw_token), owner_id, run_id, finding_id, patch_hash, actor, channel_id, cred_id, proof_type, expires.isoformat(), now.isoformat()),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "auth_id": auth_id,
            "approval_token": raw_token,
            "patch_hash": patch_hash,
            "channel_id": channel_id,
            "credential_id": cred_id,
            "proof_type": proof_type,
            "expires_at": expires.isoformat(),
        }, ""

    def _validate_cp_auth_row(
        self,
        row: sqlite3.Row | None,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        channel_id: str = "",
        require_available: bool = True,
    ) -> str:
        if row is None:
            return "Invalid cloud patch approval_token."
        if row["consumed_at"] or str(row["state"]) == "consumed":
            return "Cloud patch approval_token has already been used (replay rejected)."
        if require_available and str(row["state"]) == "reserved":
            return "Cloud patch approval_token is currently reserved by an in-flight apply job."
        if datetime.fromisoformat(str(row["expires_at"])) < _utcnow():
            return "Cloud patch approval_token has expired; approve again in the UI."
        if str(row["owner_id"]) != owner_id:
            return "Cloud patch approval_token owner mismatch."
        if str(row["run_id"]) != run_id or str(row["finding_id"]) != finding_id:
            return "Cloud patch approval_token does not match target run or finding."
        if not hmac.compare_digest(str(row["patch_hash"]), patch_hash):
            return "Synced patch changed after approval (patch hash mismatch)."
        stored_chan = str(row["channel_id"] or "")
        if stored_chan and channel_id and stored_chan != channel_id:
            return "Cloud patch approval_token is bound to a different session or device."
        if stored_chan and not channel_id:
            return "Cloud patch approval_token requires the same authenticated approval channel."
        return ""

    def find_idempotent_job(
        self,
        owner_id: str,
        idempotency_key: str,
        request_fingerprint: str,
    ) -> tuple[JobRecord | None, str]:
        key = (idempotency_key or "").strip()
        if not key:
            return None, ""
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE owner_id = ? AND idempotency_key = ?",
                (owner_id, key),
            ).fetchone()
        if row is None:
            return None, ""
        existing_fp = str(row["request_fingerprint"] or "")
        if existing_fp and request_fingerprint and existing_fp != request_fingerprint:
            return None, "Idempotency-Key was already used with a different job request payload."
        return self._row_to_job(row), ""

    def has_active_or_completed_apply_job(self, owner_id: str, run_id: str, finding_id: str) -> JobRecord | None:
        with self._session() as conn:
            row = conn.execute(
                """
                SELECT * FROM cp_jobs
                WHERE owner_id = ? AND job_type = 'apply_patch'
                  AND apply_run_id = ? AND apply_finding_id = ?
                  AND status IN ('queued', 'dispatched', 'running', 'completed')
                LIMIT 1
                """,
                (owner_id, run_id, finding_id),
            ).fetchone()
        return self._row_to_job(row) if row else None

    def reserve_patch_authorization(
        self,
        raw_token: str,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        channel_id: str,
        job_id: str,
        lease_seconds: int = 30,
    ) -> tuple[dict[str, str] | None, str]:
        cand = (raw_token or "").strip()
        if not cand.startswith("vpra_") or "." not in cand:
            return None, "Missing or malformed approval_token; confirm approval via step-up auth first."
        cand_hash = _hash_token(cand)
        now = _utcnow()
        res_exp = (now + timedelta(seconds=max(5, int(lease_seconds)))).isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM cp_patch_authorizations WHERE token_hash = ?", (cand_hash,)).fetchone()
            err = self._validate_cp_auth_row(
                row,
                owner_id=owner_id,
                run_id=run_id,
                finding_id=finding_id,
                patch_hash=patch_hash,
                channel_id=channel_id,
                require_available=True,
            )
            if err:
                conn.rollback()
                return None, err
            assert row is not None
            cur = conn.execute(
                """
                UPDATE cp_patch_authorizations
                SET state = 'reserved', reserved_by_job_id = ?, reserved_at = ?, reservation_expires_at = ?
                WHERE auth_id = ? AND state = 'available' AND consumed_at IS NULL
                """,
                (job_id, now.isoformat(), res_exp, str(row["auth_id"])),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return None, "Cloud patch approval_token is already reserved or consumed."
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "auth_id": str(row["auth_id"]),
            "patch_hash": str(row["patch_hash"]),
            "actor": str(row["actor"]),
            "expires_at": str(row["expires_at"]),
            "credential_id": str(row["credential_id"] or ""),
            "proof_type": str(row["proof_type"] or ""),
        }, ""

    def release_patch_authorization(self, auth_id: str, job_id: str) -> bool:
        with self._session() as conn:
            cur = conn.execute(
                """
                UPDATE cp_patch_authorizations
                SET state = 'available', reserved_by_job_id = '', reserved_at = NULL, reservation_expires_at = NULL
                WHERE auth_id = ? AND state = 'reserved' AND reserved_by_job_id = ? AND consumed_at IS NULL
                """,
                (auth_id, job_id),
            )
            return cur.rowcount == 1

    def commit_patch_authorization(self, auth_id: str, job_id: str) -> bool:
        now_iso = _utcnow_iso()
        with self._session() as conn:
            cur = conn.execute(
                """
                UPDATE cp_patch_authorizations
                SET state = 'consumed', consumed_at = ?, reservation_expires_at = NULL
                WHERE auth_id = ? AND state = 'reserved' AND reserved_by_job_id = ? AND consumed_at IS NULL
                """,
                (now_iso, auth_id, job_id),
            )
            return cur.rowcount == 1

    def create_job_with_reservation(
        self,
        *,
        job_id: str,
        owner_id: str,
        job_type: JobType,
        execution_target: ExecutionTarget,
        target_device_id: str | None,
        payload: dict[str, Any],
        idempotency_key: str = "",
        request_fingerprint: str = "",
        apply_run_id: str = "",
        apply_finding_id: str = "",
        approval_auth_id: str = "",
    ) -> tuple[JobRecord | None, str]:
        """Durably insert a job inside BEGIN IMMEDIATE, enforcing idempotency & unique active apply."""
        now = _utcnow_iso()
        events = [JobEvent(seq=1, kind="queued", message=f"Queued {job_type} ({execution_target}).", created_at=now).model_dump()]
        idem = (idempotency_key or "").strip()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if idem:
                existing = conn.execute(
                    "SELECT * FROM cp_jobs WHERE owner_id = ? AND idempotency_key = ?",
                    (owner_id, idem),
                ).fetchone()
                if existing is not None:
                    fp = str(existing["request_fingerprint"] or "")
                    if fp and request_fingerprint and fp != request_fingerprint:
                        conn.rollback()
                        return None, "Idempotency-Key was already used with a different job request payload."
                    if approval_auth_id:
                        conn.execute(
                            """
                            UPDATE cp_patch_authorizations
                            SET state = 'available', reserved_by_job_id = '', reserved_at = NULL, reservation_expires_at = NULL
                            WHERE auth_id = ? AND state = 'reserved' AND reserved_by_job_id = ? AND consumed_at IS NULL
                            """,
                            (approval_auth_id, job_id),
                        )
                    conn.commit()
                    return self._row_to_job(existing), ""
            conn.execute(
                """
                INSERT INTO cp_jobs
                    (job_id, owner_id, job_type, execution_target, target_device_id, status, max_attempts, payload_json, events_json,
                     idempotency_key, request_fingerprint, apply_run_id, apply_finding_id, approval_auth_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    owner_id,
                    job_type,
                    execution_target,
                    target_device_id,
                    1 if job_type == "apply_patch" else 3,
                    json.dumps(payload),
                    json.dumps(events),
                    idem,
                    request_fingerprint,
                    apply_run_id,
                    apply_finding_id,
                    approval_auth_id,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
            conn.commit()
            return self._row_to_job(row), ""
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            if approval_auth_id:
                self.release_patch_authorization(approval_auth_id, job_id)
            msg = str(exc)
            if "idx_cp_jobs_unique_apply" in msg or "apply_run_id" in msg:
                return None, "An apply_patch job for this run/finding is already active or completed."
            return None, f"Duplicate or conflicting job request: {msg}"
        except Exception:
            conn.rollback()
            if approval_auth_id:
                self.release_patch_authorization(approval_auth_id, job_id)
            raise
        finally:
            conn.close()

    def abort_undispatched_job_and_release(
        self,
        job_id: str,
        owner_id: str,
        approval_auth_id: str,
        reason: str,
    ) -> JobRecord | None:
        now = _utcnow_iso()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ?",
                (job_id, owner_id),
            ).fetchone()
            if row is not None:
                events = json.loads(row["events_json"] or "[]")
                events.append(JobEvent(seq=len(events) + 1, kind="failed", message=reason[:500], created_at=now).model_dump())
                events = events[-100:]
                conn.execute(
                    """
                    UPDATE cp_jobs
                    SET status = 'failed', dispatch_token = '', error = ?, events_json = ?, updated_at = ?
                    WHERE job_id = ? AND owner_id = ?
                    """,
                    (reason[:500], json.dumps(events), now, job_id, owner_id),
                )
            if approval_auth_id:
                conn.execute(
                    """
                    UPDATE cp_patch_authorizations
                    SET state = 'available', reserved_by_job_id = '', reserved_at = NULL, reservation_expires_at = NULL
                    WHERE auth_id = ? AND state = 'reserved' AND reserved_by_job_id = ? AND consumed_at IS NULL
                    """,
                    (approval_auth_id, job_id),
                )
            upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(upd) if upd else None

    def recover_interrupted_approval_reservations(self, *, now: datetime | None = None) -> dict[str, int]:
        """Reconcile reserved patch authorizations after server crash/restart."""
        eff_now = now or _utcnow()
        now_iso = eff_now.isoformat()
        committed = 0
        released = 0
        cancelled_jobs = 0
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM cp_patch_authorizations WHERE state = 'reserved' AND consumed_at IS NULL"
            ).fetchall()
            for auth in rows:
                aid = str(auth["auth_id"])
                jid = str(auth["reserved_by_job_id"] or "")
                job = conn.execute("SELECT status, events_json FROM cp_jobs WHERE job_id = ?", (jid,)).fetchone() if jid else None
                job_status = str(job["status"]) if job is not None else ""
                if job_status in {"dispatched", "running", "completed"}:
                    conn.execute(
                        "UPDATE cp_patch_authorizations SET state = 'consumed', consumed_at = ?, reservation_expires_at = NULL WHERE auth_id = ?",
                        (now_iso, aid),
                    )
                    committed += 1
                    continue
                exp_raw = auth["reservation_expires_at"]
                expired = True
                if exp_raw:
                    try:
                        expired = datetime.fromisoformat(str(exp_raw)) <= eff_now
                    except ValueError:
                        expired = True
                if job is None or job_status in {"failed", "cancelled"} or expired:
                    conn.execute(
                        """
                        UPDATE cp_patch_authorizations
                        SET state = 'available', reserved_by_job_id = '', reserved_at = NULL, reservation_expires_at = NULL
                        WHERE auth_id = ?
                        """,
                        (aid,),
                    )
                    released += 1
                    if job is not None and job_status == "queued":
                        events = json.loads(job["events_json"] or "[]")
                        events.append(
                            JobEvent(
                                seq=len(events) + 1,
                                kind="failed",
                                message="Server restarted before job dispatch completed; approval reservation released.",
                                created_at=now_iso,
                            ).model_dump()
                        )
                        conn.execute(
                            "UPDATE cp_jobs SET status = 'failed', error = ?, events_json = ?, updated_at = ? WHERE job_id = ? AND status = 'queued'",
                            ("Interrupted before dispatch; approval released for retry.", json.dumps(events[-100:]), now_iso, jid),
                        )
                        cancelled_jobs += 1
        return {"committed": committed, "released": released, "cancelled_jobs": cancelled_jobs}

    def consume_patch_authorization(
        self,
        raw_token: str,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        channel_id: str = "",
    ) -> tuple[dict[str, str] | None, str]:
        cand = (raw_token or "").strip()
        if not cand.startswith("vpra_") or "." not in cand:
            return None, "Missing or malformed approval_token; confirm approval in the Cloud/Mobile UI first."
        cand_hash = _hash_token(cand)
        now = _utcnow()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_patch_authorizations WHERE token_hash = ?",
                (cand_hash,),
            ).fetchone()
            err = self._validate_cp_auth_row(
                row,
                owner_id=owner_id,
                run_id=run_id,
                finding_id=finding_id,
                patch_hash=patch_hash,
                channel_id=channel_id,
                require_available=True,
            )
            if err:
                return None, err
            assert row is not None
            cur = conn.execute(
                """
                UPDATE cp_patch_authorizations
                SET consumed_at = ?, state = 'consumed'
                WHERE auth_id = ? AND consumed_at IS NULL AND state = 'available' AND owner_id = ? AND run_id = ? AND finding_id = ? AND patch_hash = ?
                """,
                (now.isoformat(), str(row["auth_id"]), owner_id, run_id, finding_id, patch_hash),
            )
            if cur.rowcount != 1:
                return None, "Cloud patch approval_token has already been used (replay rejected)."
        return {
            "auth_id": str(row["auth_id"]),
            "patch_hash": str(row["patch_hash"]),
            "actor": str(row["actor"]),
            "expires_at": str(row["expires_at"]),
        }, ""


_EVENT_REQUIRED_SCOPE: dict[str, str] = {
    "job_update": "jobs:read",
    "run_update": "runs:read",
    "notification": "notifications:read",
    "device_update": "devices:read",
}


class _ClientSubscriber:
    __slots__ = ("ws", "device_id", "auth_method", "scopes")

    def __init__(self, ws: WebSocket, *, device_id: str | None, auth_method: str, scopes: frozenset[str]) -> None:
        self.ws = ws
        self.device_id = device_id
        self.auth_method = auth_method
        self.scopes = scopes


class DeviceConnectionHub:
    """In-memory asyncio WebSocket registry with scope-enforced broadcasts for devices and clients."""

    def __init__(self) -> None:
        self._devices: dict[tuple[str, str], WebSocket] = {}
        self._clients: dict[str, list[_ClientSubscriber]] = {}
        self._lock = asyncio.Lock()

    async def register_device(self, owner_id: str, device_id: str, ws: WebSocket) -> None:
        async with self._lock:
            self._devices[(owner_id, device_id)] = ws

    async def unregister_device(self, owner_id: str, device_id: str, ws: WebSocket | None = None) -> None:
        async with self._lock:
            existing = self._devices.get((owner_id, device_id))
            if existing is not None and (ws is None or existing is ws):
                self._devices.pop((owner_id, device_id), None)

    def online_device_ids(self, owner_id: str) -> set[str]:
        return {did for (oid, did) in self._devices.keys() if oid == owner_id}

    def is_device_online(self, owner_id: str, device_id: str) -> bool:
        return (owner_id, device_id) in self._devices

    async def disconnect_device(self, owner_id: str, device_id: str) -> None:
        to_close: list[WebSocket] = []
        async with self._lock:
            worker_ws = self._devices.pop((owner_id, device_id), None)
            if worker_ws is not None:
                to_close.append(worker_ws)
            group = self._clients.get(owner_id)
            if group is not None:
                keep: list[_ClientSubscriber] = []
                for sub in group:
                    if sub.device_id == device_id:
                        to_close.append(sub.ws)
                    else:
                        keep.append(sub)
                if keep:
                    self._clients[owner_id] = keep
                else:
                    self._clients.pop(owner_id, None)
        for ws in to_close:
            try:
                await ws.close(code=4001, reason="Device revoked")
            except Exception:
                pass

    async def dispatch_frame(self, owner_id: str, device_id: str, frame: dict[str, Any]) -> bool:
        ws = self._devices.get((owner_id, device_id))
        if ws is None:
            return False
        try:
            await ws.send_json(frame)
            return True
        except Exception:
            await self.unregister_device(owner_id, device_id, ws)
            return False

    async def register_client(
        self,
        owner_id: str,
        ws: WebSocket,
        *,
        device_id: str | None = None,
        auth_method: str = "bearer",
        scopes: list[str] | tuple[str, ...] | frozenset[str] = (),
    ) -> None:
        async with self._lock:
            self._clients.setdefault(owner_id, []).append(
                _ClientSubscriber(ws, device_id=device_id, auth_method=auth_method, scopes=frozenset(scopes))
            )

    async def unregister_client(self, owner_id: str, ws: WebSocket) -> None:
        async with self._lock:
            group = self._clients.get(owner_id)
            if group is not None:
                keep = [sub for sub in group if sub.ws is not ws]
                if keep:
                    self._clients[owner_id] = keep
                else:
                    self._clients.pop(owner_id, None)

    async def broadcast_to_owner(
        self,
        owner_id: str,
        event: dict[str, Any],
        *,
        required_scope: str | None = None,
    ) -> None:
        needed = required_scope or _EVENT_REQUIRED_SCOPE.get(str(event.get("type") or ""))
        async with self._lock:
            targets = list(self._clients.get(owner_id, []))
        stale: list[WebSocket] = []
        for sub in targets:
            if sub.auth_method == "device":
                if not needed or needed not in sub.scopes:
                    continue
            try:
                await sub.ws.send_json(event)
            except Exception:
                stale.append(sub.ws)
        for ws in stale:
            await self.unregister_client(owner_id, ws)
