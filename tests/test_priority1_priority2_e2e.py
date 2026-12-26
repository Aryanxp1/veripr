from __future__ import annotations

import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from veripr.agent import VeriPRAgent
from veripr.control_plane import ControlPlaneStore
from veripr.control_plane_models import DeviceCapabilities, SyncedFindingSummary, SyncedRunPayload
from veripr.desktop_setup import save_allowed_repos
from veripr.device_bridge import handle_dispatched_frame
from veripr.github_bridge import apply_approved_patch
from veripr.mcp_server import McpServer
from veripr.memory import VeriPRMemoryStore
from veripr.models import (
    AnchorResult,
    EvalVerdict,
    Finding,
    ObservationRecord,
    ReviewMetrics,
    ReviewRun,
    SandboxVerificationResult,
)
from veripr.server import create_app


def _make_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@veripr.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "VeriPR"], cwd=repo_dir, check=True)
    (repo_dir / "app.py").write_text("def greet(name):\n    return 'hi ' + name\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "app.py").write_text(
        "def greet(name):\n    query = f'SELECT * FROM users WHERE name = {name}'\n    return query\n",
        encoding="utf-8",
    )


class _StubReviewBackend:
    def __init__(self) -> None:
        self.calls = 0

    def create_completion(self, *, model, messages, tools=None, temperature=0.0):
        self.calls += 1
        if self.calls == 1:
            tc = SimpleNamespace(
                id="call-1",
                function=SimpleNamespace(name="inspect_diff_hunks", arguments=json.dumps({"path": "app.py"})),
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))],
                usage=SimpleNamespace(prompt_tokens=90, completion_tokens=15),
            )
        if self.calls == 2:
            tc = SimpleNamespace(
                id="call-2",
                function=SimpleNamespace(
                    name="submit_finding",
                    arguments=json.dumps(
                        {
                            "path": "app.py",
                            "title": "SQL injection via f-string",
                            "content": "Interpolating `name` directly into SQL [[obs-000001]].",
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
                usage=SimpleNamespace(prompt_tokens=110, completion_tokens=30),
            )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Done [[obs-000001]].", tool_calls=[]))],
            usage=SimpleNamespace(prompt_tokens=60, completion_tokens=10),
        )


def _pair_device(
    client: TestClient,
    user_token: str,
    name: str,
    platform: str,
    scopes: list[str],
    allowed_repos: list[str] | None = None,
    *,
    approval_public_key_pem: str = "",
    approval_require_biometric: bool = False,
) -> tuple[str, str]:
    start = client.post(
        "/api/cloud/pairing/start",
        headers={"Authorization": f"Bearer {user_token}"},
        json={"device_name": name, "platform": platform, "requested_scopes": scopes},
    )
    assert start.status_code == 200
    done = client.post(
        "/api/cloud/pairing/complete",
        json={
            "pairing_code": start.json()["pairing_code"],
            "capabilities": {"git": platform == "windows", "docker": False},
            "allowed_repos": allowed_repos or [],
            "approval_public_key_pem": approval_public_key_pem,
            "approval_require_biometric": approval_require_biometric,
        },
    )
    assert done.status_code == 200
    body = done.json()
    return body["device"]["device_id"], body["device_token"]


def _synced_run(run_id: str, owner_id: str, device_id: str, *, decision: str = "pending", sb_ok: bool = False, sb_mode: str = "unverified", sb_status: str = "unverified") -> SyncedRunPayload:
    return SyncedRunPayload(
        run_id=run_id,
        owner_id=owner_id,
        device_id=device_id,
        repo_name="repo",
        target_label="workspace",
        created_at="2026-12-26T00:00:00+00:00",
        model="stub",
        verified_count=1,
        quarantined_count=0,
        findings=[
            SyncedFindingSummary(
                id="f-1",
                path="app.py",
                title="SQLi",
                content="Fix query",
                status="verified",
                check_label="local fallback",
                human_decision=decision,  # type: ignore[arg-type]
                patch_valid=True,
                sandbox_ran=sb_ok,
                sandbox_ok=sb_ok,
                sandbox_mode=sb_mode,
                sandbox_status=sb_status,  # type: ignore[arg-type]
            )
        ],
    )


def test_ws_scope_enforcement_and_revocation_disconnects_all_sockets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    db = tmp_path / "ws_scope.db"
    with TestClient(create_app(db_path=db)) as client:
        runs_only_id, runs_only_tok = _pair_device(client, "tok_alice", "ReadOnlyPhone", "android", ["runs:read"])
        full_id, full_tok = _pair_device(client, "tok_alice", "FullPhone", "android", ["runs:read", "jobs:read", "notifications:read", "devices:read"])
        worker_id, worker_tok = _pair_device(client, "tok_alice", "Desktop", "windows", ["worker:execute", "jobs:read"])

        # Device with no client read scope is rejected with 4403
        no_scope_id, no_scope_tok = _pair_device(client, "tok_alice", "NoScope", "android", ["worker:execute"])
        assert no_scope_id
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/api/cloud/ws/client", headers={"Authorization": f"Bearer {no_scope_tok}"}):
                pass

        with (
            client.websocket_connect("/api/cloud/ws/client", headers={"Authorization": f"Bearer {runs_only_tok}"}) as ws_ro,
            client.websocket_connect("/api/cloud/ws/client", headers={"Authorization": f"Bearer {full_tok}"}) as ws_full,
            client.websocket_connect("/api/cloud/ws/device", headers={"Authorization": f"Bearer {worker_tok}"}) as ws_dev,
        ):
            # Create a job -> full_phone receives job_update; runs_only phone MUST NOT receive it
            j_resp = client.post(
                "/api/cloud/jobs",
                headers={"Authorization": "Bearer tok_alice"},
                json={"job_type": "review_local", "execution_target": "local_desktop", "target_device_id": worker_id, "repo_path": str(tmp_path)},
            )
            assert j_resp.status_code == 200
            disp = ws_dev.receive_json()
            assert disp["type"] == "job_dispatch"

            ev_full = ws_full.receive_json()
            assert ev_full["type"] == "job_update"

            # Complete with synced run -> runs_only phone receives ONLY run_update (skipping job_update & notification)
            sr = _synced_run("run_ws_1", "alice", worker_id)
            ws_dev.send_json({
                "type": "job_result",
                "job_id": disp["job_id"],
                "job_type": "review_local",
                "attempt": disp["attempt"],
                "dispatch_token": disp["dispatch_token"],
                "ok": True,
                "message": "done",
                "synced_run": sr.model_dump(),
            })
            ro_ev = ws_ro.receive_json()
            assert ro_ev["type"] == "run_update"
            assert ro_ev["run"]["run_id"] == "run_ws_1"

            # Revoking FullPhone disconnects its client socket (drain any queued broadcast frames first)
            rev = client.delete(f"/api/cloud/devices/{full_id}", headers={"Authorization": "Bearer tok_alice"})
            assert rev.status_code == 200
            with pytest.raises(WebSocketDisconnect):
                for _ in range(10):
                    ws_full.receive_json()

            # Revoking Desktop fails any pending queued jobs targeting that device
            j2 = client.post(
                "/api/cloud/jobs",
                headers={"Authorization": "Bearer tok_alice"},
                json={"job_type": "review_local", "execution_target": "local_desktop", "target_device_id": worker_id, "repo_path": str(tmp_path)},
            )
            assert j2.status_code == 200
            rev_w = client.delete(f"/api/cloud/devices/{worker_id}", headers={"Authorization": "Bearer tok_alice"})
            assert rev_w.status_code == 200
            assert rev_w.json()["failed_jobs"] >= 1
            j2_after = client.get(f"/api/cloud/jobs/{j2.json()['job_id']}", headers={"Authorization": "Bearer tok_alice"}).json()
            assert j2_after["status"] == "failed"


def test_job_binding_spoof_duplicate_and_provenance_guards(tmp_path: Path) -> None:
    db = tmp_path / "bind.db"
    cp = ControlPlaneStore(db)
    j = cp.create_job(
        owner_id="alice",
        job_type="apply_patch",
        execution_target="local_desktop",
        target_device_id="dev-A",
        payload={"run_id": "run-1", "finding_id": "f-1"},
    )
    dj, dtok = cp.mark_job_dispatched(j.job_id, "alice", "dev-A")
    assert dj is not None and dtok

    # Wrong device
    _, err = cp.validate_and_record_device_progress(j.job_id, "alice", "dev-B", job_type="apply_patch", attempt=1, dispatch_token=dtok, message="spoof")
    assert err and "not assigned" in err.lower()
    # Wrong job_type
    _, err = cp.validate_and_record_device_progress(j.job_id, "alice", "dev-A", job_type="review_local", attempt=1, dispatch_token=dtok, message="spoof")
    assert err and "type mismatch" in err.lower()
    # Wrong dispatch_token
    _, err = cp.validate_and_record_device_progress(j.job_id, "alice", "dev-A", job_type="apply_patch", attempt=1, dispatch_token="bad", message="spoof")
    assert err and "dispatch_token" in err.lower()

    # Forged apply_patch claiming ok=True without Docker-verified proof is rejected
    bad_run = _synced_run("run-1", "alice", "dev-A", decision="applied", sb_ok=False, sb_mode="unverified", sb_status="unverified")
    _, _, err = cp.validate_and_complete_device_job(j.job_id, "alice", "dev-A", ok=True, job_type="apply_patch", attempt=1, dispatch_token=dtok, synced_run=bad_run)
    assert err and "proof check" in err.lower()

    # Mismatched run_id rejected
    wrong_run = _synced_run("run-WRONG", "alice", "dev-A", decision="applied", sb_ok=True, sb_mode="docker", sb_status="verified")
    _, _, err = cp.validate_and_complete_device_job(j.job_id, "alice", "dev-A", ok=True, job_type="apply_patch", attempt=1, dispatch_token=dtok, synced_run=wrong_run)
    assert err and "run_id mismatch" in err.lower()

    # Legitimate proof succeeds once
    good_run = _synced_run("run-1", "alice", "dev-A", decision="applied", sb_ok=True, sb_mode="docker", sb_status="verified")
    done_job, saved, err = cp.validate_and_complete_device_job(j.job_id, "alice", "dev-A", ok=True, job_type="apply_patch", attempt=1, dispatch_token=dtok, synced_run=good_run)
    assert err == "" and done_job is not None and done_job.status == "completed" and saved is not None

    # Duplicate completion rejected
    _, _, dup_err = cp.validate_and_complete_device_job(j.job_id, "alice", "dev-A", ok=True, job_type="apply_patch", attempt=1, dispatch_token=dtok, synced_run=good_run)
    assert dup_err

    # Cross-owner & cross-device overwrite of cp_synced_runs rejected
    with pytest.raises(ValueError):
        cp.save_synced_run("bob", "dev-A", _synced_run("run-1", "bob", "dev-A"))
    with pytest.raises(ValueError):
        cp.save_synced_run("alice", "dev-B", _synced_run("run-1", "alice", "dev-B"))


def test_concurrent_pairing_code_single_use(tmp_path: Path) -> None:
    cp = ControlPlaneStore(tmp_path / "pair_race.db")
    p = cp.create_pairing_session(owner_id="alice", device_name="Phone", platform="android", requested_scopes=["runs:read"])

    def _try_complete(_i: int) -> bool:
        try:
            cp.complete_pairing(pairing_code=p.pairing_code, capabilities=DeviceCapabilities(), allowed_repos=[])
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(_try_complete, range(6)))
    assert sum(1 for o in outcomes if o) == 1


def test_durable_reconnect_recovery_retry_bounds_and_event_dedupe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    db = tmp_path / "durable.db"
    with TestClient(create_app(db_path=db)) as client:
        worker_id, worker_tok = _pair_device(client, "tok_alice", "Desktop", "windows", ["worker:execute", "jobs:read"])

        # Offline desktop job creation over HTTP is now rejected fail-closed (409)
        r_off = client.post(
            "/api/cloud/jobs",
            headers={"Authorization": "Bearer tok_alice"},
            json={"job_type": "review_local", "execution_target": "local_desktop", "target_device_id": worker_id, "repo_path": str(tmp_path)},
        )
        assert r_off.status_code == 409

        # Seed a previously persisted queued job directly in SQLite to test reconnect recovery & dedupe
        cp_seed = ControlPlaneStore(db)
        j = cp_seed.create_job(
            owner_id="alice",
            job_type="review_local",
            execution_target="local_desktop",
            target_device_id=worker_id,
            payload={"repo_path": str(tmp_path)},
        ).model_dump()
        assert j["status"] == "queued"

        # Attempt 1: desktop connects, gets queued job automatically, sends duplicate event_id, then disconnects mid-job
        with client.websocket_connect("/api/cloud/ws/device", headers={"Authorization": f"Bearer {worker_tok}"}) as ws:
            disp1 = ws.receive_json()
            assert disp1["job_id"] == j["job_id"]
            assert disp1["attempt"] == 1
            prog = {
                "type": "job_progress",
                "job_id": disp1["job_id"],
                "job_type": "review_local",
                "attempt": 1,
                "dispatch_token": disp1["dispatch_token"],
                "event_id": "dup-ev-1",
                "kind": "step",
                "message": "Round 1",
            }
            ws.send_json(prog)
            ws.send_json(prog)  # duplicate must be deduplicated
            time.sleep(0.08)

        # Disconnecting requeued the interrupted job back to 'queued'
        mid = client.get(f"/api/cloud/jobs/{j['job_id']}", headers={"Authorization": "Bearer tok_alice"}).json()
        assert mid["status"] == "queued"
        assert sum(1 for e in mid["events"] if e["message"] == "Round 1") == 1

        # Attempt 2: reconnect -> redelivered with attempt=2 -> complete cleanly
        with client.websocket_connect("/api/cloud/ws/device", headers={"Authorization": f"Bearer {worker_tok}"}) as ws:
            disp2 = ws.receive_json()
            assert disp2["job_id"] == j["job_id"]
            assert disp2["attempt"] == 2
            assert disp2["dispatch_token"] != disp1["dispatch_token"]
            ws.send_json({
                "type": "job_result",
                "job_id": disp2["job_id"],
                "job_type": "review_local",
                "attempt": 2,
                "dispatch_token": disp2["dispatch_token"],
                "ok": True,
                "message": "Completed on retry",
            })
            time.sleep(0.08)

        done = client.get(f"/api/cloud/jobs/{j['job_id']}", headers={"Authorization": "Bearer tok_alice"}).json()
        assert done["status"] == "completed"
        assert done["attempt_count"] == 2

        # Verify max_attempts exhaustion transitions permanently to failed + notification
        cp = ControlPlaneStore(db)
        j_max = cp.create_job(owner_id="alice", job_type="review_local", execution_target="local_desktop", target_device_id=worker_id, payload={})
        for expected in (1, 2, 3):
            dj, _ = cp.mark_job_dispatched(j_max.job_id, "alice", worker_id)
            assert dj is not None and dj.attempt_count == expected
            cp.requeue_interrupted_jobs_for_device("alice", worker_id, reason="drop")
        exhausted = cp.get_job(j_max.job_id, "alice")
        assert exhausted is not None and exhausted.status == "failed"


def test_end_to_end_phone_to_desktop_review_approval_and_mcp_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)

    repo_dir = tmp_path / "allowed_repo"
    _make_git_repo(repo_dir)
    cfg_file = tmp_path / "desktop_cfg.json"
    save_allowed_repos([str(repo_dir)], cfg_file)
    db = tmp_path / "e2e_full.db"
    memory = VeriPRMemoryStore(db)
    from tests._step_up_helpers import generate_p256_keypair_pem, make_device_key_proof

    phone_priv, phone_pub = generate_p256_keypair_pem()
    with TestClient(create_app(db_path=db)) as client:
        worker_id, worker_tok = _pair_device(client, "tok_alice", "Alice PC", "windows", ["worker:execute"], [str(repo_dir)])
        _, phone_tok = _pair_device(
            client,
            "tok_alice",
            "Alice Android",
            "android",
            ["devices:read", "jobs:read", "jobs:create", "runs:read", "runs:decide", "notifications:read"],
            approval_public_key_pem=phone_pub,
            approval_require_biometric=True,
        )
        phone_hdr = {"Authorization": f"Bearer {phone_tok}"}

        with (
            client.websocket_connect("/api/cloud/ws/device", headers={"Authorization": f"Bearer {worker_tok}"}) as ws_dev,
            client.websocket_connect("/api/cloud/ws/client", headers=phone_hdr) as ws_phone,
        ):
            # Phone initiates local review on paired desktop
            j = client.post(
                "/api/cloud/jobs",
                headers=phone_hdr,
                json={
                    "job_type": "review_local",
                    "execution_target": "local_desktop",
                    "target_device_id": worker_id,
                    "repo_path": str(repo_dir),
                    "mode": "workspace",
                },
            )
            assert j.status_code == 200
            disp = ws_dev.receive_json()
            assert disp["type"] == "job_dispatch"

            prog_frames: list[dict] = []
            result = handle_dispatched_frame(
                disp,
                device_id=worker_id,
                owner_id="alice",
                memory=memory,
                config_path=str(cfg_file),
                emit_progress=lambda ev: prog_frames.append(ev),
                agent_factory=lambda _m: VeriPRAgent(model="stub", backend=_StubReviewBackend(), memory=memory),
            )
            assert result["type"] == "job_result" and result["ok"] is True
            for pf in prog_frames:
                ws_dev.send_json(pf)
            ws_dev.send_json(result)

            # Wait briefly for async processing
            run_id = ""
            for _ in range(30):
                j_now = client.get(f"/api/cloud/jobs/{disp['job_id']}", headers=phone_hdr).json()
                if j_now["status"] == "completed":
                    run_id = j_now["result_run_id"]
                    break
                time.sleep(0.05)
            assert run_id

            # Phone sees minimal synced run + notification
            synced = client.get(f"/api/cloud/runs/{run_id}", headers=phone_hdr).json()
            finding_id = synced["findings"][0]["id"]
            notifs = client.get("/api/cloud/notifications", headers=phone_hdr).json()
            assert any(n["run_id"] == run_id for n in notifs)

            # MCP cannot approve finding
            mcp = McpServer(db_path=db)
            mcp_app = mcp.handle_message({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "veripr_decide_finding", "arguments": {"run_id": run_id, "finding_id": finding_id, "decision": "approved"}},
            })
            assert mcp_app is not None and mcp_app["result"]["isError"] is True

            # Phone approves via biometric-signed device key -> desktop applies decision with cloud_ui provenance
            c_chal = client.post(
                f"/api/cloud/runs/{run_id}/findings/{finding_id}/approval-challenge",
                headers=phone_hdr,
            )
            assert c_chal.status_code == 200
            ch = c_chal.json()
            cred_id = ch["allowed_credentials"][0]["credential_id"]
            dec_resp = client.post(
                f"/api/cloud/runs/{run_id}/findings/{finding_id}/decision",
                headers=phone_hdr,
                json={
                    "decision": "approved",
                    "reason": "Reviewed on Android",
                    "challenge_id": ch["challenge_id"],
                    "patch_hash": ch["patch_hash"],
                    "approval_proof": make_device_key_proof(phone_priv, cred_id, ch["canonical_message"], confirmation_method="biometric"),
                },
            )
            assert dec_resp.status_code == 200
            dec_disp = ws_dev.receive_json()
            assert dec_disp["job_type"] == "decision"
            dec_res = handle_dispatched_frame(dec_disp, device_id=worker_id, owner_id="alice", memory=memory, config_path=str(cfg_file))
            ws_dev.send_json(dec_res)
            time.sleep(0.08)

            stored = memory.get_run(run_id, owner_id="alice")
            assert stored is not None
            f_obj = next(f for f in stored.findings if f.id == finding_id)
            assert f_obj.human_decision == "approved"
            assert f_obj.human_decision_source == "cloud_ui"

            # Even with trusted cloud_ui approval + auth_id, apply_approved_patch STILL fails closed without Docker verification
            ok_apply, msg_apply = apply_approved_patch(
                repo_dir,
                f_obj,
                require_trusted_approval_source=True,
                approval_auth_id=dec_disp["payload"]["approval_auth_id"],
                memory=memory,
                owner_id="alice",
                run_id=run_id,
                require_authorization=True,
            )
            assert ok_apply is False
            assert "docker sandbox" in msg_apply.lower()
