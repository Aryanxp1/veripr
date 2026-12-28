from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from .approval_auth import (
    approval_challenge_digest_b64url,
    b64url_encode,
    canonical_approval_message,
    classify_attestation_assurance,
    load_public_key_pem,
    verify_device_key_proof,
    verify_webauthn_assertion,
)
from .models import ReviewRun, TRUSTED_HUMAN_APPROVAL_SOURCES
from .paths import candidate_db_paths


def _sha256_text(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _candidate_default_db_paths() -> list[Path]:
    return candidate_db_paths()


def _default_db_path() -> Path:
    path = _candidate_default_db_paths()[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


class VeriPRMemoryStore:
    """SQLite persistence for review runs and repo-specific human feedback memory."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        explicit = db_path is not None or bool((os.getenv("VERIPR_DB_PATH") or "").strip())
        if explicit:
            candidates = [Path(db_path)] if db_path is not None else _candidate_default_db_paths()
        else:
            candidates = _candidate_default_db_paths()

        last_err: Exception | None = None
        for idx, candidate in enumerate(candidates):
            try:
                candidate.parent.mkdir(parents=True, exist_ok=True)
                self.db_path = candidate
                self._init_schema()
                if idx > 0:
                    print(
                        f"VeriPR DB fallback active: using {self.db_path} (default location was not writable).",
                        file=sys.stderr,
                    )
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
                CREATE TABLE IF NOT EXISTS review_runs (
                    run_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL DEFAULT 'local',
                    trace_id TEXT NOT NULL DEFAULT '',
                    repo_path TEXT NOT NULL,
                    target_label TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    model TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_created ON review_runs(created_at DESC);
                CREATE TABLE IF NOT EXISTS repo_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id TEXT NOT NULL DEFAULT 'local',
                    repo_path TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    rule_matched TEXT NOT NULL,
                    title TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_feedback_repo ON repo_feedback(repo_path);
                """
            )
            run_cols = {row["name"] for row in conn.execute("PRAGMA table_info(review_runs)").fetchall()}
            if "owner_id" not in run_cols:
                conn.execute("ALTER TABLE review_runs ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'local'")
            if "trace_id" not in run_cols:
                conn.execute("ALTER TABLE review_runs ADD COLUMN trace_id TEXT NOT NULL DEFAULT ''")
            missing_tids = conn.execute(
                "SELECT run_id, payload_json FROM review_runs WHERE trace_id = ''"
            ).fetchall()
            if missing_tids:
                from .trajectory import canonical_trace_id

                for row in missing_tids:
                    try:
                        raw_tid = json.loads(row["payload_json"]).get("trace_id")
                    except Exception:
                        raw_tid = None
                    tid = canonical_trace_id(raw_tid, row["run_id"])
                    conn.execute("UPDATE review_runs SET trace_id = ? WHERE run_id = ?", (tid, row["run_id"]))
            fb_cols = {row["name"] for row in conn.execute("PRAGMA table_info(repo_feedback)").fetchall()}
            if "owner_id" not in fb_cols:
                conn.execute("ALTER TABLE repo_feedback ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'local'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_owner ON review_runs(owner_id, created_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_trace_id ON review_runs(trace_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_feedback_owner ON repo_feedback(owner_id, repo_path)")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS approval_credentials (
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
                CREATE INDEX IF NOT EXISTS idx_approval_creds_owner ON approval_credentials(owner_id);
                CREATE TABLE IF NOT EXISTS approval_enrollment_tokens (
                    token_id TEXT PRIMARY KEY,
                    token_hash TEXT UNIQUE NOT NULL,
                    owner_id TEXT NOT NULL,
                    label TEXT NOT NULL DEFAULT '',
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_approval_enroll_tokens_owner ON approval_enrollment_tokens(owner_id);
                CREATE TABLE IF NOT EXISTS approval_registration_challenges (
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
                CREATE TABLE IF NOT EXISTS approval_challenges (
                    challenge_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    finding_id TEXT NOT NULL,
                    patch_hash TEXT NOT NULL,
                    ui_source TEXT NOT NULL,
                    code_hash TEXT NOT NULL DEFAULT '',
                    nonce TEXT NOT NULL DEFAULT '',
                    channel_id TEXT NOT NULL DEFAULT '',
                    failed_attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS patch_authorizations (
                    auth_id TEXT PRIMARY KEY,
                    token_hash TEXT UNIQUE NOT NULL,
                    owner_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    finding_id TEXT NOT NULL,
                    patch_hash TEXT NOT NULL,
                    ui_source TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    channel_id TEXT NOT NULL DEFAULT '',
                    credential_id TEXT NOT NULL DEFAULT '',
                    proof_type TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'available',
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_patch_auth_lookup
                    ON patch_authorizations(owner_id, run_id, finding_id);
                """
            )
            ac_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(approval_challenges)").fetchall()}
            for cname, cdef in (
                ("nonce", "TEXT NOT NULL DEFAULT ''"),
                ("channel_id", "TEXT NOT NULL DEFAULT ''"),
                ("failed_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("max_attempts", "INTEGER NOT NULL DEFAULT 3"),
            ):
                if cname not in ac_cols:
                    conn.execute(f"ALTER TABLE approval_challenges ADD COLUMN {cname} {cdef}")
            pa_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(patch_authorizations)").fetchall()}
            for cname, cdef in (
                ("channel_id", "TEXT NOT NULL DEFAULT ''"),
                ("credential_id", "TEXT NOT NULL DEFAULT ''"),
                ("proof_type", "TEXT NOT NULL DEFAULT ''"),
                ("state", "TEXT NOT NULL DEFAULT 'available'"),
            ):
                if cname not in pa_cols:
                    conn.execute(f"ALTER TABLE patch_authorizations ADD COLUMN {cname} {cdef}")
            cred_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(approval_credentials)").fetchall()}
            for cname, cdef in (
                ("attestation_format", "TEXT NOT NULL DEFAULT 'none'"),
                ("hardware_attestation_verified", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if cname not in cred_cols:
                    conn.execute(f"ALTER TABLE approval_credentials ADD COLUMN {cname} {cdef}")
            rc_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(approval_registration_challenges)").fetchall()}
            if "enrollment_token_id" not in rc_cols:
                conn.execute("ALTER TABLE approval_registration_challenges ADD COLUMN enrollment_token_id TEXT NOT NULL DEFAULT ''")

    @staticmethod
    def fingerprint(path: str, title: str, existing_code: str) -> str:
        raw = f"{path}|{title.strip().lower()}|{existing_code.strip()}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:24]

    @staticmethod
    def canonical_repo_path(repo_path: str) -> str:
        return os.path.normcase(os.path.normpath(repo_path.strip()))

    @classmethod
    def repo_id_for_path(cls, repo_path: str) -> str:
        norm = cls.canonical_repo_path(repo_path)
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def infer_mode(target_label: str) -> str:
        label = (target_label or "").strip().lower()
        if label.startswith("github:") or label.startswith("pr #") or label.startswith("pr "):
            return "github-pr"
        if label.startswith("scan:") or label.startswith("scan "):
            return "scan"
        if label.startswith("commit:") or label.startswith("commit "):
            return "commit"
        if ".." in label:
            return "range"
        if "staged" in label:
            return "staged"
        return "workspace"

    def save_run(self, run: ReviewRun) -> None:
        from .trajectory import canonical_trace_id

        owner = (run.owner_id or "local").strip() or "local"
        tid = canonical_trace_id(run.trace_id, run.run_id)
        with self._session() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO review_runs (run_id, owner_id, trace_id, repo_path, target_label, created_at, model, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (run.run_id, owner, tid, run.repo_path, run.target_label, run.created_at, run.model, run.model_dump_json()),
            )

    def get_run(self, run_id: str, *, owner_id: str | None = None) -> ReviewRun | None:
        with self._session() as conn:
            if owner_id is not None:
                row = conn.execute(
                    "SELECT payload_json, owner_id FROM review_runs WHERE run_id = ? AND owner_id = ?",
                    (run_id, owner_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT payload_json, owner_id FROM review_runs WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
        if not row:
            return None
        run = ReviewRun.model_validate_json(row["payload_json"])
        if not run.owner_id:
            run.owner_id = row["owner_id"] or "local"
        return run

    def owns_trace(self, trace_id: str, owner_id: str) -> bool:
        """True only if every run using this trace_id belongs to owner_id."""
        clean = (trace_id or "").strip().lower()
        if not clean:
            return False
        with self._session() as conn:
            rows = conn.execute(
                "SELECT DISTINCT owner_id FROM review_runs WHERE trace_id = ?",
                (clean,),
            ).fetchall()
        return {row["owner_id"] for row in rows} == {owner_id}

    def recent_owned_traces(self, owner_id: str) -> list[dict[str, str]]:
        """Return one recent run per exclusively owned trace for the Observatory picker."""
        with self._session() as conn:
            rows = conn.execute(
                """
                SELECT r.trace_id, r.run_id FROM review_runs AS r
                WHERE r.owner_id = ? AND r.trace_id != ''
                  AND NOT EXISTS (
                    SELECT 1 FROM review_runs AS other
                    WHERE other.trace_id = r.trace_id AND other.owner_id != r.owner_id
                  )
                ORDER BY r.created_at DESC LIMIT 100
                """,
                (owner_id,),
            ).fetchall()
        latest: dict[str, str] = {}
        for row in rows:
            latest.setdefault(row["trace_id"], row["run_id"])
        return [{"trace_id": tid, "run_id": rid} for tid, rid in latest.items()][:15]

    def list_runs(self, limit: int = 25, *, owner_id: str | None = None) -> list[dict[str, object]]:
        with self._session() as conn:
            if owner_id is not None:
                rows = conn.execute(
                    "SELECT run_id, owner_id, repo_path, target_label, created_at, model, payload_json FROM review_runs WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?",
                    (owner_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT run_id, owner_id, repo_path, target_label, created_at, model, payload_json FROM review_runs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        out: list[dict[str, object]] = []
        for row in rows:
            data = json.loads(row["payload_json"])
            out.append(
                {
                    "run_id": row["run_id"],
                    "owner_id": row["owner_id"] or data.get("owner_id") or "local",
                    "repo_path": row["repo_path"],
                    "target_label": row["target_label"],
                    "created_at": row["created_at"],
                    "model": row["model"],
                    "repo_id": self.repo_id_for_path(row["repo_path"]),
                    "repo_name": Path(row["repo_path"]).name or row["repo_path"],
                    "mode": self.infer_mode(row["target_label"]),
                    "eval_engine": data.get("eval_engine", "local"),
                    "trace_id": data.get("trace_id", ""),
                    "parent_run_id": data.get("parent_run_id"),
                    "branch_name": data.get("branch_name", "main"),
                    "branch_from_step": data.get("branch_from_step"),
                    "branch_rule_override": data.get("branch_rule_override"),
                    "trajectdb_synced": bool(data.get("trajectdb_synced", False)),
                    "metrics": data.get("metrics", {}),
                }
            )
        return out

    def list_repos(self, limit: int = 500, *, owner_id: str | None = None) -> list[dict[str, object]]:
        runs = self.list_runs(limit=limit, owner_id=owner_id)
        grouped: dict[str, dict[str, object]] = {}
        for r in runs:
            repo_id = str(r["repo_id"])
            metrics = r.get("metrics") or {}
            verified = int(metrics.get("verified_count", 0) or 0)
            total = int(metrics.get("total_candidates", 0) or 0)
            caught = max(0, total - verified)
            if repo_id not in grouped:
                grouped[repo_id] = {
                    "repo_id": repo_id,
                    "repo_name": r["repo_name"],
                    "repo_path": r["repo_path"],
                    "session_count": 0,
                    "last_modified": r["created_at"],
                    "latest_run_id": r["run_id"],
                    "latest_model": r["model"],
                    "verified_total": 0,
                    "quarantined_total": 0,
                }
            entry = grouped[repo_id]
            entry["session_count"] = int(entry["session_count"]) + 1
            entry["verified_total"] = int(entry["verified_total"]) + verified
            entry["quarantined_total"] = int(entry["quarantined_total"]) + caught
            if str(r["created_at"]) > str(entry["last_modified"]):
                entry["last_modified"] = r["created_at"]
                entry["latest_run_id"] = r["run_id"]
                entry["latest_model"] = r["model"]
        return sorted(grouped.values(), key=lambda x: str(x["last_modified"]), reverse=True)

    def list_repo_sessions(
        self, repo_id: str, limit: int = 200, *, owner_id: str | None = None
    ) -> tuple[dict[str, object] | None, list[dict[str, object]]]:
        runs = [r for r in self.list_runs(limit=limit, owner_id=owner_id) if str(r["repo_id"]) == repo_id]
        if not runs:
            return None, []
        runs.sort(key=lambda x: str(x["created_at"]), reverse=True)
        for idx, run in enumerate(runs):
            run["previous_run_id"] = runs[idx + 1]["run_id"] if idx + 1 < len(runs) else None
        repo_meta = next((repo for repo in self.list_repos(limit=limit, owner_id=owner_id) if repo["repo_id"] == repo_id), None)
        return repo_meta, runs

    def record_feedback(
        self,
        *,
        repo_path: str,
        path: str,
        title: str,
        existing_code: str,
        decision: str,
        rule_matched: str,
        reason: str = "",
        owner_id: str = "local",
    ) -> None:
        fp = self.fingerprint(path, title, existing_code)
        now = datetime.now(timezone.utc).isoformat()
        owner = (owner_id or "local").strip() or "local"
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO repo_feedback (owner_id, repo_path, fingerprint, decision, rule_matched, title, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (owner, repo_path, fp, decision, rule_matched, title, reason, now),
            )

    def dismissed_fingerprints(self, repo_path: str, *, owner_id: str | None = None) -> set[str]:
        with self._session() as conn:
            if owner_id is not None:
                rows = conn.execute(
                    "SELECT fingerprint FROM repo_feedback WHERE repo_path = ? AND owner_id = ? AND decision = 'rejected'",
                    (repo_path, owner_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT fingerprint FROM repo_feedback WHERE repo_path = ? AND decision = 'rejected'",
                    (repo_path,),
                ).fetchall()
        return {row["fingerprint"] for row in rows}

    def recent_feedback_notes(self, repo_path: str, limit: int = 8, *, owner_id: str | None = None) -> list[str]:
        with self._session() as conn:
            if owner_id is not None:
                rows = conn.execute(
                    """
                    SELECT decision, rule_matched, title, reason
                    FROM repo_feedback
                    WHERE repo_path = ? AND owner_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (repo_path, owner_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT decision, rule_matched, title, reason
                    FROM repo_feedback
                    WHERE repo_path = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (repo_path, limit),
                ).fetchall()
        return [
            f"- [{r['decision']}] ({r['rule_matched']}) {r['title']}: {r['reason'] or 'no note'}"
            for r in rows
        ]

    def list_feedback(
        self,
        repo_path: str | None = None,
        *,
        decision: str | None = None,
        limit: int = 50,
        owner_id: str | None = None,
    ) -> list[dict[str, object]]:
        clauses: list[str] = []
        params: list[object] = []
        if owner_id is not None:
            clauses.append("owner_id = ?")
            params.append(owner_id)
        if repo_path:
            clauses.append("repo_path = ?")
            params.append(repo_path)
        if decision:
            clauses.append("decision = ?")
            params.append(decision)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 200)))
        with self._session() as conn:
            rows = conn.execute(
                f"""
                SELECT id, owner_id, repo_path, fingerprint, decision, rule_matched, title, reason, created_at
                FROM repo_feedback
                {where}
                ORDER BY id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [
            {
                "id": row["id"],
                "owner_id": row["owner_id"] or "local",
                "repo_path": row["repo_path"],
                "repo_name": Path(row["repo_path"]).name or row["repo_path"],
                "repo_id": self.repo_id_for_path(row["repo_path"]),
                "fingerprint": row["fingerprint"],
                "decision": row["decision"],
                "rule_matched": row["rule_matched"],
                "title": row["title"],
                "reason": row["reason"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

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
        cid = (credential_id or "").strip()
        if not cid:
            cid = f"cred-{uuid.uuid4().hex[:12]}"
        now = _utcnow().isoformat()
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO approval_credentials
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
                WHERE approval_credentials.owner_id = excluded.owner_id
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
            row = conn.execute("SELECT * FROM approval_credentials WHERE credential_id = ? AND owner_id = ?", (cid, owner_id)).fetchone()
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
        include_revoked: bool = False,
    ) -> list[dict[str, object]]:
        clauses = ["owner_id = ?"]
        params: list[object] = [owner_id]
        if not include_revoked:
            clauses.append("revoked_at IS NULL")
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if device_id is not None:
            clauses.append("device_id = ?")
            params.append(device_id)
        with self._session() as conn:
            rows = conn.execute(
                f"SELECT * FROM approval_credentials WHERE {' AND '.join(clauses)} ORDER BY created_at DESC",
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
            raise ValueError("owner_id is required to issue an enrollment token.")
        now = _utcnow()
        expires = now + timedelta(seconds=max(30, min(300, int(ttl_seconds))))
        token_id = f"enr-{uuid.uuid4().hex[:12]}"
        secret = secrets.token_urlsafe(32)
        raw_token = f"vpenr_{token_id}.{secret}"
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE approval_enrollment_tokens SET consumed_at = ? WHERE owner_id = ? AND consumed_at IS NULL",
                (now.isoformat(), owner),
            )
            conn.execute(
                """
                INSERT INTO approval_enrollment_tokens
                    (token_id, token_hash, owner_id, label, expires_at, consumed_at, created_at)
                VALUES (?, ?, ?, ?, ?, NULL, ?)
                """,
                (token_id, _sha256_text(raw_token), owner, label[:120], expires.isoformat(), now.isoformat()),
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
        cand_hash = _sha256_text(cand)
        now = _utcnow()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM approval_enrollment_tokens WHERE token_hash = ?",
                (cand_hash,),
            ).fetchone()
        if row is None:
            return None, "Invalid WebAuthn enrollment token."
        if row["consumed_at"]:
            return None, "WebAuthn enrollment token has already been used."
        if str(row["owner_id"]) != owner_id:
            return None, "WebAuthn enrollment token owner mismatch."
        if datetime.fromisoformat(str(row["expires_at"])) < now:
            return None, "WebAuthn enrollment token has expired."
        return str(row["token_id"]), ""

    def revoke_approval_credential(self, credential_id: str, owner_id: str) -> bool:
        with self._session() as conn:
            cur = conn.execute(
                "UPDATE approval_credentials SET revoked_at = ? WHERE credential_id = ? AND owner_id = ? AND revoked_at IS NULL",
                (_utcnow().isoformat(), credential_id, owner_id),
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
            raise ValueError("enrollment_token_id is required for WebAuthn registration challenge.")
        now = _utcnow()
        expires = now + timedelta(seconds=max(60, min(600, int(ttl_seconds))))
        cid = f"wreg-{uuid.uuid4().hex[:12]}"
        challenge = b64url_encode(secrets.token_bytes(32))
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO approval_registration_challenges
                    (challenge_id, owner_id, rp_id, challenge_b64url, label, enrollment_token_id, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, owner_id, rp_id, challenge, label[:120], enrollment_token_id.strip(), expires.isoformat(), now.isoformat()),
            )
        return {
            "challenge_id": cid,
            "challenge": challenge,
            "rp": {"id": rp_id, "name": "VeriPR"},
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
        cand_hash = _sha256_text(cand)
        now = _utcnow()
        now_iso = now.isoformat()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM approval_registration_challenges WHERE challenge_id = ?",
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
                "SELECT * FROM approval_enrollment_tokens WHERE token_hash = ?",
                (cand_hash,),
            ).fetchone()
            if tok_row is None:
                conn.rollback()
                return None, "Invalid WebAuthn enrollment token."
            if tok_row["consumed_at"]:
                conn.rollback()
                return None, "WebAuthn enrollment token has already been used."
            if str(tok_row["owner_id"]) != owner_id:
                conn.rollback()
                return None, "WebAuthn enrollment token owner mismatch."
            if datetime.fromisoformat(str(tok_row["expires_at"])) < now:
                conn.rollback()
                return None, "WebAuthn enrollment token has expired."
            if not bound_tok_id or str(tok_row["token_id"]) != bound_tok_id:
                conn.rollback()
                return None, "WebAuthn enrollment token does not match the registration challenge."
            c_upd = conn.execute(
                "UPDATE approval_registration_challenges SET consumed_at = ? WHERE challenge_id = ? AND consumed_at IS NULL",
                (now_iso, challenge_id.strip()),
            )
            t_upd = conn.execute(
                "UPDATE approval_enrollment_tokens SET consumed_at = ? WHERE token_id = ? AND consumed_at IS NULL",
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
        ui_source: str,
        channel_id: str,
        allowed_credentials: list[dict[str, object]],
        rp_id: str = "127.0.0.1",
        ttl_seconds: int = 120,
    ) -> dict[str, object]:
        if ui_source not in TRUSTED_HUMAN_APPROVAL_SOURCES:
            raise ValueError(f"Untrusted approval UI source: {ui_source!r}")
        if not channel_id:
            raise ValueError("Approval challenge requires a non-empty channel_id.")
        if not allowed_credentials:
            raise ValueError("Approval challenge requires at least one enrolled step-up credential.")
        now = _utcnow()
        expires = now + timedelta(seconds=max(30, min(300, int(ttl_seconds))))
        expires_iso = expires.isoformat()
        challenge_id = f"ach-{uuid.uuid4().hex[:12]}"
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
                INSERT INTO approval_challenges
                    (challenge_id, owner_id, run_id, finding_id, patch_hash, ui_source, code_hash, nonce, channel_id, failed_attempts, max_attempts, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, 0, 3, ?, ?)
                """,
                (challenge_id, owner_id, run_id, finding_id, patch_hash, ui_source, nonce, channel_id, expires_iso, now.isoformat()),
            )
        # Never return a confirmation secret/code; caller must produce a valid cryptographic signature proving UV/UP.
        return {
            "challenge_id": challenge_id,
            "nonce": nonce,
            "challenge_digest": challenge_digest,
            "canonical_message": canon_msg.decode("utf-8"),
            "patch_hash": patch_hash,
            "ui_source": ui_source,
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
            return None, "Approval confirmation requires an authenticated step-up channel."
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
            row = conn.execute("SELECT * FROM approval_challenges WHERE challenge_id = ?", (cid,)).fetchone()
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
                return None, "Approval challenge patch hash mismatch; the patch changed after challenge creation."
            ui_source = str(row["ui_source"])
            if ui_source not in TRUSTED_HUMAN_APPROVAL_SOURCES:
                conn.rollback()
                return None, f"Untrusted approval UI source: {ui_source!r}."

            def _record_failure(reason: str) -> tuple[dict[str, str] | None, str]:
                fails = int(row["failed_attempts"] or 0) + 1
                max_f = max(1, int(row["max_attempts"] or 3))
                if fails >= max_f:
                    conn.execute(
                        "UPDATE approval_challenges SET failed_attempts = ?, consumed_at = ? WHERE challenge_id = ?",
                        (fails, now.isoformat(), cid),
                    )
                    conn.commit()
                    return None, f"{reason} Challenge locked out after {fails} failed attempts."
                conn.execute(
                    "UPDATE approval_challenges SET failed_attempts = ? WHERE challenge_id = ?",
                    (fails, cid),
                )
                conn.commit()
                return None, reason

            cred_row = conn.execute(
                "SELECT * FROM approval_credentials WHERE credential_id = ? AND owner_id = ? AND revoked_at IS NULL",
                (cred_id, owner_id),
            ).fetchone()
            if cred_row is None:
                return _record_failure("Unknown or revoked approval credential.")
            if str(cred_row["kind"]) != proof_type:
                return _record_failure("Approval credential kind mismatch.")
            if device_id and str(cred_row["device_id"] or "") and str(cred_row["device_id"]) != device_id:
                return _record_failure("Approval credential is bound to a different device.")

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
                "UPDATE approval_challenges SET consumed_at = ? WHERE challenge_id = ? AND consumed_at IS NULL",
                (now.isoformat(), cid),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return None, "Approval challenge has already been consumed."
            if new_sign_count is not None:
                conn.execute(
                    "UPDATE approval_credentials SET sign_count = ? WHERE credential_id = ?",
                    (new_sign_count, cred_id),
                )

            auth_id = f"auth-{uuid.uuid4().hex[:12]}"
            secret = secrets.token_urlsafe(32)
            raw_token = f"vpra_{auth_id}.{secret}"
            expires = now + timedelta(seconds=max(30, min(900, int(auth_ttl_seconds))))
            conn.execute(
                """
                INSERT INTO patch_authorizations
                    (auth_id, token_hash, owner_id, run_id, finding_id, patch_hash, ui_source, actor, channel_id, credential_id, proof_type, state, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'available', ?, ?)
                """,
                (
                    auth_id,
                    _sha256_text(raw_token),
                    owner_id,
                    run_id,
                    finding_id,
                    patch_hash,
                    ui_source,
                    actor,
                    channel_id,
                    cred_id,
                    proof_type,
                    expires.isoformat(),
                    now.isoformat(),
                ),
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
            "ui_source": ui_source,
            "channel_id": channel_id,
            "credential_id": cred_id,
            "proof_type": proof_type,
            "expires_at": expires.isoformat(),
        }, ""

    def issue_trusted_patch_authorization(
        self,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        ui_source: str,
        actor: str,
        auth_id: str | None = None,
        ttl_seconds: int = 300,
    ) -> dict[str, str]:
        if ui_source not in TRUSTED_HUMAN_APPROVAL_SOURCES:
            raise ValueError(f"Untrusted approval UI source: {ui_source!r}")
        now = _utcnow()
        expires = now + timedelta(seconds=max(30, min(900, int(ttl_seconds))))
        eff_auth_id = (auth_id or "").strip() or f"auth-{uuid.uuid4().hex[:12]}"
        secret = secrets.token_urlsafe(32)
        raw_token = f"vpra_{eff_auth_id}.{secret}"
        with self._session() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO patch_authorizations
                    (auth_id, token_hash, owner_id, run_id, finding_id, patch_hash, ui_source, actor, expires_at, consumed_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    eff_auth_id,
                    _sha256_text(raw_token),
                    owner_id,
                    run_id,
                    finding_id,
                    patch_hash,
                    ui_source,
                    actor,
                    expires.isoformat(),
                    now.isoformat(),
                ),
            )
        return {
            "auth_id": eff_auth_id,
            "approval_token": raw_token,
            "patch_hash": patch_hash,
            "ui_source": ui_source,
            "expires_at": expires.isoformat(),
        }

    def _validate_auth_row(
        self,
        row: sqlite3.Row | None,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        channel_id: str = "",
        expected_token_hash: str | None = None,
    ) -> str:
        if row is None:
            return "Invalid patch approval authorization."
        if expected_token_hash is not None and not hmac.compare_digest(expected_token_hash, str(row["token_hash"])):
            return "Invalid patch approval authorization token."
        if row["consumed_at"]:
            return "Patch approval authorization has already been used (replay rejected)."
        if datetime.fromisoformat(str(row["expires_at"])) < _utcnow():
            return "Patch approval authorization has expired; approve the finding again in the UI."
        if str(row["owner_id"]) != owner_id:
            return "Patch approval authorization owner mismatch."
        if str(row["run_id"]) != run_id or str(row["finding_id"]) != finding_id:
            return "Patch approval authorization does not match target run or finding."
        if not hmac.compare_digest(str(row["patch_hash"]), patch_hash):
            return "Patch content changed after approval (patch hash mismatch)."
        if str(row["ui_source"]) not in TRUSTED_HUMAN_APPROVAL_SOURCES:
            return f"Untrusted approval UI source: {row['ui_source']!r}."
        stored_chan = str(row["channel_id"] or "") if "channel_id" in row.keys() else ""
        if stored_chan and channel_id and stored_chan != channel_id:
            return "Patch approval authorization is bound to a different session or device."
        if stored_chan and not channel_id and expected_token_hash is not None:
            return "Patch approval authorization requires the same authenticated approval channel."
        return ""

    def validate_patch_authorization(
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
            return None, "Missing or malformed patch approval_token; confirm approval in the VeriPR UI first."
        cand_hash = _sha256_text(cand)
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM patch_authorizations WHERE token_hash = ?",
                (cand_hash,),
            ).fetchone()
        err = self._validate_auth_row(
            row,
            owner_id=owner_id,
            run_id=run_id,
            finding_id=finding_id,
            patch_hash=patch_hash,
            channel_id=channel_id,
            expected_token_hash=cand_hash,
        )
        if err:
            return None, err
        assert row is not None
        return {
            "auth_id": str(row["auth_id"]),
            "patch_hash": str(row["patch_hash"]),
            "ui_source": str(row["ui_source"]),
            "actor": str(row["actor"]),
            "expires_at": str(row["expires_at"]),
        }, ""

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
            return None, "Missing or malformed patch approval_token."
        cand_hash = _sha256_text(cand)
        now = _utcnow().isoformat()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM patch_authorizations WHERE token_hash = ?",
                (cand_hash,),
            ).fetchone()
            err = self._validate_auth_row(
                row,
                owner_id=owner_id,
                run_id=run_id,
                finding_id=finding_id,
                patch_hash=patch_hash,
                channel_id=channel_id,
                expected_token_hash=cand_hash,
            )
            if err:
                return None, err
            assert row is not None
            cur = conn.execute(
                """
                UPDATE patch_authorizations
                SET consumed_at = ?, state = 'consumed'
                WHERE auth_id = ? AND consumed_at IS NULL AND owner_id = ? AND run_id = ? AND finding_id = ? AND patch_hash = ?
                """,
                (now, str(row["auth_id"]), owner_id, run_id, finding_id, patch_hash),
            )
            if cur.rowcount != 1:
                return None, "Patch approval authorization has already been used (replay rejected)."
        return {
            "auth_id": str(row["auth_id"]),
            "patch_hash": str(row["patch_hash"]),
            "ui_source": str(row["ui_source"]),
            "actor": str(row["actor"]),
            "expires_at": str(row["expires_at"]),
        }, ""

    def validate_patch_authorization_by_id(
        self,
        auth_id: str,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        channel_id: str = "",
    ) -> tuple[dict[str, str] | None, str]:
        aid = (auth_id or "").strip()
        if not aid:
            return None, "Missing approval_auth_id."
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM patch_authorizations WHERE auth_id = ?",
                (aid,),
            ).fetchone()
        err = self._validate_auth_row(
            row,
            owner_id=owner_id,
            run_id=run_id,
            finding_id=finding_id,
            patch_hash=patch_hash,
            channel_id=channel_id,
        )
        if err:
            return None, err
        assert row is not None
        return {
            "auth_id": str(row["auth_id"]),
            "patch_hash": str(row["patch_hash"]),
            "ui_source": str(row["ui_source"]),
            "actor": str(row["actor"]),
            "expires_at": str(row["expires_at"]),
        }, ""

    def consume_patch_authorization_by_id(
        self,
        auth_id: str,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        channel_id: str = "",
    ) -> tuple[dict[str, str] | None, str]:
        aid = (auth_id or "").strip()
        if not aid:
            return None, "Missing approval_auth_id."
        now = _utcnow().isoformat()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM patch_authorizations WHERE auth_id = ?",
                (aid,),
            ).fetchone()
            err = self._validate_auth_row(
                row,
                owner_id=owner_id,
                run_id=run_id,
                finding_id=finding_id,
                patch_hash=patch_hash,
                channel_id=channel_id,
            )
            if err:
                return None, err
            assert row is not None
            cur = conn.execute(
                """
                UPDATE patch_authorizations
                SET consumed_at = ?, state = 'consumed'
                WHERE auth_id = ? AND consumed_at IS NULL AND owner_id = ? AND run_id = ? AND finding_id = ? AND patch_hash = ?
                """,
                (now, aid, owner_id, run_id, finding_id, patch_hash),
            )
            if cur.rowcount != 1:
                return None, "Patch approval authorization has already been used (replay rejected)."
        return {
            "auth_id": str(row["auth_id"]),
            "patch_hash": str(row["patch_hash"]),
            "ui_source": str(row["ui_source"]),
            "actor": str(row["actor"]),
            "expires_at": str(row["expires_at"]),
        }, ""

    @staticmethod
    def _file_sha256(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    def backup_to(
        self,
        dest_path: str | Path,
        *,
        write_sha256: bool = True,
        keep_last: int | None = None,
    ) -> Path:
        """Create a consistent WAL-safe online SQLite backup, verify integrity, optionally emit .sha256 and prune old backups."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        src_conn = self._connect()
        dst_conn = sqlite3.connect(str(dest), timeout=5.0)
        try:
            src_conn.backup(dst_conn)
            check = dst_conn.execute("PRAGMA integrity_check").fetchone()
            if not check or str(check[0]).lower() != "ok":
                raise RuntimeError(f"Backup integrity_check failed: {check}")
        finally:
            dst_conn.close()
            src_conn.close()
        if write_sha256:
            digest = self._file_sha256(dest)
            sha_file = dest.with_name(dest.name + ".sha256")
            sha_file.write_text(f"{digest}  {dest.name}\n", encoding="utf-8")
        if keep_last is not None and keep_last >= 1:
            candidates = sorted(
                (p for p in dest.parent.glob("*.db") if p.is_file()),
                key=lambda p: (p.stat().st_mtime, p.name),
                reverse=True,
            )
            for old in candidates[int(keep_last) :]:
                try:
                    old.unlink()
                except OSError:
                    pass
                old_sha = old.with_name(old.name + ".sha256")
                if old_sha.is_file():
                    try:
                        old_sha.unlink()
                    except OSError:
                        pass
        return dest

    @classmethod
    def restore_db_file(
        cls,
        target_db_path: str | Path,
        backup_path: str | Path,
        *,
        verify_only: bool = False,
        expected_sha256: str = "",
    ) -> dict[str, object]:
        """Verify backup checksum & integrity and restore safely over target_db_path (works even if live DB is corrupted)."""
        import shutil

        db_path = Path(target_db_path)
        src = Path(backup_path)
        if not src.is_file():
            raise FileNotFoundError(f"Backup file not found: {src}")
        actual_sha = cls._file_sha256(src)
        req_sha = (expected_sha256 or "").strip().lower()
        sidecar = src.with_name(src.name + ".sha256")
        checksum_verified = False
        if not req_sha and sidecar.is_file():
            first_line = sidecar.read_text(encoding="utf-8").strip().splitlines()
            if first_line:
                req_sha = first_line[0].split()[0].strip().lower()
        if req_sha:
            if not hmac.compare_digest(actual_sha, req_sha):
                raise ValueError(f"Backup SHA-256 mismatch: expected {req_sha}, got {actual_sha}.")
            checksum_verified = True

        src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=5.0)
        try:
            check = src_conn.execute("PRAGMA integrity_check").fetchone()
            if not check or str(check[0]).lower() != "ok":
                raise RuntimeError(f"Backup integrity_check failed: {check}")
            if verify_only:
                return {
                    "ok": True,
                    "verify_only": True,
                    "backup_path": str(src),
                    "sha256": actual_sha,
                    "checksum_verified": checksum_verified,
                    "integrity": "ok",
                }
        finally:
            src_conn.close()

        db_path.parent.mkdir(parents=True, exist_ok=True)
        pre_restore_bak = ""
        if db_path.exists():
            ts = _utcnow().strftime("%Y%m%dT%H%M%SZ")
            bak_path = db_path.with_name(f"{db_path.name}.pre-restore-{ts}.bak")
            shutil.copy2(str(db_path), str(bak_path))
            pre_restore_bak = str(bak_path)
        for suffix in ("-wal", "-shm"):
            side = Path(str(db_path) + suffix)
            if side.is_file():
                try:
                    side.unlink()
                except OSError:
                    pass
        if db_path.exists():
            try:
                db_path.unlink()
            except OSError:
                pass
        src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=5.0)
        dst_conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            src_conn.backup(dst_conn)
            live_check = dst_conn.execute("PRAGMA integrity_check").fetchone()
            if not live_check or str(live_check[0]).lower() != "ok":
                raise RuntimeError(f"Restored DB integrity_check failed: {live_check}")
        finally:
            dst_conn.close()
            src_conn.close()
        return {
            "ok": True,
            "verify_only": False,
            "backup_path": str(src),
            "db_path": str(db_path),
            "pre_restore_backup": pre_restore_bak,
            "sha256": actual_sha,
            "checksum_verified": checksum_verified,
            "integrity": "ok",
        }

    def restore_from(
        self,
        backup_path: str | Path,
        *,
        verify_only: bool = False,
        expected_sha256: str = "",
    ) -> dict[str, object]:
        return self.restore_db_file(
            self.db_path,
            backup_path,
            verify_only=verify_only,
            expected_sha256=expected_sha256,
        )
