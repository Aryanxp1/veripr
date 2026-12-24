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

            conn.execute(
                "UPDATE cp_pairing_sessions SET consumed_at = ? WHERE pairing_id = ?",
                (now.isoformat(), str(row["pairing_id"])),
            )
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
        return JobRecord(
            job_id=str(row["job_id"]),
            owner_id=str(row["owner_id"]),
            job_type=row["job_type"],
            execution_target=row["execution_target"],
            target_device_id=row["target_device_id"],
            status=row["status"],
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

    def save_synced_run(self, owner_id: str, device_id: str, payload: SyncedRunPayload) -> SyncedRunPayload:
        payload.owner_id = owner_id
        payload.device_id = device_id
        with self._session() as conn:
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


class DeviceConnectionHub:
    """In-memory asyncio WebSocket registry for connected desktop devices and mobile/web subscribers."""

    def __init__(self) -> None:
        self._devices: dict[tuple[str, str], WebSocket] = {}
        self._clients: dict[str, set[WebSocket]] = {}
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
        async with self._lock:
            ws = self._devices.pop((owner_id, device_id), None)
        if ws is not None:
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

    async def register_client(self, owner_id: str, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.setdefault(owner_id, set()).add(ws)

    async def unregister_client(self, owner_id: str, ws: WebSocket) -> None:
        async with self._lock:
            group = self._clients.get(owner_id)
            if group is not None:
                group.discard(ws)
                if not group:
                    self._clients.pop(owner_id, None)

    async def broadcast_to_owner(self, owner_id: str, event: dict[str, Any]) -> None:
        targets = list(self._clients.get(owner_id, set()))
        stale: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(event)
            except Exception:
                stale.append(ws)
        for ws in stale:
            await self.unregister_client(owner_id, ws)
