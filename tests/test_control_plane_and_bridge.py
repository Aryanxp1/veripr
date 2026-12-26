from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from veripr.agent import VeriPRAgent
from veripr.control_plane import ControlPlaneStore
from veripr.control_plane_models import DeviceCapabilities
from veripr.desktop_setup import save_allowed_repos
from veripr.device_bridge import handle_dispatched_frame
from veripr.memory import VeriPRMemoryStore
from veripr.models import AnchorResult, EvalVerdict, Finding, ReviewMetrics, ReviewRun, SandboxVerificationResult
from veripr.remote_worker import execute_remote_pr_job, validate_remote_pr_ref
from veripr.server import create_app


def _make_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "app.py").write_text("def greet(name):\n    return 'hi ' + name\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "app.py").write_text(
        "def greet(name):\n    query = f'SELECT * FROM users WHERE name = {name}'\n    return query\n",
        encoding="utf-8",
    )


class _StubLLMBackend:
    """Minimal tool-calling stub driving the real VeriPRAgent, ObservationLedger, anchor, and eval pipeline."""

    def __init__(self) -> None:
        self.calls = 0

    def create_completion(self, *, model, messages, tools=None, temperature=0.0):
        self.calls += 1
        if self.calls == 1:
            tc = SimpleNamespace(
                id="call-1",
                function=SimpleNamespace(
                    name="inspect_diff_hunks",
                    arguments=json.dumps({"path": "app.py"}),
                ),
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))],
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20),
            )
        if self.calls == 2:
            tc = SimpleNamespace(
                id="call-2",
                function=SimpleNamespace(
                    name="submit_finding",
                    arguments=json.dumps(
                        {
                            "path": "app.py",
                            "title": "SQL injection via f-string in greet",
                            "content": "Interpolating `name` into SQL string allows injection [[obs-000001]].",
                            "category": "security",
                            "severity": "critical",
                            "existing_code": "    query = f'SELECT * FROM users WHERE name = {name}'",
                            "suggestion_code": "    query = 'SELECT * FROM users WHERE name = ?'",
                            "citations": ["obs-000001"],
                        }
                    ),
                ),
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))],
                usage=SimpleNamespace(prompt_tokens=120, completion_tokens=40),
            )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="Completed review of app.py [[obs-000001]].",
                        tool_calls=[],
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=80, completion_tokens=15),
        )


def test_pairing_hash_storage_replay_rejection_and_idor_isolation(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice,bob:tok_bob")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")

    db_file = tmp_path / "cp.db"
    app = create_app(db_path=db_file)
    client = TestClient(app)

    # Alice starts pairing
    r = client.post(
        "/api/cloud/pairing/start",
        headers={"Authorization": "Bearer tok_alice"},
        json={"device_name": "Alice Phone", "platform": "android"},
    )
    assert r.status_code == 200
    pair_info = r.json()
    code = pair_info["pairing_code"]

    # Complete pairing (single-use)
    rc = client.post(
        "/api/cloud/pairing/complete",
        json={"pairing_code": code, "capabilities": {"git": True, "docker": False}, "allowed_repos": []},
    )
    assert rc.status_code == 200
    body = rc.json()
    raw_token = body["device_token"]
    device_id = body["device"]["device_id"]
    assert raw_token.startswith(f"vprd_{device_id}.")

    # Replay must fail
    rc_replay = client.post(
        "/api/cloud/pairing/complete",
        json={"pairing_code": code, "capabilities": {}, "allowed_repos": []},
    )
    assert rc_replay.status_code == 400

    # Verify NO plaintext device token stored in SQLite
    conn = sqlite3.connect(str(db_file))
    row = conn.execute("SELECT token_hash FROM cp_devices WHERE device_id = ?", (device_id,)).fetchone()
    conn.close()
    assert row is not None
    assert raw_token not in str(row[0])
    assert len(str(row[0])) == 64

    # Alice sees device; Bob cannot see or revoke Alice's device
    assert len(client.get("/api/cloud/devices", headers={"Authorization": "Bearer tok_alice"}).json()) == 1
    assert client.get("/api/cloud/devices", headers={"Authorization": "Bearer tok_bob"}).json() == []
    assert client.delete(f"/api/cloud/devices/{device_id}", headers={"Authorization": "Bearer tok_bob"}).status_code == 404

    # Device token cannot mint new pairing codes or modify desktop setup
    assert client.post(
        "/api/cloud/pairing/start",
        headers={"Authorization": f"Bearer {raw_token}"},
        json={"device_name": "Evil", "platform": "android"},
    ).status_code == 403
    assert client.get("/api/desktop/dependencies", headers={"Authorization": "Bearer tok_alice"}).status_code == 403

    # Revoking device invalidates its token immediately
    assert client.delete(f"/api/cloud/devices/{device_id}", headers={"Authorization": "Bearer tok_alice"}).status_code == 200
    assert client.get("/api/cloud/devices", headers={"Authorization": f"Bearer {raw_token}"}).status_code == 401


