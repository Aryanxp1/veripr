from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .models import ReviewRun


def _default_db_path() -> Path:
    base = Path.home() / ".veripr"
    base.mkdir(parents=True, exist_ok=True)
    return base / "veripr.db"


class VeriPRMemoryStore:
    """SQLite persistence for review runs and repo-specific human feedback memory."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS review_runs (
                    run_id TEXT PRIMARY KEY,
                    repo_path TEXT NOT NULL,
                    target_label TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    model TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS repo_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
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

    @staticmethod
    def fingerprint(path: str, title: str, existing_code: str) -> str:
        raw = f"{path}|{title.strip().lower()}|{existing_code.strip()}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:24]

    def save_run(self, run: ReviewRun) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO review_runs (run_id, repo_path, target_label, created_at, model, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run.run_id, run.repo_path, run.target_label, run.created_at, run.model, run.model_dump_json()),
            )

    def get_run(self, run_id: str) -> ReviewRun | None:
        with self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM review_runs WHERE run_id = ?", (run_id,)).fetchone()
        if not row:
            return None
        return ReviewRun.model_validate_json(row["payload_json"])

    def list_runs(self, limit: int = 25) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, repo_path, target_label, created_at, model, payload_json FROM review_runs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        out: list[dict[str, object]] = []
        for row in rows:
            data = json.loads(row["payload_json"])
            out.append(
                {
                    "run_id": row["run_id"],
                    "repo_path": row["repo_path"],
                    "target_label": row["target_label"],
                    "created_at": row["created_at"],
                    "model": row["model"],
                    "metrics": data.get("metrics", {}),
                }
            )
        return out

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
    ) -> None:
        fp = self.fingerprint(path, title, existing_code)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO repo_feedback (repo_path, fingerprint, decision, rule_matched, title, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (repo_path, fp, decision, rule_matched, title, reason, now),
            )

    def dismissed_fingerprints(self, repo_path: str) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT fingerprint FROM repo_feedback WHERE repo_path = ? AND decision = 'rejected'",
                (repo_path,),
            ).fetchall()
        return {row["fingerprint"] for row in rows}

    def recent_feedback_notes(self, repo_path: str, limit: int = 8) -> list[str]:
        with self._connect() as conn:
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
