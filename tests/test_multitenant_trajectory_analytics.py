from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from veripr.memory import VeriPRMemoryStore
from veripr.models import Finding, ReviewMetrics, ReviewRun, TrajectoryStepCheckpoint
from veripr.server import create_app
from veripr.trajectory import VeriPRTrajectLayer, canonical_trace_id


def _seed_run(store: VeriPRMemoryStore, run_id: str, owner_id: str, trace_id: str, repo_path: str) -> ReviewRun:
    run = ReviewRun(
        run_id=run_id,
        owner_id=owner_id,
        repo_path=repo_path,
        target_label="workspace",
        created_at="2026-12-27T00:00:00Z",
        model="gemini-3.5-flash-lite",
        trace_id=trace_id,
        findings=[
            Finding(
                id="f-001",
                path="app.py",
                title=f"Issue for {owner_id}",
                content="Details.",
                status="verified",
            )
        ],
        checkpoints=[
            TrajectoryStepCheckpoint(
                step_index=1,
                kind="LLM",
                name="llm.agent_round",
                label="Round 1",
                tokens=1050,
                attributes={
                    "round": 1,
                    "prompt_tokens": 1000,
                    "completion_tokens": 50,
                    "cached_tokens": 0,
                    "prefix_preserved": True,
                    "prefix_hash": "abcd1234abcd1234",
                },
            ),
            TrajectoryStepCheckpoint(
                step_index=2,
                kind="LLM",
                name="llm.agent_round",
                label="Round 2",
                tokens=1540,
                attributes={
                    "round": 2,
                    "prompt_tokens": 1500,
                    "completion_tokens": 40,
                    "cached_tokens": 1000,
                    "prefix_preserved": True,
                    "prefix_hash": "efef5678efef5678",
                },
            ),
        ],
        metrics=ReviewMetrics(
            files_changed=1,
            total_candidates=1,
            verified_count=1,
            prompt_tokens=2500,
            completion_tokens=90,
            cached_prompt_tokens=1000,
            cache_prefix_breaks=0,
            prompt_cache_hit_ratio=0.4,
            total_tokens=2590,
        ),
    )
    store.save_run(run)
    return run


def test_owner_scoped_cache_analysis_and_span_owner_tag(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice", "bob": "tok_bob"}))
    monkeypatch.setenv("VERIPR_ACCESS_TOKEN", "tok_admin")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("TRAJECTDB_URL", "http://127.0.0.1:59993")

    db_path = tmp_path / "cache_mt.db"
    store = VeriPRMemoryStore(db_path)
    alice_run = _seed_run(store, "run_alice", "alice", "a" * 32, str(tmp_path / "repo_a"))
    _seed_run(store, "run_bob", "bob", "b" * 32, str(tmp_path / "repo_b"))

    spans, _ = VeriPRTrajectLayer().build_run_spans_and_scores(alice_run)
    assert spans[0]["attributes"]["owner_id"] == "alice"
    assert all(s["attributes"].get("owner_id") == "alice" for s in spans if s["kind"] in ("LLM", "GUARDRAIL"))

    client = TestClient(create_app(db_path=db_path))
    alice = {"Authorization": "Bearer tok_alice"}

    # Alice gets her own cache analytics even when TrajectDB is offline
    res_ok = client.get("/api/trajectories/run_alice/cache", headers=alice)
    assert res_ok.status_code == 200
    data = res_ok.json()
    assert data["owner_id"] == "alice"
    assert data["trace_id"] == "a" * 32
    assert data["prompt_tokens"] == 2500
    assert data["cached_prompt_tokens"] == 1000
    assert data["cache_prefix_breaks"] == 0
    assert data["prompt_cache_hit_ratio"] == 0.4
    assert len(data["turns"]) == 2
    assert data["turns"][1]["cached_tokens"] == 1000
    assert data["trajectdb_reachable"] is False

    # Cross-owner cache access is 404 (no IDOR)
    assert client.get("/api/trajectories/run_bob/cache", headers=alice).status_code == 404


def test_owner_scoped_preset_queries_pin_trace_and_block_global_and_injection(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice", "bob": "tok_bob"}))
    monkeypatch.setenv("VERIPR_ACCESS_TOKEN", "tok_admin")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    monkeypatch.setenv("TRAJECTDB_URL", "http://127.0.0.1:59993")

    db_path = tmp_path / "preset_mt.db"
    store = VeriPRMemoryStore(db_path)
    alice_run = _seed_run(store, "run_alice", "alice", "a" * 32, str(tmp_path / "repo_a"))
    _seed_run(store, "run_bob", "bob", "b" * 32, str(tmp_path / "repo_b"))
    alice_tid = canonical_trace_id(alice_run.trace_id, alice_run.run_id)

    client = TestClient(create_app(db_path=db_path))
    alice = {"Authorization": "Bearer tok_alice"}

    # Cross-tenant preset request denied with 404
    assert client.post("/api/trajectories/run_bob/preset", headers=alice, json={"preset_id": "trace_spans"}).status_code == 404

    # Global / unowned / injected presets rejected with 400
    for bad_preset in ("recent_runs", "model_summary", "eval_failures", "trace_spans; DROP TABLE spans", ""):
        res_bad = client.post("/api/trajectories/run_alice/preset", headers=alice, json={"preset_id": bad_preset})
        assert res_bad.status_code in (400, 422), f"Expected 400/422 for {bad_preset!r}, got {res_bad.status_code}"

    # Valid owner-scoped presets pin SQL strictly to Alice's canonical trace_id
    executed_sql: list[str] = []

    def _fake_query(self, sql: str):
        executed_sql.append(sql)
        return {"rows": [], "columns": []}

    with patch.object(VeriPRTrajectLayer, "query_sql", _fake_query):
        r_cache = client.post("/api/trajectories/run_alice/preset", headers=alice, json={"preset_id": "analyze_cache"})
        assert r_cache.status_code == 200
        assert r_cache.json()["trace_id"] == alice_tid
        assert alice_tid in executed_sql[-1]
        assert "b" * 32 not in executed_sql[-1]

        r_spans = client.post("/api/trajectories/run_alice/preset", headers=alice, json={"preset_id": "trace_spans"})
        assert r_spans.status_code == 200
        assert alice_tid in executed_sql[-1]
        assert "b" * 32 not in executed_sql[-1]

    # When TrajectDB is offline, returns 503 (not 403/500)
    r_offline = client.post("/api/trajectories/run_alice/preset", headers=alice, json={"preset_id": "trace_spans"})
    assert r_offline.status_code == 503

    # Global TrajectDB endpoints remain strictly admin-only (403)
    assert client.post("/api/trajectdb/query", headers=alice, json={"sql": "SELECT 1"}).status_code == 403
    assert client.post("/api/trajectdb/sync", headers=alice).status_code == 403
    assert client.get("/api/v1/stats", headers=alice).status_code == 403
