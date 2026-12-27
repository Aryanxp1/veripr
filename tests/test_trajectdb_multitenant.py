from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from veripr.memory import VeriPRMemoryStore
from veripr.models import Finding, ReviewMetrics, ReviewRun
from veripr.server import create_app
from veripr.trajectory import VeriPRTrajectLayer


def _seed_owner_run(store: VeriPRMemoryStore, run_id: str, owner_id: str, trace_id: str, repo_path: str) -> None:
    store.save_run(
        ReviewRun(
            run_id=run_id,
            owner_id=owner_id,
            repo_path=repo_path,
            target_label="workspace",
            created_at="2026-12-23T00:00:00Z",
            model="test-model",
            trace_id=trace_id,
            findings=[
                Finding(
                    id="f-001",
                    path="app.py",
                    title=f"Secret issue for {owner_id}",
                    content="Private code finding.",
                    status="verified",
                )
            ],
            metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
        )
    )


def test_trajectdb_sync_query_and_v1_are_admin_only_on_public_and_multitenant(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice", "bob": "tok_bob"}))
    monkeypatch.setenv("VERIPR_ACCESS_TOKEN", "tok_admin")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("TRAJECTDB_URL", "http://127.0.0.1:59992")

    db_path = tmp_path / "mt.db"
    store = VeriPRMemoryStore(db_path)
    _seed_owner_run(store, "run_alice", "alice", "a" * 32, str(tmp_path / "repo_a"))
    _seed_owner_run(store, "run_bob", "bob", "b" * 32, str(tmp_path / "repo_b"))

    client = TestClient(create_app(db_path=db_path))
    alice = {"Authorization": "Bearer tok_alice"}
    bob = {"Authorization": "Bearer tok_bob"}
    admin = {"Authorization": "Bearer tok_admin"}

    # Alice and Bob cannot sync, query SQL, start TrajectDB, or access /api/v1/* proxy
    for hdrs, other in ((alice, "b" * 32), (bob, "a" * 32)):
        assert client.post("/api/trajectdb/sync", headers=hdrs).status_code == 403
        assert client.post("/api/trajectdb/query", headers=hdrs, json={"sql": "SELECT COUNT(*) FROM spans"}).status_code == 403
        assert client.post("/api/trajectdb/start", headers=hdrs).status_code == 403
        assert client.get("/api/v1/stats", headers=hdrs).status_code == 403
        assert client.get(f"/api/v1/traces/{other}/timeline", headers=hdrs).status_code == 403
        assert client.post("/api/v1/query", headers=hdrs, json={"query": "SELECT 1"}).status_code == 403

    # Cross-user timeline and diff endpoints return 404 (no IDOR)
    assert client.get("/api/trajectories/run_bob/timeline", headers=alice).status_code == 404
    assert client.get("/api/trajectories/diff?base=run_alice&branch=run_bob", headers=alice).status_code == 404

    # Even in non-public multi-user mode, non-admins remain blocked on global TrajectDB endpoints
    monkeypatch.delenv("VERIPR_PUBLIC_DEPLOY", raising=False)
    assert client.post("/api/trajectdb/sync", headers=alice).status_code == 403
    assert client.post("/api/trajectdb/query", headers=alice, json={"sql": "SELECT 1"}).status_code == 403
    assert client.get(f"/api/v1/traces/{'b' * 32}/timeline", headers=alice).status_code == 403

    # Admin passes authorization gate (hits 503 offline because test URL is unreachable, not 401/403)
    sync_adm = client.post("/api/trajectdb/sync", headers=admin)
    assert sync_adm.status_code == 503
    query_adm = client.post("/api/trajectdb/query", headers=admin, json={"sql": "SELECT COUNT(*) FROM spans"})
    assert query_adm.status_code == 503
    v1_adm = client.get("/api/v1/stats", headers=admin)
    assert v1_adm.status_code == 503


def test_sync_all_runs_respects_owner_id_filter(tmp_path: Path) -> None:
    db_path = tmp_path / "sync_scope.db"
    store = VeriPRMemoryStore(db_path)
    _seed_owner_run(store, "run_alice", "alice", "a" * 32, str(tmp_path / "repo_a"))
    _seed_owner_run(store, "run_bob", "bob", "b" * 32, str(tmp_path / "repo_b"))

    recorded: list[str] = []
    layer = VeriPRTrajectLayer(url="http://127.0.0.1:59992", timeout=0.2)
    layer.record_run = lambda run: (recorded.append(f"{run.owner_id}:{run.run_id}") or True, "")  # type: ignore[method-assign]

    res = layer.sync_all_runs(store, owner_id="alice")
    assert res["total"] == 1
    assert res["synced"] == 1
    assert recorded == ["alice:run_alice"]
