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
                CREATE TABLE IF NOT EXISTS cp_approval_challenges (
                    challenge_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    finding_id TEXT NOT NULL,
                    patch_hash TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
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
            ):
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE cp_jobs ADD COLUMN {col_name} {col_def}")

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
        capabilities: DeviceCapabilities,
        allowed_repos: list[str],
        cloud_url: str = "",
    ) -> PairingCompleteResponse:
        norm_code = (pairing_code or "").strip().upper()
        now = _utcnow()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_pairing_sessions WHERE pairing_code = ?",
                (norm_code,),
            ).fetchone()
            if not row:
                raise ValueError("Invalid pairing code.")
            if row["consumed_at"]:
                raise ValueError("Pairing code has already been used.")
            expires = datetime.fromisoformat(str(row["expires_at"]))
            if expires < now:
                raise ValueError("Pairing code has expired.")

            device_id = f"dev-{uuid.uuid4().hex[:12]}"
            secret = secrets.token_urlsafe(32)
            raw_token = f"vprd_{device_id}.{secret}"
            token_hash = _hash_token(raw_token)
            scopes = json.loads(row["requested_scopes_json"])
            owner_id = str(row["owner_id"])

            cur = conn.execute(
                "UPDATE cp_pairing_sessions SET consumed_at = ? WHERE pairing_id = ? AND consumed_at IS NULL",
                (now.isoformat(), str(row["pairing_id"])),
            )
            if cur.rowcount != 1:
                raise ValueError("Pairing code has already been used.")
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
                    str(row["platform"]),
                    token_hash,
                    json.dumps(scopes),
                    capabilities.model_dump_json(),
                    json.dumps(allowed_repos),
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
            dev_row = conn.execute("SELECT * FROM cp_devices WHERE device_id = ?", (device_id,)).fetchone()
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
            return cur.rowcount > 0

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
        return self.append_job_event(
            job_id,
            owner_id,
            kind="cancelled",
            message="Cancellation requested by user.",
            new_status="cancelled",
        )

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
                events = json.loads(row["events_json"] or "[]")
                if attempts < max_att:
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
                    err_val = f"{reason} Exceeded max attempts ({attempts}/{max_att})."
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
        with self._session() as conn:
            cur = conn.execute(
                """
                UPDATE cp_jobs
                SET lease_expires_at = ?, updated_at = ?
                WHERE job_id = ? AND execution_target = 'remote_worker'
                  AND status = 'running' AND worker_id = ? AND lease_token = ?
                """,
                (lease_exp, now.isoformat(), job_id, worker_id, lease_token),
            )
            return cur.rowcount == 1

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
        now_iso = _utcnow_iso()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ? AND execution_target = 'remote_worker'",
                (job_id, owner_id),
            ).fetchone()
            if row is None:
                return None, False
            if str(row["status"]) == "completed" and str(row["result_run_id"] or "") == synced.run_id:
                return self._row_to_job(row), False
            if str(row["status"]) != "running":
                return None, False
            if str(row["worker_id"] or "") != worker_id or not lease_token or not hmac.compare_digest(str(row["lease_token"] or ""), lease_token):
                return None, False
            existing_run = conn.execute(
                "SELECT owner_id, device_id FROM cp_synced_runs WHERE run_id = ?",
                (synced.run_id,),
            ).fetchone()
            if existing_run is not None and (str(existing_run["owner_id"]) != owner_id or str(existing_run["device_id"]) != "remote-worker"):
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
                return None, False
            upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
            job = self._row_to_job(upd)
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
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_jobs WHERE job_id = ? AND owner_id = ? AND execution_target = 'remote_worker'",
                (job_id, owner_id),
            ).fetchone()
            if row is None or str(row["status"]) != "running":
                return None
            if str(row["worker_id"] or "") != worker_id or not lease_token or not hmac.compare_digest(str(row["lease_token"] or ""), lease_token):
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
                return None
            upd = conn.execute("SELECT * FROM cp_jobs WHERE job_id = ?", (job_id,)).fetchone()
            job = self._row_to_job(upd)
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

    def create_approval_challenge(
        self,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        ttl_seconds: int = 120,
    ) -> dict[str, str]:
        now = _utcnow()
        expires = now + timedelta(seconds=max(30, min(600, int(ttl_seconds))))
        challenge_id = f"cpach-{uuid.uuid4().hex[:12]}"
        confirm_code = _generate_pairing_code(6)
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO cp_approval_challenges
                    (challenge_id, owner_id, run_id, finding_id, patch_hash, code_hash, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    challenge_id,
                    owner_id,
                    run_id,
                    finding_id,
                    patch_hash,
                    _hash_token(confirm_code),
                    expires.isoformat(),
                    now.isoformat(),
                ),
            )
        return {
            "challenge_id": challenge_id,
            "confirm_code": confirm_code,
            "patch_hash": patch_hash,
            "expires_at": expires.isoformat(),
        }

    def confirm_approval_challenge(
        self,
        challenge_id: str,
        confirm_code: str,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        actor: str,
        auth_ttl_seconds: int = 300,
    ) -> tuple[dict[str, str] | None, str]:
        cid = (challenge_id or "").strip()
        code = (confirm_code or "").strip().upper()
        if not cid or not code:
            return None, "Approval challenge_id and confirm_code are required."
        now = _utcnow()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM cp_approval_challenges WHERE challenge_id = ?",
                (cid,),
            ).fetchone()
            if row is None:
                return None, "Invalid approval challenge."
            if row["consumed_at"]:
                return None, "Approval challenge has already been consumed."
            if datetime.fromisoformat(str(row["expires_at"])) < now:
                return None, "Approval challenge has expired."
            if str(row["owner_id"]) != owner_id:
                return None, "Approval challenge owner mismatch."
            if str(row["run_id"]) != run_id or str(row["finding_id"]) != finding_id:
                return None, "Approval challenge does not match target run or finding."
            if not hmac.compare_digest(str(row["patch_hash"]), patch_hash):
                return None, "Approval challenge patch hash mismatch."
            if not hmac.compare_digest(_hash_token(code), str(row["code_hash"])):
                return None, "Invalid approval confirmation code."
            cur = conn.execute(
                "UPDATE cp_approval_challenges SET consumed_at = ? WHERE challenge_id = ? AND consumed_at IS NULL",
                (now.isoformat(), cid),
            )
            if cur.rowcount != 1:
                return None, "Approval challenge has already been consumed."
            auth_id = f"cpauth-{uuid.uuid4().hex[:12]}"
            secret = secrets.token_urlsafe(32)
            raw_token = f"vpra_{auth_id}.{secret}"
            expires = now + timedelta(seconds=max(30, min(900, int(auth_ttl_seconds))))
            conn.execute(
                """
                INSERT INTO cp_patch_authorizations
                    (auth_id, token_hash, owner_id, run_id, finding_id, patch_hash, actor, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    auth_id,
                    _hash_token(raw_token),
                    owner_id,
                    run_id,
                    finding_id,
                    patch_hash,
                    actor,
                    expires.isoformat(),
                    now.isoformat(),
                ),
            )
        return {
            "auth_id": auth_id,
            "approval_token": raw_token,
            "patch_hash": patch_hash,
            "expires_at": expires.isoformat(),
        }, ""

    def consume_patch_authorization(
        self,
        raw_token: str,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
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
            if row is None:
                return None, "Invalid cloud patch approval_token."
            if row["consumed_at"]:
                return None, "Cloud patch approval_token has already been used (replay rejected)."
            if datetime.fromisoformat(str(row["expires_at"])) < now:
                return None, "Cloud patch approval_token has expired; approve again in the UI."
            if str(row["owner_id"]) != owner_id:
                return None, "Cloud patch approval_token owner mismatch."
            if str(row["run_id"]) != run_id or str(row["finding_id"]) != finding_id:
                return None, "Cloud patch approval_token does not match target run or finding."
            if not hmac.compare_digest(str(row["patch_hash"]), patch_hash):
                return None, "Synced patch changed after approval (patch hash mismatch)."
            cur = conn.execute(
                """
                UPDATE cp_patch_authorizations
                SET consumed_at = ?
                WHERE auth_id = ? AND consumed_at IS NULL AND owner_id = ? AND run_id = ? AND finding_id = ? AND patch_hash = ?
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