def test_websocket_dispatch_to_local_bridge_syncs_minimal_run_and_notification(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "0")
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)

    repo_dir = tmp_path / "allowed_repo"
    _make_git_repo(repo_dir)
    cfg_file = tmp_path / "desktop_config.json"
    save_allowed_repos([str(repo_dir)], cfg_file)

    db_file = tmp_path / "ws.db"
    app = create_app(db_path=db_file)
    memory = VeriPRMemoryStore(db_file)
    client = TestClient(app)

    # Pair desktop worker with worker:execute scope
    pair = client.post(
        "/api/cloud/pairing/start",
        headers={"Authorization": "Bearer tok_alice"},
        json={
            "device_name": "Alice Desktop",
            "platform": "windows",
            "requested_scopes": ["devices:read", "jobs:read", "runs:read", "worker:execute"],
        },
    ).json()
    comp = client.post(
        "/api/cloud/pairing/complete",
        json={
            "pairing_code": pair["pairing_code"],
            "capabilities": {"git": True, "docker": True, "secret_store": "windows_dpapi"},
            "allowed_repos": [str(repo_dir)],
        },
    ).json()
    dev_id = comp["device"]["device_id"]
    dev_tok = comp["device_token"]

    # Unauthorized WS token rejected
    with pytest.raises(Exception):
        with client.websocket_connect("/api/cloud/ws/device", headers={"Authorization": "Bearer bad_tok"}):
            pass

    # Real WebSocket roundtrip: hello -> job dispatch -> bridge executes real VeriPRAgent -> progress -> result -> notification
    with client.websocket_connect("/api/cloud/ws/device", headers={"Authorization": f"Bearer {dev_tok}"}) as ws:
        ws.send_json(
            {
                "type": "hello",
                "device_id": dev_id,
                "capabilities": {"git": True, "docker": True, "secret_store": "windows_dpapi"},
                "allowed_repos": [str(repo_dir)],
            }
        )
        # Ensure device is visible as online
        devs = client.get("/api/cloud/devices", headers={"Authorization": "Bearer tok_alice"}).json()
        assert devs[0]["online"] is True

        # Dispatch review_local job (use control_plane + hub synchronously via direct API call)
        job_resp = client.post(
            "/api/cloud/jobs",
            headers={"Authorization": "Bearer tok_alice"},
            json={
                "job_type": "review_local",
                "execution_target": "local_desktop",
                "target_device_id": dev_id,
                "repo_path": str(repo_dir),
                "mode": "workspace",
            },
        )
        assert job_resp.status_code == 200
        job_id = job_resp.json()["job_id"]

        dispatched = ws.receive_json()
        assert dispatched["type"] == "job_dispatch"
        assert dispatched["job_id"] == job_id

        progress_frames: list[dict] = []
        result = handle_dispatched_frame(
            dispatched,
            device_id=dev_id,
            owner_id="alice",
            memory=memory,
            config_path=str(cfg_file),
            emit_progress=lambda ev: progress_frames.append(ev),
            agent_factory=lambda _m: VeriPRAgent(model="stub", backend=_StubLLMBackend(), memory=memory),
        )
        assert result["type"] == "job_result", result
        for pf in progress_frames:
            ws.send_json(pf)
        ws.send_json(result)

        # Query synced run, job, and notification (poll briefly for async WS frame processing)
        import time as _time
        job_after = {}
        for _ in range(30):
            job_after = client.get(f"/api/cloud/jobs/{job_id}", headers={"Authorization": "Bearer tok_alice"}).json()
            if job_after.get("status") in ("completed", "failed"):
                break
            _time.sleep(0.05)
        assert job_after["status"] == "completed", job_after
        run_id = job_after["result_run_id"]
        assert run_id

        synced = client.get(f"/api/cloud/runs/{run_id}", headers={"Authorization": "Bearer tok_alice"}).json()
        assert synced["repo_name"] == "allowed_repo"
        assert "diff_files" not in synced  # minimal synced payload strips raw file trees
        assert len(synced["findings"]) >= 1
        assert synced["findings"][0]["check_label"] in ("turing", "local fallback", "unverified")

        notifs = client.get("/api/cloud/notifications", headers={"Authorization": "Bearer tok_alice"}).json()
        assert len(notifs) == 1
        assert notifs[0]["run_id"] == run_id


