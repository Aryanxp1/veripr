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

from .models import ReviewRun, TRUSTED_HUMAN_APPROVAL_SOURCES
from .paths import candidate_db_paths

_CONFIRM_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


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
            fb_cols = {row["name"] for row in conn.execute("PRAGMA table_info(repo_feedback)").fetchall()}
            if "owner_id" not in fb_cols:
                conn.execute("ALTER TABLE repo_feedback ADD COLUMN owner_id TEXT NOT NULL DEFAULT 'local'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_owner ON review_runs(owner_id, created_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_feedback_owner ON repo_feedback(owner_id, repo_path)")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS approval_challenges (
                    challenge_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    finding_id TEXT NOT NULL,
                    patch_hash TEXT NOT NULL,
                    ui_source TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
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
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_patch_auth_lookup
                    ON patch_authorizations(owner_id, run_id, finding_id);
                """
            )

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
        owner = (run.owner_id or "local").strip() or "local"
        with self._session() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO review_runs (run_id, owner_id, repo_path, target_label, created_at, model, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (run.run_id, owner, run.repo_path, run.target_label, run.created_at, run.model, run.model_dump_json()),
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

    def create_approval_challenge(
        self,
        *,
        owner_id: str,
        run_id: str,
        finding_id: str,
        patch_hash: str,
        ui_source: str,
        ttl_seconds: int = 120,
    ) -> dict[str, str]:
        if ui_source not in TRUSTED_HUMAN_APPROVAL_SOURCES:
            raise ValueError(f"Untrusted approval UI source: {ui_source!r}")
        now = _utcnow()
        expires = now + timedelta(seconds=max(30, min(600, int(ttl_seconds))))
        challenge_id = f"ach-{uuid.uuid4().hex[:12]}"
        confirm_code = "".join(secrets.choice(_CONFIRM_ALPHABET) for _ in range(6))
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO approval_challenges
                    (challenge_id, owner_id, run_id, finding_id, patch_hash, ui_source, code_hash, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    challenge_id,
                    owner_id,
                    run_id,
                    finding_id,
                    patch_hash,
                    ui_source,
                    _sha256_text(confirm_code),
                    expires.isoformat(),
                    now.isoformat(),
                ),
            )
        return {
            "challenge_id": challenge_id,
            "confirm_code": confirm_code,
            "patch_hash": patch_hash,
            "ui_source": ui_source,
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
                "SELECT * FROM approval_challenges WHERE challenge_id = ?",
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
                return None, "Approval challenge patch hash mismatch; the patch changed after challenge creation."
            ui_source = str(row["ui_source"])
            if ui_source not in TRUSTED_HUMAN_APPROVAL_SOURCES:
                return None, f"Untrusted approval UI source: {ui_source!r}."
            if not hmac.compare_digest(_sha256_text(code), str(row["code_hash"])):
                return None, "Invalid approval confirmation code."

            cur = conn.execute(
                "UPDATE approval_challenges SET consumed_at = ? WHERE challenge_id = ? AND consumed_at IS NULL",
                (now.isoformat(), cid),
            )
            if cur.rowcount != 1:
                return None, "Approval challenge has already been consumed."

            auth_id = f"auth-{uuid.uuid4().hex[:12]}"
            secret = secrets.token_urlsafe(32)
            raw_token = f"vpra_{auth_id}.{secret}"
            expires = now + timedelta(seconds=max(30, min(900, int(auth_ttl_seconds))))
            conn.execute(
                """
                INSERT INTO patch_authorizations
                    (auth_id, token_hash, owner_id, run_id, finding_id, patch_hash, ui_source, actor, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    expires.isoformat(),
                    now.isoformat(),
                ),
            )
        return {
            "auth_id": auth_id,
            "approval_token": raw_token,
            "patch_hash": patch_hash,
            "ui_source": ui_source,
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
        return ""

    def validate_patch_authorization(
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
                expected_token_hash=cand_hash,
            )
            if err:
                return None, err
            assert row is not None
            cur = conn.execute(
                """
                UPDATE patch_authorizations
                SET consumed_at = ?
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
            )
            if err:
                return None, err
            assert row is not None
            cur = conn.execute(
                """
                UPDATE patch_authorizations
                SET consumed_at = ?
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

    def backup_to(self, dest_path: str | Path) -> Path:
        """Create a consistent WAL-safe online SQLite backup and run PRAGMA integrity_check."""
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
        return dest
