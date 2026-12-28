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


def test_owner_query_routes_require_exclusive_trace_scope(tmp_path: Path, monkeypatch) -> None:
    from veripr.trajectory import VeriPRTrajectLayer, preset_sql_queries

    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice", "bob": "tok_bob"}))
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    db = tmp_path / "scope.db"
    store = VeriPRMemoryStore(db)
    own, other, shared, branch, unknown = (c * 32 for c in "abcde")
    for name, owner, tid in (
        ("a", "alice", own), ("b", "bob", other), ("c", "alice", shared),
        ("c2", "bob", shared), ("d", "alice", branch),
    ):
        _seed_owner_run(store, name, owner, tid, str(tmp_path))

    assert {r["trace_id"] for r in store.recent_owned_traces("alice")} == {own, branch}
    executed = []

    def query(self, sql):
        executed.append(sql)
        return {"rows": [{"name": "example"}]}

    monkeypatch.setattr(VeriPRTrajectLayer, "query_sql", query)
    client = TestClient(create_app(db_path=db))
    client.headers["Authorization"] = "Bearer tok_alice"
    for endpoint, key in (("/api/trajectdb/query", "sql"), ("/api/v1/query", "query")):
        valid = [
            f"SELECT name, status FROM spans WHERE trace_id='{own.upper()}' ORDER BY step_index LIMIT 12",
            f"SELECT COUNT(*) FROM scores WHERE trace_id = '{own}'",
            *(p["sql"] for p in preset_sql_queries(own, branch)[:6]),
        ]
        for sql in valid:
            result = client.post(endpoint, json={key: sql})
            assert result.status_code == 200, sql
            assert own in executed[-1]
        executed.clear()
        for tid in (shared, unknown, other):
            for sql in (
                f"SELECT * FROM scores WHERE trace_id = '{tid}'",
                f"SHOW TREE '{tid}'",
                f"DIFF TRAJECTORIES '{own}' VS '{tid}'",
                f"DIFF TRAJECTORIES '{tid}' VS '{own}'",
            ):
                assert client.post(endpoint, json={key: sql}).status_code == 403
        for sql in (
            "SELECT * FROM spans",
            f"SELECT * FROM traces WHERE trace_id = '{own}'",
            f"SELECT * FROM spans WHERE trace_id = '{own}' OR status = 'OK'",
            f"SELECT (SELECT COUNT(*) FROM scores) FROM spans WHERE trace_id = '{own}'",
            f"SELECT name FROM spans WHERE trace_id = '{own}' UNION SELECT name FROM scores",
            f"SHOW TIMELINE '{own}'; SHOW TREE '{other}'",
        ):
            assert client.post(endpoint, json={key: sql}).status_code == 403
        assert not executed
    assert client.post("/api/v1/query", json={"sql": valid[0], "query": valid[1]}).status_code == 403
    for run, status in (("b", 404), ("c", 403)):
        path = f"/api/trajectories/{run}"
        for leaf in ("timeline", "cache"):
            assert client.get(f"{path}/{leaf}").status_code == status
        assert client.get(f"/api/trajectories/diff?base=a&branch={run}").status_code == status
        assert client.post(f"{path}/preset", json={"preset_id": "show_tree"}).status_code == status
        for leaf in ("branch", "branch/stream"):
            assert client.post(f"{path}/{leaf}", json={}).status_code == status
    assert not executed