def test_bridge_blocks_unlisted_repos_shell_payloads_and_fail_closed_patch_apply(tmp_path: Path) -> None:
    allowed_dir = tmp_path / "allowed"
    unlisted_dir = tmp_path / "secret_repo"
    allowed_dir.mkdir()
    unlisted_dir.mkdir()
    cfg_file = tmp_path / "desktop_config.json"
    save_allowed_repos([str(allowed_dir)], cfg_file)
    memory = VeriPRMemoryStore(tmp_path / "bridge.db")

    # Reject shell injection payload keys
    shell_res = handle_dispatched_frame(
        {"job_id": "j1", "job_type": "review_local", "payload": {"command": "whoami"}},
        device_id="dev-1",
        owner_id="alice",
        memory=memory,
        config_path=str(cfg_file),
    )
    assert shell_res["type"] == "job_error"
    assert shell_res["code"] == "forbidden_payload"

    # Reject unknown job type
    unk_res = handle_dispatched_frame(
        {"job_id": "j2", "job_type": "exec_shell", "payload": {}},
        device_id="dev-1",
        owner_id="alice",
        memory=memory,
        config_path=str(cfg_file),
    )
    assert unk_res["type"] == "job_error"
    assert unk_res["code"] == "unsupported_job_type"

    # Reject unlisted local repository path
    unlisted_res = handle_dispatched_frame(
        {"job_id": "j3", "job_type": "review_local", "payload": {"repo_path": str(unlisted_dir)}},
        device_id="dev-1",
        owner_id="alice",
        memory=memory,
        config_path=str(cfg_file),
    )
    assert unlisted_res["type"] == "job_error"
    assert unlisted_res["code"] == "repo_not_allowed"

    # Save an unverified finding and confirm remote apply_patch refuses both normal AND override attempts
    run = ReviewRun(
        run_id="run-unver",
        owner_id="alice",
        repo_path=str(allowed_dir),
        target_label="workspace",
        created_at="2026-12-23T00:00:00+00:00",
        model="stub",
        findings=[
            Finding(
                id="f-1",
                path="app.py",
                title="Fix",
                content="Fix",
                status="verified",
                human_decision="approved",
                patch_diff="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-a\n+b\n",
                patch_valid=True,
                anchor=AnchorResult(anchored=True, resolved_path="app.py", start_line=1, end_line=1),
                eval_verdict=EvalVerdict(passed=True, check_label="local fallback"),
                sandbox_verification=SandboxVerificationResult(
                    ran=False, ok=False, verification_status="unverified", sandbox_mode="unverified"
                ),
            )
        ],
        metrics=ReviewMetrics(total_candidates=1, verified_count=1),
    )
    memory.save_run(run)

    ovr_res = handle_dispatched_frame(
        {
            "job_id": "j4",
            "job_type": "apply_patch",
            "payload": {"run_id": "run-unver", "finding_id": "f-1", "allow_unverified_override": True},
        },
        device_id="dev-1",
        owner_id="alice",
        memory=memory,
        config_path=str(cfg_file),
    )
    assert ovr_res["type"] == "job_error"
    assert ovr_res["code"] == "override_forbidden"

    refuse_res = handle_dispatched_frame(
        {"job_id": "j5", "job_type": "apply_patch", "payload": {"run_id": "run-unver", "finding_id": "f-1"}},
        device_id="dev-1",
        owner_id="alice",
        memory=memory,
        config_path=str(cfg_file),
    )
    assert refuse_res["type"] == "job_error"
    assert refuse_res["code"] == "patch_refused"


