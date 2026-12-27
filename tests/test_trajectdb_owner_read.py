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
