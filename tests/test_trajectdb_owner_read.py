from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from veripr.memory import VeriPRMemoryStore
from veripr.server import create_app

from test_trajectdb_multitenant import _seed_owner_run


def test_user_can_read_only_own_trace(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice", "bob": "tok_bob"}))
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("TRAJECTDB_URL", "http://127.0.0.1:59992")

    db_path = tmp_path / "own.db"
    store = VeriPRMemoryStore(db_path)
    _seed_owner_run(store, "run_alice", "alice", "a" * 32, str(tmp_path / "a"))
    _seed_owner_run(store, "run_bob", "bob", "b" * 32, str(tmp_path / "b"))
    # Same trace id used by two owners: nobody non-admin may read it
    _seed_owner_run(store, "run_a2", "alice", "c" * 32, str(tmp_path / "a"))
    _seed_owner_run(store, "run_b2", "bob", "c" * 32, str(tmp_path / "b"))

    client = TestClient(create_app(db_path=db_path))
    alice = {"Authorization": "Bearer tok_alice"}

    def get(trace: str, leaf: str = "timeline") -> int:
        return client.get(f"/api/v1/traces/{trace}/{leaf}", headers=alice).status_code

    assert get("a" * 32) != 403  # allowed (TrajectDB is offline in tests)
    assert get("a" * 32, "tree") != 403
    assert get("b" * 32) == 403
    assert get("c" * 32) == 403
    assert get("d" * 32) == 403
    assert get("a" * 32, "cache") == 403


def test_owns_trace_uses_indexed_trace_id_column(tmp_path: Path) -> None:
    db_path = tmp_path / "indexed.db"
    store = VeriPRMemoryStore(db_path)
    _seed_owner_run(store, "run_alice", "alice", "a" * 32, str(tmp_path / "a"))
    _seed_owner_run(store, "run_bob", "bob", "b" * 32, str(tmp_path / "b"))
    _seed_owner_run(store, "run_a2", "alice", "c" * 32, str(tmp_path / "a"))
    _seed_owner_run(store, "run_b2", "bob", "c" * 32, str(tmp_path / "b"))

    with store._session() as conn:
        plan_rows = conn.execute(
            "EXPLAIN QUERY PLAN SELECT DISTINCT owner_id FROM review_runs WHERE trace_id = ?",
            ("a" * 32,),
        ).fetchall()
    plan_text = " ".join(str(r["detail"]) for r in plan_rows)
    assert "idx_runs_trace_id" in plan_text

    assert store.owns_trace("a" * 32, "alice") is True
    assert store.owns_trace("A" * 32, "alice") is True
    assert store.owns_trace("b" * 32, "alice") is False
    assert store.owns_trace("c" * 32, "alice") is False
    assert store.owns_trace("d" * 32, "alice") is False
    assert store.owns_trace("", "alice") is False


def test_owns_trace_backfills_legacy_rows_without_trace_id_column(tmp_path: Path) -> None:
    import sqlite3

    db_path = tmp_path / "legacy.db"
    tid = "e" * 32
    payload = json.dumps(
        {
            "run_id": "run_legacy",
            "owner_id": "alice",
            "trace_id": tid,
            "repo_path": str(tmp_path / "legacy"),
            "target_label": "workspace",
            "created_at": "2026-12-27T00:00:00Z",
            "model": "test-model",
        }
    )
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE review_runs (
            run_id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL DEFAULT 'local',
            repo_path TEXT NOT NULL,
            target_label TEXT NOT NULL,
            created_at TEXT NOT NULL,
            model TEXT NOT NULL,
            payload_json TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO review_runs (run_id, owner_id, repo_path, target_label, created_at, model, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("run_legacy", "alice", str(tmp_path / "legacy"), "workspace", "2026-12-27T00:00:00Z", "test-model", payload),
    )
    conn.commit()
    conn.close()

    store = VeriPRMemoryStore(db_path)
    with store._session() as conn:
        row = conn.execute("SELECT trace_id FROM review_runs WHERE run_id = 'run_legacy'").fetchone()
    assert row is not None and row["trace_id"] == tid
    assert store.owns_trace(tid, "alice") is True
    assert store.owns_trace(tid, "bob") is False