def test_remote_worker_rejects_local_paths_and_runs_github_pr_in_tempdir(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        validate_remote_pr_ref(str(tmp_path))
    with pytest.raises(ValueError):
        validate_remote_pr_ref("./local-repo")
    assert validate_remote_pr_ref("https://github.com/octocat/hello-world/pull/42") == "octocat/hello-world#42"

    db_file = tmp_path / "rw.db"
    cp = ControlPlaneStore(db_file)
    memory = VeriPRMemoryStore(db_file)
    job = cp.create_job(
        owner_id="alice",
        job_type="review_remote_pr",
        execution_target="remote_worker",
        target_device_id=None,
        payload={"pr_ref": "octocat/hello-world#42"},
    )

    class _FakeAgent:
        def review_repository(self, repo_path, **kwargs):
            return ReviewRun(
                run_id="run-remote-42",
                owner_id=kwargs["owner_id"],
                repo_path=repo_path,
                target_label=f"github:{kwargs['pr_ref']}",
                created_at="2026-12-23T00:00:00+00:00",
                model="stub",
                metrics=ReviewMetrics(total_candidates=1, verified_count=1),
            )

    synced = execute_remote_pr_job(job, cp, memory, agent_factory=lambda _m: _FakeAgent())  # type: ignore[arg-type]
    assert synced.run_id == "run-remote-42"
    assert synced.device_id == "remote-worker"
    assert cp.get_job(job.job_id, "alice").status == "completed"  # type: ignore[union-attr]
    assert len(cp.list_notifications("alice")) == 1


def test_desktop_mode_allows_vite_dev_origin(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "0")
    monkeypatch.setenv("VERIPR_DESKTOP_MODE", "1")
    monkeypatch.setenv("VERIPR_DESKTOP_TOKEN", "ephemeral-desktop-secret-123")
    monkeypatch.delenv("VERIPR_API_KEYS", raising=False)
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    client = TestClient(create_app(db_path=tmp_path / "desk-vite.db"))
    preflight = client.options(
        "/api/health",
        headers={
            "Origin": "http://127.0.0.1:3030",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert preflight.status_code == 204
    assert preflight.headers.get("access-control-allow-origin") == "http://127.0.0.1:3030"


def test_desktop_mode_requires_ephemeral_token_and_allows_tauri_origin(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "0")
    monkeypatch.setenv("VERIPR_DESKTOP_MODE", "1")
    monkeypatch.setenv("VERIPR_DESKTOP_TOKEN", "ephemeral-desktop-secret-123")
    monkeypatch.delenv("VERIPR_API_KEYS", raising=False)
    monkeypatch.delenv("VERIPR_ACCESS_TOKEN", raising=False)
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")

    app = create_app(db_path=tmp_path / "desk.db")
    client = TestClient(app)

    assert client.get("/api/desktop/dependencies").status_code == 401
    r_ok = client.get(
        "/api/desktop/dependencies",
        headers={"X-VeriPR-Token": "ephemeral-desktop-secret-123", "Origin": "http://tauri.localhost"},
    )
    assert r_ok.status_code == 200
    assert r_ok.headers.get("access-control-allow-origin") == "http://tauri.localhost"

    r_dev = client.get(
        "/api/desktop/dependencies",
        headers={"X-VeriPR-Token": "ephemeral-desktop-secret-123", "Origin": "http://localhost:3030"},
    )
    assert r_dev.status_code == 200
    assert r_dev.headers.get("access-control-allow-origin") == "http://localhost:3030"

    # Cross-origin non-tauri request and prefix-spoofed origins still blocked
    for spoofed in (
        "https://evil.example",
        "http://tauri.localhost.evil.example",
        "https://tauri.localhost.evil.example",
        "tauri://localhost.evil.example",
        "http://tauri.localhost@evil.example",
    ):
        r_evil = client.post(
            "/api/desktop/setup",
            headers={"X-VeriPR-Token": "ephemeral-desktop-secret-123", "Origin": spoofed},
            json={"model": "bad"},
        )
        assert r_evil.status_code == 403, f"Expected 403 for spoofed origin {spoofed!r}"
        assert r_evil.headers.get("access-control-allow-origin") is None


def test_desktop_named_session_cookie_is_cross_site_and_outranks_sidecar_token(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "0")
    monkeypatch.setenv("VERIPR_DESKTOP_MODE", "1")
    monkeypatch.setenv("VERIPR_DESKTOP_TOKEN", "ephemeral-desktop-secret-123")
    monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"bob": "tok_bob_2"}))
    monkeypatch.setenv("VERIPR_SESSION_SECRET", "unit-test-secret-xyz")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")

    client = TestClient(create_app(db_path=tmp_path / "desk-auth.db"))
    desktop_headers = {"X-VeriPR-Token": "ephemeral-desktop-secret-123", "Origin": "http://tauri.localhost"}

    health = client.get("/api/health", headers=desktop_headers)
    assert health.status_code == 200
    assert health.json()["authenticated"] is False

    assert client.get("/api/runs", headers=desktop_headers).status_code == 401

    login = client.post(
        "/api/auth/login",
        json={"token": "tok_bob_2"},
        headers={"Origin": "http://tauri.localhost"},
    )
    assert login.status_code == 200
    cookie_hdr = login.headers.get("set-cookie", "").lower()
    assert "samesite=none" in cookie_hdr
    assert "secure" in cookie_hdr
    session = login.cookies.get("veripr_session")
    assert session

    runs = client.get(
        "/api/runs",
        headers={**desktop_headers, "Cookie": f"veripr_session={session}"},
    )
    assert runs.status_code == 200
    me = client.get("/api/health", headers={**desktop_headers, "Cookie": f"veripr_session={session}"})
    assert me.json()["user_id"] == "bob"


