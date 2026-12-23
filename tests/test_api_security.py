from __future__ import annotations

import json
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from veripr.memory import VeriPRMemoryStore
from veripr.models import Finding, ReviewMetrics, ReviewRun
from veripr.security import SESSION_COOKIE_NAME, create_session_token, verify_session_token
from veripr.server import create_app


def _seed_run(store: VeriPRMemoryStore, run_id: str, owner_id: str, repo_path: str) -> None:
    store.save_run(
        ReviewRun(
            run_id=run_id,
            owner_id=owner_id,
            repo_path=repo_path,
            target_label="workspace",
            created_at="2026-12-23T00:00:00Z",
            model="test-model",
            findings=[
                Finding(
                    id="f-001",
                    path="app.py",
                    title="Test issue",
                    content="Issue owned by " + owner_id,
                    status="verified",
                )
            ],
            metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
        )
    )


def test_public_deploy_locks_down_by_default_and_blocks_host_mutations(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    monkeypatch.delenv("VERIPR_API_KEYS", raising=False)
    monkeypatch.delenv("VERIPR_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("VERIPR_PUBLIC_ALLOW_HOST_MUTATIONS", raising=False)
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")

    db_path = tmp_path / "pub.db"
    client = TestClient(create_app(db_path=db_path))

    # Minimal public allowlist stays reachable
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["public_deploy"] is True
    assert health.json()["auth_required"] is True
    assert health.json()["authenticated"] is False
    assert health.json()["host_mutations_disabled"] is True

    # Swagger docs disabled on public deploy
    assert client.app.docs_url is None  # type: ignore[union-attr]
    assert client.get("/api/docs").status_code in {401, 404}

    # Protected routes fail closed (401) when no tokens configured on public deploy
    for method, url in [
        ("GET", "/api/runs"),
        ("GET", "/api/repos"),
        ("GET", "/api/rules"),
        ("GET", "/api/memory/feedback"),
        ("POST", "/api/trajectdb/start"),
        ("POST", "/api/benchmark/e2e/run"),
    ]:
        resp = client.request(method, url)
        assert resp.status_code == 401, f"Expected 401 for {method} {url}, got {resp.status_code}"

    # Even with a valid admin token, public deploys block host mutations
    monkeypatch.setenv("VERIPR_ACCESS_TOKEN", "adm_secret_123")
    headers = {"Authorization": "Bearer adm_secret_123"}
    assert client.post("/api/trajectdb/start", headers=headers).status_code == 403
    assert client.post("/api/benchmark/e2e/run", headers=headers).status_code == 403
    assert client.post("/api/runs/nope/findings/f-001/apply", headers=headers).status_code == 403
    assert client.post("/api/runs/nope/post-github", json={"pr_ref": "a/b#1"}, headers=headers).status_code == 403


def test_multi_user_auth_cookie_and_idor_isolation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("VERIPR_PUBLIC_DEPLOY", raising=False)
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice_1", "bob": "tok_bob_2"}))
    monkeypatch.setenv("VERIPR_SESSION_SECRET", "unit-test-secret-xyz")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")

    db_path = tmp_path / "multi.db"
    store = VeriPRMemoryStore(db_path)
    _seed_run(store, "run_alice", "alice", str(tmp_path / "repo_a"))
    _seed_run(store, "run_bob", "bob", str(tmp_path / "repo_b"))

    client = TestClient(create_app(db_path=db_path))

    # Unauthenticated requests rejected
    assert client.get("/api/runs").status_code == 401
    assert client.get("/api/runs/run_alice").status_code == 401

    # Invalid token rejected
    assert client.post("/api/auth/login", json={"token": "wrong"}).status_code == 401

    # Alice sees only Alice's run
    alice_headers = {"Authorization": "Bearer tok_alice_1"}
    r_alice = client.get("/api/runs", headers=alice_headers)
    assert r_alice.status_code == 200
    assert [r["run_id"] for r in r_alice.json()] == ["run_alice"]

    # Alice cannot read, export, compare, decide, or apply Bob's run (IDOR blocked with 404)
    assert client.get("/api/runs/run_bob", headers=alice_headers).status_code == 404
    assert client.get("/api/runs/run_bob/export", headers=alice_headers).status_code == 404
    assert client.get("/api/runs/run_bob/export.sarif", headers=alice_headers).status_code == 404
    assert client.get("/api/runs/run_bob/findings/f-001/line-diff", headers=alice_headers).status_code == 404
    assert client.get("/api/trajectories/run_bob/timeline", headers=alice_headers).status_code == 404
    assert client.get("/api/compare?before=run_alice&after=run_bob", headers=alice_headers).status_code == 404
    assert client.post("/api/runs/run_bob/findings/f-001/decision", json={"decision": "approved"}, headers=alice_headers).status_code == 404

    # Bob signs in with HttpOnly cookie session
    login = client.post("/api/auth/login", json={"token": "tok_bob_2"})
    assert login.status_code == 200
    assert login.json()["user_id"] == "bob"
    assert SESSION_COOKIE_NAME in login.cookies
    set_cookie_hdr = login.headers.get("set-cookie", "").lower()
    assert "httponly" in set_cookie_hdr

    r_bob = client.get("/api/runs")
    assert r_bob.status_code == 200
    assert [r["run_id"] for r in r_bob.json()] == ["run_bob"]

    # Tampered cookie fails verification
    bad_tok = create_session_token("bob")[:-2] + "00"
    assert verify_session_token(bad_tok) is None

    # Feedback isolation: Alice dismissing a finding does not affect Bob's feedback list
    assert client.post(
        "/api/runs/run_alice/findings/f-001/decision",
        json={"decision": "rejected", "reason": "alice only"},
        headers=alice_headers,
    ).status_code == 200
    bob_fb = client.get("/api/memory/feedback")
    assert bob_fb.status_code == 200
    assert bob_fb.json()["count"] == 0

    # Logout clears cookie
    client.post("/api/auth/logout")
    assert client.get("/api/runs").status_code == 401


def test_rate_limiting_returns_429_with_retry_after(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("VERIPR_DISABLE_RATE_LIMIT", raising=False)
    monkeypatch.delenv("VERIPR_API_KEYS", raising=False)
    monkeypatch.delenv("VERIPR_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("VERIPR_PUBLIC_DEPLOY", raising=False)
    monkeypatch.setenv("VERIPR_RATE_LIMIT_READ", "3")

    client = TestClient(create_app(db_path=tmp_path / "rl.db"))
    assert client.get("/api/runs").status_code == 200
    assert client.get("/api/runs").status_code == 200
    assert client.get("/api/runs").status_code == 200
    blocked = client.get("/api/runs")
    assert blocked.status_code == 429
    assert int(blocked.headers.get("retry-after", "0")) >= 1
    assert blocked.headers.get("x-ratelimit-limit") == "3"
    assert blocked.headers.get("x-ratelimit-remaining") == "0"