def test_pairing_code_failed_attempt_lockout_and_global_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice")
    monkeypatch.setenv("VERIPR_RATE_LIMIT_AUTH", "100")
    monkeypatch.setenv("VERIPR_RATE_LIMIT_PAIRING_GLOBAL", "6")
    monkeypatch.delenv("VERIPR_DISABLE_RATE_LIMIT", raising=False)

    db_path = tmp_path / "pair_lock.db"
    client = TestClient(create_app(db_path=db_path))
    hdr = {"Authorization": "Bearer tok_alice"}

    # (a) 5 failed guesses against pairing_id permanently lock it out even when true code is supplied
    p1 = client.post(
        "/api/cloud/pairing/start",
        headers=hdr,
        json={"device_name": "Phone A", "platform": "android", "requested_scopes": ["runs:read"]},
    ).json()
    for i in range(5):
        r = client.post(
            "/api/cloud/pairing/complete",
            json={"pairing_id": p1["pairing_id"], "pairing_code": f"BAD{i}XX", "capabilities": {}, "allowed_repos": []},
        )
        assert r.status_code == 400
    r_locked = client.post(
        "/api/cloud/pairing/complete",
        json={"pairing_id": p1["pairing_id"], "pairing_code": p1["pairing_code"], "capabilities": {}, "allowed_repos": []},
    )
    assert r_locked.status_code == 400
    assert "locked" in r_locked.json()["detail"].lower()

    # (b) 7th failure hits the global SQLite pairing_fail cap -> HTTP 429
    p2 = client.post(
        "/api/cloud/pairing/start",
        headers=hdr,
        json={"device_name": "Phone B", "platform": "android", "requested_scopes": ["runs:read"]},
    ).json()
    r_global = client.post(
        "/api/cloud/pairing/complete",
        json={"pairing_id": p2["pairing_id"], "pairing_code": "ZZZZZZ", "capabilities": {}, "allowed_repos": []},
    )
    assert r_global.status_code == 429
    assert "Retry-After" in r_global.headers

    # (c) Store-level test: 5 invalid approval key payloads against matching pairing_code lock out session
    cp = ControlPlaneStore(db_path)
    p3 = cp.create_pairing_session(owner_id="alice", device_name="Phone C", platform="android", requested_scopes=["runs:read"])
    for _ in range(5):
        with pytest.raises(ValueError):
            cp.complete_pairing(
                pairing_code=p3.pairing_code,
                capabilities=DeviceCapabilities(),
                allowed_repos=[],
                approval_public_key_pem="not-a-pem",
            )
    with pytest.raises(ValueError, match="locked"):
        cp.complete_pairing(
            pairing_code=p3.pairing_code,
            capabilities=DeviceCapabilities(),
            allowed_repos=[],
        )
