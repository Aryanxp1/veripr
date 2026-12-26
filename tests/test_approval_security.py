from __future__ import annotations

import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests._step_up_helpers import (
    FakeWebAuthnAuthenticator,
    enroll_webauthn_on_client,
    generate_p256_keypair_pem,
    make_device_key_proof,
)
from veripr.anchor import build_unified_patch
from veripr.approval_auth import verify_webauthn_registration
from veripr.cli import main as cli_main
from veripr.control_plane import ControlPlaneStore
from veripr.control_plane_models import SyncedFindingSummary, SyncedRunPayload
from veripr.diff_parser import load_git_diff
from veripr.mcp_server import McpServer
from veripr.memory import VeriPRMemoryStore
from veripr.models import (
    AnchorResult,
    EvalVerdict,
    Finding,
    ReviewMetrics,
    ReviewRun,
    SandboxVerificationResult,
    compute_patch_hash,
)
from veripr.server import create_app


def _seed_verified_run(tmp_path: Path, *, owner_id: str = "local") -> tuple[Path, Path, VeriPRMemoryStore, ReviewRun]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)
    mod = repo / "calc.py"
    mod.write_text("def div(a, b):\n    return a / b\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    mod.write_text("def div(a, b):\n    return a / 0\n", encoding="utf-8")

    diffs, _ = load_git_diff(repo, mode="workspace")
    patch = build_unified_patch(diffs[0], 2, 2, "    return 0 if b == 0 else a / b")
    db_path = tmp_path / "sec.db"
    store = VeriPRMemoryStore(db_path)
    run = ReviewRun(
        run_id="run_sec_1",
        owner_id=owner_id,
        repo_path=str(repo),
        target_label="workspace",
        created_at=datetime.now(timezone.utc).isoformat(),
        model="stub",
        diff_files=diffs,
        findings=[
            Finding(
                id="f-1",
                path="calc.py",
                title="Zero division",
                content="Divides by zero.",
                existing_code="    return a / 0",
                suggestion_code="    return 0 if b == 0 else a / b",
                patch_diff=patch,
                patch_valid=True,
                citations=["obs-000001"],
                anchor=AnchorResult(anchored=True, anchor_side="new_hunk", resolved_path="calc.py", start_line=2, end_line=2),
                eval_verdict=EvalVerdict(faithfulness_score=0.95, groundedness_score=0.95, citation_valid=True, passed=True),
                status="verified",
                human_decision="pending",
                sandbox_verification=SandboxVerificationResult(
                    ran=True,
                    ok=True,
                    verification_status="verified",
                    sandbox_mode="docker",
                    command="docker: pytest",
                ),
            )
        ],
        metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
    )
    store.save_run(run)
    return repo, db_path, store, run


def test_api_key_session_cannot_self_approve_and_spoofed_headers_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice,bob:tok_bob")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    _, db_path, _, run = _seed_verified_run(tmp_path, owner_id="alice")
    app = create_app(db_path=db_path)
    client = TestClient(app)

    assert client.post(
        f"/api/runs/{run.run_id}/findings/f-1/approval-challenge",
        headers={"Authorization": "Bearer tok_alice", "X-VeriPR-Client": "vscode"},
    ).status_code == 403

    login = client.post("/api/auth/login", json={"token": "tok_alice"})
    assert login.status_code == 200
    assert login.json()["session_kind"] == "api_key"

    ch_fail = client.post(f"/api/runs/{run.run_id}/findings/f-1/approval-challenge")
    assert ch_fail.status_code == 403
    assert "webauthn" in ch_fail.json()["detail"].lower()

    # Local desktop device-key endpoint is permanently disabled (HTTP 410 Gone)
    _, pub_pem = generate_p256_keypair_pem()
    assert client.post(
        "/api/auth/approval-credentials/device-key",
        json={"public_key_pem": pub_pem, "label": "Sneaky"},
    ).status_code == 410

    # Enrollment requires a valid one-time enrollment_token (missing / reused API key both rejected)
    assert client.post(
        "/api/auth/approval-credentials/webauthn/register/options",
        json={"label": "No Token"},
    ).status_code == 422
    assert client.post(
        "/api/auth/approval-credentials/webauthn/register/options",
        json={"label": "Reuse API Key", "enrollment_token": "tok_alice"},
    ).status_code == 403
    assert client.post(
        "/api/cloud/approval-credentials/webauthn/register/options",
        json={"label": "Cloud Reuse API Key", "enrollment_token": "tok_alice"},
    ).status_code == 403

    assert "unlock" not in str(client.get("/api/health").json()).lower()
    assert "unlock" not in str(client.get("/api/auth/me").json()).lower()


def test_webauthn_enrollment_requires_one_time_token_and_rejects_public_key_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice,bob:tok_bob")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    _, db_path, store, _ = _seed_verified_run(tmp_path, owner_id="alice")
    app = create_app(db_path=db_path)
    alice = TestClient(app)
    bob = TestClient(app)
    assert alice.post("/api/auth/login", json={"token": "tok_alice"}).status_code == 200
    assert bob.post("/api/auth/login", json={"token": "tok_bob"}).status_code == 200

    # Expired enrollment token rejected
    expired_tok = store.issue_enrollment_token("alice", ttl_seconds=30)
    with store._session() as conn:
        conn.execute(
            "UPDATE approval_enrollment_tokens SET expires_at = ? WHERE token_id = ?",
            ((datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(), expired_tok["token_id"]),
        )
    assert alice.post(
        "/api/auth/approval-credentials/webauthn/register/options",
        json={"label": "Expired", "enrollment_token": expired_tok["enrollment_token"]},
    ).status_code == 403

    # Cross-owner enrollment token rejected
    alice_tok = store.issue_enrollment_token("alice")["enrollment_token"]
    assert bob.post(
        "/api/auth/approval-credentials/webauthn/register/options",
        json={"label": "CrossOwner", "enrollment_token": alice_tok},
    ).status_code == 403

    # Caller-supplied public_key_pem without attestation_object_b64 rejected
    _, pub_pem = generate_p256_keypair_pem()
    opts = alice.post(
        "/api/auth/approval-credentials/webauthn/register/options",
        json={"label": "NoAttestation", "enrollment_token": alice_tok},
    ).json()
    bad_fallback = alice.post(
        "/api/auth/approval-credentials/webauthn/register/verify",
        json={
            "challenge_id": opts["challenge_id"],
            "client_data_json_b64": "e30",
            "public_key_pem": pub_pem,
            "enrollment_token": alice_tok,
        },
    )
    assert bad_fallback.status_code == 422

    # Direct library call without attestation_object_b64 also raises ValueError
    with pytest.raises(ValueError, match="attestation_object_b64"):
        verify_webauthn_registration(
            client_data_json_b64="e30",
            expected_challenge_b64url="abc",
            expected_rp_id="testserver",
            allowed_origins={"http://testserver"},
            attestation_object_b64="",
        )

    # crossOrigin=true rejected
    auth = FakeWebAuthnAuthenticator()
    bad_co = auth.registration_payload(opts, cross_origin=True)
    bad_co["enrollment_token"] = alice_tok
    r_co = alice.post("/api/auth/approval-credentials/webauthn/register/verify", json=bad_co)
    assert r_co.status_code in {400, 409}

    # fmt=packed bad signature rejected; valid self-attestation passes with hardware_attestation_verified=False
    fresh_tok = store.issue_enrollment_token("alice")["enrollment_token"]
    opts_bad_pk = alice.post(
        "/api/auth/approval-credentials/webauthn/register/options",
        json={"label": "BadPacked", "enrollment_token": fresh_tok},
    ).json()
    bad_pk = auth.registration_payload(opts_bad_pk, fmt="packed", bad_packed_sig=True)
    bad_pk["enrollment_token"] = fresh_tok
    assert alice.post("/api/auth/approval-credentials/webauthn/register/verify", json=bad_pk).status_code == 400

    # Previous token was consumed atomically on failed verify (cannot replay!)
    assert alice.post(
        "/api/auth/approval-credentials/webauthn/register/options",
        json={"label": "ReplayTok", "enrollment_token": fresh_tok},
    ).status_code == 403

    # Valid fmt=packed self-attestation succeeds honestly with hardware_attestation_verified=False
    cred_packed = enroll_webauthn_on_client(alice, FakeWebAuthnAuthenticator(), store=store, owner_id="alice", fmt="packed")
    assert cred_packed["attestation_format"] == "packed_self"
    assert cred_packed["hardware_attestation_verified"] is False

    # Valid fmt=none succeeds honestly with hardware_attestation_verified=False
    cred_none = enroll_webauthn_on_client(alice, FakeWebAuthnAuthenticator(), store=store, owner_id="alice", fmt="none")
    assert cred_none["attestation_format"] == "none"
    assert cred_none["hardware_attestation_verified"] is False


def test_webauthn_step_up_blocks_uv0_bad_origin_rollback_replay_and_cross_channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice,bob:tok_bob")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    _, db_path, store, run = _seed_verified_run(tmp_path, owner_id="alice")
    app = create_app(db_path=db_path)
    alice = TestClient(app)
    assert alice.post("/api/auth/login", json={"token": "tok_alice"}).status_code == 200

    auth = FakeWebAuthnAuthenticator()
    one_time = store.issue_enrollment_token("alice")["enrollment_token"]
    cred = enroll_webauthn_on_client(alice, auth, enrollment_token=one_time)
    assert cred["hardware_attestation_verified"] is False

    # One-time enrollment token cannot be reused
    assert alice.post(
        "/api/auth/approval-credentials/webauthn/register/options",
        json={"label": "Reuse", "enrollment_token": one_time},
    ).status_code == 403

    ch_resp = alice.post(f"/api/runs/{run.run_id}/findings/f-1/approval-challenge")
    assert ch_resp.status_code == 200
    ch = ch_resp.json()
    assert "confirm_code" not in ch
    assert ch["require_webauthn_only"] is True

    bad_uv = auth.assertion_proof(ch["canonical_message"], uv=False, up=True)
    r_uv = alice.post(
        f"/api/runs/{run.run_id}/findings/f-1/decision",
        json={"decision": "approved", "challenge_id": ch["challenge_id"], "patch_hash": ch["patch_hash"], "approval_proof": bad_uv},
    )
    assert r_uv.status_code == 409
    assert "uv" in r_uv.json()["detail"].lower()

    bad_orig = auth.assertion_proof(ch["canonical_message"], origin="https://evil.example")
    assert alice.post(
        f"/api/runs/{run.run_id}/findings/f-1/decision",
        json={"decision": "approved", "challenge_id": ch["challenge_id"], "patch_hash": ch["patch_hash"], "approval_proof": bad_orig},
    ).status_code == 409

    good_proof = auth.assertion_proof(ch["canonical_message"], uv=True, up=True)
    ok_dec = alice.post(
        f"/api/runs/{run.run_id}/findings/f-1/decision",
        json={"decision": "approved", "reason": "Passkey verified", "challenge_id": ch["challenge_id"], "patch_hash": ch["patch_hash"], "approval_proof": good_proof},
    )
    assert ok_dec.status_code == 200, ok_dec.text
    approval_token = ok_dec.json()["approval_token"]

    ch2 = alice.post(f"/api/runs/{run.run_id}/findings/f-1/approval-challenge").json()
    rollback_proof = auth.assertion_proof(ch2["canonical_message"], sign_count=1)
    r_rb = alice.post(
        f"/api/runs/{run.run_id}/findings/f-1/decision",
        json={"decision": "approved", "challenge_id": ch2["challenge_id"], "patch_hash": ch2["patch_hash"], "approval_proof": rollback_proof},
    )
    assert r_rb.status_code == 409
    assert "sign_count" in r_rb.json()["detail"].lower()

    alice_other = TestClient(app)
    assert alice_other.post("/api/auth/login", json={"token": "tok_alice"}).status_code == 200
    r_cross_sess = alice_other.post(
        f"/api/runs/{run.run_id}/findings/f-1/apply",
        json={"approval_token": approval_token},
    )
    assert r_cross_sess.status_code == 409
    assert "different session or device" in r_cross_sess.json()["detail"].lower()

    saved = store.get_run(run.run_id, owner_id="alice")
    assert saved is not None
    orig_patch = saved.findings[0].patch_diff
    saved.findings[0].patch_diff = orig_patch + "\n# tampered\n"
    store.save_run(saved)
    r_tamper = alice.post(f"/api/runs/{run.run_id}/findings/f-1/apply", json={"approval_token": approval_token})
    assert r_tamper.status_code == 409
    assert "hash mismatch" in r_tamper.json()["detail"].lower()

    saved.findings[0].patch_diff = orig_patch
    store.save_run(saved)
    r_apply = alice.post(f"/api/runs/{run.run_id}/findings/f-1/apply", json={"approval_token": approval_token})
    assert r_apply.status_code == 200, r_apply.text
    r_replay = alice.post(f"/api/runs/{run.run_id}/findings/f-1/apply", json={"approval_token": approval_token})
    assert r_replay.status_code == 409
    assert "current=applied" in r_replay.json()["detail"].lower()
    _, replay_err = store.consume_patch_authorization(
        approval_token,
        owner_id="alice",
        run_id=run.run_id,
        finding_id="f-1",
        patch_hash=compute_patch_hash(saved.findings[0]),
    )
    assert "already been used" in replay_err.lower()


def test_paired_device_runs_decide_alone_cannot_approve_and_biometric_key_enforced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    _, db_path, _, _ = _seed_verified_run(tmp_path, owner_id="alice")
    with TestClient(create_app(db_path=db_path)) as client:
        cp: ControlPlaneStore = client.app.state.control_plane  # type: ignore[attr-defined]
        patch_diff = "--- a/calc.py\n+++ b/calc.py\n@@ -1,1 +1,1 @@\n-x=1\n+x=2\n"
        cp.save_synced_run(
            "alice",
            "dev-work",
            SyncedRunPayload(
                run_id="run_cp_1",
                owner_id="alice",
                device_id="dev-work",
                repo_name="repo",
                target_label="ws",
                created_at=datetime.now(timezone.utc).isoformat(),
                model="stub",
                verified_count=1,
                findings=[
                    SyncedFindingSummary(
                        id="f-1",
                        path="calc.py",
                        title="Bug",
                        content="desc",
                        status="verified",
                        patch_diff=patch_diff,
                        patch_valid=True,
                        sandbox_mode="docker",
                        sandbox_ran=True,
                        sandbox_ok=True,
                        sandbox_status="verified",
                    )
                ],
            ),
        )

        # Desktop platform CANNOT enroll device_key via pairing
        _, dkey_pub = generate_p256_keypair_pem()
        p_win = client.post(
            "/api/cloud/pairing/start",
            headers={"Authorization": "Bearer tok_alice"},
            json={"device_name": "WinPC", "platform": "windows", "requested_scopes": ["worker:execute", "runs:decide"]},
        ).json()
        r_win = client.post(
            "/api/cloud/pairing/complete",
            json={
                "pairing_code": p_win["pairing_code"],
                "capabilities": {},
                "allowed_repos": [],
                "approval_public_key_pem": dkey_pub,
                "approval_require_biometric": True,
            },
        )
        assert r_win.status_code == 400
        assert "webauthn" in r_win.json()["detail"].lower()

        # Mobile pairing with approval_require_biometric=False MUST be rejected
        p_mob_nobio = client.post(
            "/api/cloud/pairing/start",
            headers={"Authorization": "Bearer tok_alice"},
            json={"device_name": "MobNoBio", "platform": "android", "requested_scopes": ["runs:read", "runs:decide"]},
        ).json()
        r_nobio = client.post(
            "/api/cloud/pairing/complete",
            json={
                "pairing_code": p_mob_nobio["pairing_code"],
                "capabilities": {},
                "allowed_repos": [],
                "approval_public_key_pem": dkey_pub,
                "approval_require_biometric": False,
            },
        )
        assert r_nobio.status_code == 400
        assert "biometric" in r_nobio.json()["detail"].lower()

        # Device A: paired WITH runs:decide + runs:apply, WITHOUT approval key -> MUST fail closed
        p1 = client.post(
            "/api/cloud/pairing/start",
            headers={"Authorization": "Bearer tok_alice"},
            json={"device_name": "UnkeyedPhone", "platform": "android", "requested_scopes": ["runs:read", "runs:decide", "runs:apply", "jobs:create"]},
        ).json()
        d1 = client.post("/api/cloud/pairing/complete", json={"pairing_code": p1["pairing_code"], "capabilities": {}, "allowed_repos": []}).json()
        hdr1 = {"Authorization": f"Bearer {d1['device_token']}"}
        r_no_key = client.post("/api/cloud/runs/run_cp_1/findings/f-1/approval-challenge", headers=hdr1)
        assert r_no_key.status_code == 403
        assert "runs:decide scope alone cannot prove human presence" in r_no_key.json()["detail"].lower()

        # Paired device cannot enroll WebAuthn passkey even with a valid enrollment token
        enr = cp.issue_enrollment_token("alice")["enrollment_token"]
        assert client.post(
            "/api/cloud/approval-credentials/webauthn/register/options",
            headers=hdr1,
            json={"label": "x", "enrollment_token": enr},
        ).status_code == 403

        # Direct approved decision job creation via /api/cloud/jobs MUST be rejected (403)
        r_bypass = client.post(
            "/api/cloud/jobs",
            headers=hdr1,
            json={"job_type": "decision", "execution_target": "local_desktop", "run_id": "run_cp_1", "finding_id": "f-1", "decision": "approved"},
        )
        assert r_bypass.status_code == 403

        # Device B: paired WITH biometric-required P-256 device key
        priv_pem, pub_pem = generate_p256_keypair_pem()
        p2 = client.post(
            "/api/cloud/pairing/start",
            headers={"Authorization": "Bearer tok_alice"},
            json={"device_name": "BiometricPhone", "platform": "android", "requested_scopes": ["runs:read", "runs:decide", "runs:apply", "jobs:create"]},
        ).json()
        d2 = client.post(
            "/api/cloud/pairing/complete",
            json={
                "pairing_code": p2["pairing_code"],
                "capabilities": {},
                "allowed_repos": [],
                "approval_public_key_pem": pub_pem,
                "approval_require_biometric": True,
                "approval_key_label": "Android Biometric Key",
            },
        ).json()
        hdr2 = {"Authorization": f"Bearer {d2['device_token']}"}
        ch = client.post("/api/cloud/runs/run_cp_1/findings/f-1/approval-challenge", headers=hdr2).json()
        cred_id = ch["allowed_credentials"][0]["credential_id"]

        # os_dialog confirmation_method is no longer accepted anywhere (422)
        bad_method = make_device_key_proof(priv_pem, cred_id, ch["canonical_message"], confirmation_method="os_dialog")
        assert client.post(
            "/api/cloud/runs/run_cp_1/findings/f-1/decision",
            headers=hdr2,
            json={"decision": "approved", "challenge_id": ch["challenge_id"], "patch_hash": ch["patch_hash"], "approval_proof": bad_method},
        ).status_code == 422

        # Non-biometric hardware_key on biometric-required device key rejected (409)
        bad_bio = make_device_key_proof(priv_pem, cred_id, ch["canonical_message"], confirmation_method="hardware_key")
        assert client.post(
            "/api/cloud/runs/run_cp_1/findings/f-1/decision",
            headers=hdr2,
            json={"decision": "approved", "challenge_id": ch["challenge_id"], "patch_hash": ch["patch_hash"], "approval_proof": bad_bio},
        ).status_code == 409

        bad_up = make_device_key_proof(priv_pem, cred_id, ch["canonical_message"], user_presence_confirmed=False, confirmation_method="biometric")
        assert client.post(
            "/api/cloud/runs/run_cp_1/findings/f-1/decision",
            headers=hdr2,
            json={"decision": "approved", "challenge_id": ch["challenge_id"], "patch_hash": ch["patch_hash"], "approval_proof": bad_up},
        ).status_code == 409

        wrong_priv, _ = generate_p256_keypair_pem()
        bad_sig = make_device_key_proof(wrong_priv, cred_id, ch["canonical_message"], confirmation_method="biometric")
        r_lock = client.post(
            "/api/cloud/runs/run_cp_1/findings/f-1/decision",
            headers=hdr2,
            json={"decision": "approved", "challenge_id": ch["challenge_id"], "patch_hash": ch["patch_hash"], "approval_proof": bad_sig},
        )
        assert r_lock.status_code == 409
        assert "locked out" in r_lock.json()["detail"].lower()

        good_after_lock = make_device_key_proof(priv_pem, cred_id, ch["canonical_message"], confirmation_method="biometric")
        assert client.post(
            "/api/cloud/runs/run_cp_1/findings/f-1/decision",
            headers=hdr2,
            json={"decision": "approved", "challenge_id": ch["challenge_id"], "patch_hash": ch["patch_hash"], "approval_proof": good_after_lock},
        ).status_code == 409

        ch2 = client.post("/api/cloud/runs/run_cp_1/findings/f-1/approval-challenge", headers=hdr2).json()
        good_bio = make_device_key_proof(priv_pem, cred_id, ch2["canonical_message"], confirmation_method="biometric")
        r_ok = client.post(
            "/api/cloud/runs/run_cp_1/findings/f-1/decision",
            headers=hdr2,
            json={"decision": "approved", "challenge_id": ch2["challenge_id"], "patch_hash": ch2["patch_hash"], "approval_proof": good_bio},
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["approval_proof_type"] == "device_key"


def test_cli_and_mcp_cannot_manufacture_approval_and_cli_issues_enrollment_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, db_path, store, run = _seed_verified_run(tmp_path)
    monkeypatch.setenv("VERIPR_DB_PATH", str(db_path))

    assert cli_main(["decide", run.run_id, "f-1", "--decision", "approved"]) == 2
    assert cli_main(["apply-patch", run.run_id, "f-1", "--approve"]) == 2
    reloaded = store.get_run(run.run_id)
    assert reloaded is not None and reloaded.findings[0].human_decision == "pending"

    # Without interactive TTY or explicit --non-interactive-ack-owner, token issuance fails closed.
    assert cli_main(["--db", str(db_path), "auth", "issue-enrollment-token", "--owner", "local", "--json"]) == 2
    assert cli_main(
        ["--db", str(db_path), "auth", "issue-enrollment-token", "--owner", "local", "--non-interactive-ack-owner", "--json"]
    ) == 0
    out = capsys.readouterr().out
    assert "vpenr_" in out

    mcp = McpServer(db_path=db_path)
    res_dec = mcp.handle_message({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "veripr_decide_finding", "arguments": {"run_id": run.run_id, "finding_id": "f-1", "decision": "approved"}},
    })
    assert res_dec is not None and res_dec["result"]["isError"] is True
    res_app = mcp.handle_message({
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "veripr_apply_patch", "arguments": {"run_id": run.run_id, "finding_id": "f-1"}},
    })
    assert res_app is not None and res_app["result"]["isError"] is True


def test_serve_does_not_auto_mint_enrollment_token_and_ceremony_supersedes_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import io
    import sqlite3
    from unittest.mock import patch

    _, db_path, store, _ = _seed_verified_run(tmp_path)
    monkeypatch.delenv("VERIPR_API_KEYS", raising=False)
    monkeypatch.delenv("VERIPR_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("VERIPR_PUBLIC_DEPLOY", raising=False)
    monkeypatch.setenv("VERIPR_DB_PATH", str(db_path))

    with (
        patch("veripr.web_bundle.ensure_frontend_bundle"),
        patch("veripr.cli._probe_veripr_health", return_value=False),
        patch("veripr.cli._is_port_free", return_value=True),
        patch("uvicorn.run"),
    ):
        rc = cli_main(["--db", str(db_path), "serve", "--host", "127.0.0.1", "--port", "18799", "--no-open"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "vpenr_" not in captured.out
    assert "vpenr_" not in captured.err
    assert "issue-enrollment-token" in captured.err
    conn = sqlite3.connect(str(db_path))
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM approval_enrollment_tokens").fetchone()[0]
    finally:
        conn.close()
    assert cnt == 0

    # Interactive TTY ceremony: wrong phrase fails closed; exact phrase succeeds and supersedes prior token
    class _FakeTTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    tok1 = store.issue_enrollment_token("local", label="first", ttl_seconds=180)
    monkeypatch.setattr("sys.stdin", _FakeTTY("wrong\n"))
    monkeypatch.setattr("sys.stderr", _FakeTTY())
    with patch("builtins.input", return_value="WRONG"):
        assert cli_main(["--db", str(db_path), "auth", "issue-enrollment-token", "--owner", "local"]) == 2
    assert store.validate_enrollment_token(tok1["enrollment_token"], "local")[0] is not None

    with patch("builtins.input", return_value="ENROLL local"):
        assert cli_main(["--db", str(db_path), "auth", "issue-enrollment-token", "--owner", "local", "--json"]) == 0
    import json as _json

    tok2 = _json.loads(capsys.readouterr().out)
    assert store.validate_enrollment_token(tok1["enrollment_token"], "local")[0] is None
    assert store.validate_enrollment_token(tok2["enrollment_token"], "local")[0] is not None


def test_attestation_trust_levels_and_unsupported_formats_rejected() -> None:
    import base64
    import hashlib
    import json as _json
    import struct
    from cryptography.hazmat.primitives.asymmetric import ec

    from veripr.approval_auth import b64url_encode, classify_attestation_assurance

    assert classify_attestation_assurance("none", False)["attestation_trust_level"] == "unattested_none"
    assert classify_attestation_assurance("none", False)["hardware_assurance_claimed"] is False
    assert classify_attestation_assurance("packed_self", False)["attestation_trust_level"] == "self_attested_key_only"
    assert classify_attestation_assurance("packed_self", False)["hardware_assurance_claimed"] is False
    assert classify_attestation_assurance("mobile_secure_store_exportable", False)["hardware_assurance_claimed"] is False
    assert classify_attestation_assurance("packed", True)["attestation_trust_level"] == "hardware_attested"

    auth = FakeWebAuthnAuthenticator(rp_id="127.0.0.1", origin="http://127.0.0.1:8787")
    chal = b64url_encode(b"x" * 32)
    origin = "http://127.0.0.1:8787"
    rp_id = "127.0.0.1"
    reg_opts = {"challenge_id": "wreg-1", "challenge": chal}

    reg_none = auth.registration_payload(reg_opts, fmt="none")
    out_none = verify_webauthn_registration(
        client_data_json_b64=reg_none["client_data_json_b64"],
        expected_challenge_b64url=chal,
        expected_rp_id=rp_id,
        allowed_origins={origin},
        attestation_object_b64=reg_none["attestation_object_b64"],
    )
    assert out_none["attestation_format"] == "none"
    assert out_none["attestation_trust_level"] == "unattested_none"
    assert out_none["hardware_attestation_verified"] is False
    assert out_none["hardware_assurance_claimed"] is False

    reg_packed = auth.registration_payload(reg_opts, fmt="packed")
    out_packed = verify_webauthn_registration(
        client_data_json_b64=reg_packed["client_data_json_b64"],
        expected_challenge_b64url=chal,
        expected_rp_id=rp_id,
        allowed_origins={origin},
        attestation_object_b64=reg_packed["attestation_object_b64"],
    )
    assert out_packed["attestation_format"] == "packed_self"
    assert out_packed["attestation_trust_level"] == "self_attested_key_only"
    assert out_packed["hardware_attestation_verified"] is False
    assert out_packed["hardware_assurance_claimed"] is False

    # Reject unsupported attestation formats (tpm, apple, fido-u2f, android-key) & packed x5c
    from tests._step_up_helpers import _cbor_encode, _cbor_uint

    def _cbor_enc_with_list(obj: object) -> bytes:
        if isinstance(obj, list):
            return _cbor_uint(4, len(obj)) + b"".join(_cbor_enc_with_list(x) for x in obj)
        if isinstance(obj, dict):
            return _cbor_uint(5, len(obj)) + b"".join(_cbor_enc_with_list(k) + _cbor_enc_with_list(v) for k, v in obj.items())
        return _cbor_encode(obj)

    base_auth_data = hashlib.sha256(rp_id.encode()).digest() + bytes([0x45]) + struct.pack(">I", 0) + b"\x00" * 16 + struct.pack(">H", 4) + b"abcd"
    priv = ec.generate_private_key(ec.SECP256R1())
    nums = priv.public_key().public_numbers()
    cose = _cbor_encode({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})
    cdata = base64.b64encode(_json.dumps({"type": "webauthn.create", "challenge": chal, "origin": origin}).encode()).decode()
    for bad_fmt, bad_stmt in [
        ("tpm", {}),
        ("apple", {}),
        ("fido-u2f", {}),
        ("android-key", {}),
        ("packed", {"alg": -7, "sig": b"sig", "x5c": [b"cert"]}),
    ]:
        bad_att = base64.b64encode(_cbor_enc_with_list({"fmt": bad_fmt, "attStmt": bad_stmt, "authData": base_auth_data + cose})).decode()
        with pytest.raises(ValueError):
            verify_webauthn_registration(
                client_data_json_b64=cdata,
                expected_challenge_b64url=chal,
                expected_rp_id=rp_id,
                allowed_origins={origin},
                attestation_object_b64=bad_att,
            )


def test_webauthn_packed_x5c_hardware_attestation_and_policy_enforcement(monkeypatch: pytest.MonkeyPatch) -> None:
    import base64
    import hashlib
    import json as _json
    import struct
    import uuid
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from tests._step_up_helpers import _cbor_encode, _cbor_uint
    from veripr.approval_auth import b64url_encode

    def _cbor_enc_with_list(obj: object) -> bytes:
        if isinstance(obj, list):
            return _cbor_uint(4, len(obj)) + b"".join(_cbor_enc_with_list(x) for x in obj)
        if isinstance(obj, dict):
            return _cbor_uint(5, len(obj)) + b"".join(_cbor_enc_with_list(k) + _cbor_enc_with_list(v) for k, v in obj.items())
        return _cbor_encode(obj)

    now = datetime.now(timezone.utc)
    aaguid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    fido_oid = x509.ObjectIdentifier("1.3.6.1.4.1.45724.1.1.4")

    def _make_cert(subj_cn, pub, issuer_name, issuer_priv, *, is_ca: bool, days_before: int = 1, days_after: int = 30, aaguid_bytes: bytes | None = None):
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subj_cn)]))
            .issuer_name(issuer_name)
            .public_key(pub)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=days_before))
            .not_valid_after(now + timedelta(days=days_after))
            .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
        )
        if aaguid_bytes is not None:
            builder = builder.add_extension(x509.UnrecognizedExtension(fido_oid, b"\x04\x10" + aaguid_bytes), critical=False)
        return builder.sign(issuer_priv, hashes.SHA256())

    # Build Root CA -> Intermediate CA -> Leaf attestation cert
    root_priv = ec.generate_private_key(ec.SECP256R1())
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "VeriPR Test Root CA")])
    root_cert = _make_cert("VeriPR Test Root CA", root_priv.public_key(), root_name, root_priv, is_ca=True)
    root_pem = root_cert.public_bytes(serialization.Encoding.PEM).decode("ascii")

    inter_priv = ec.generate_private_key(ec.SECP256R1())
    inter_cert = _make_cert("VeriPR Test Inter CA", inter_priv.public_key(), root_cert.subject, root_priv, is_ca=True)

    leaf_priv = ec.generate_private_key(ec.SECP256R1())
    leaf_cert = _make_cert("VeriPR Test Token Leaf", leaf_priv.public_key(), inter_cert.subject, inter_priv, is_ca=False, aaguid_bytes=aaguid.bytes)

    untrusted_root_priv = ec.generate_private_key(ec.SECP256R1())
    untrusted_root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Evil Root")])
    untrusted_root_cert = _make_cert("Evil Root", untrusted_root_priv.public_key(), untrusted_root_name, untrusted_root_priv, is_ca=True)
    evil_leaf = _make_cert("Evil Leaf", leaf_priv.public_key(), untrusted_root_cert.subject, untrusted_root_priv, is_ca=False, aaguid_bytes=aaguid.bytes)

    expired_leaf = _make_cert("Expired Leaf", leaf_priv.public_key(), inter_cert.subject, inter_priv, is_ca=False, days_before=10, days_after=-1, aaguid_bytes=aaguid.bytes)
    ca_leaf = _make_cert("CA Leaf", leaf_priv.public_key(), inter_cert.subject, inter_priv, is_ca=True, aaguid_bytes=aaguid.bytes)
    wrong_aaguid_leaf = _make_cert("Wrong AAGUID", leaf_priv.public_key(), inter_cert.subject, inter_priv, is_ca=False, aaguid_bytes=b"\x99" * 16)

    rp_id = "127.0.0.1"
    origin = "http://127.0.0.1:8787"
    chal = b64url_encode(b"z" * 32)
    cred_priv = ec.generate_private_key(ec.SECP256R1())
    nums = cred_priv.public_key().public_numbers()
    cose = _cbor_encode({1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")})
    auth_data = (
        hashlib.sha256(rp_id.encode()).digest()
        + bytes([0x45])
        + struct.pack(">I", 1)
        + aaguid.bytes
        + struct.pack(">H", 8)
        + b"cred1234"
        + cose
    )
    client_data_bytes = _json.dumps({"type": "webauthn.create", "challenge": chal, "origin": origin}).encode()
    client_data_b64 = base64.b64encode(client_data_bytes).decode()
    signed = auth_data + hashlib.sha256(client_data_bytes).digest()
    good_sig = leaf_priv.sign(signed, ec.ECDSA(hashes.SHA256()))
    bad_sig = bytes([good_sig[0] ^ 0xFF]) + good_sig[1:]

    def _att(x5c_certs, sig=good_sig):
        der_list = [c.public_bytes(serialization.Encoding.DER) for c in x5c_certs]
        return base64.b64encode(_cbor_enc_with_list({"fmt": "packed", "attStmt": {"alg": -7, "sig": sig, "x5c": der_list}, "authData": auth_data})).decode()

    # 1. Valid Root -> Inter -> Leaf with matching AAGUID succeeds
    res = verify_webauthn_registration(
        client_data_json_b64=client_data_b64,
        expected_challenge_b64url=chal,
        expected_rp_id=rp_id,
        allowed_origins={origin},
        attestation_object_b64=_att([leaf_cert, inter_cert]),
        trusted_roots_pem=root_pem,
    )
    assert res["attestation_format"] == "packed_x5c"
    assert res["hardware_attestation_verified"] is True
    assert res["attestation_trust_level"] == "hardware_attested"
    assert res["hardware_assurance_claimed"] is True
    assert res["aaguid"] == str(aaguid)

    # 2. Missing trusted roots, untrusted chain, expired leaf, CA leaf, wrong AAGUID, bad sig all fail closed
    for label, certs, sig, roots in [
        ("missing_roots", [leaf_cert, inter_cert], good_sig, ""),
        ("untrusted_root", [evil_leaf, untrusted_root_cert], good_sig, root_pem),
        ("expired_leaf", [expired_leaf, inter_cert], good_sig, root_pem),
        ("ca_leaf", [ca_leaf, inter_cert], good_sig, root_pem),
        ("wrong_aaguid", [wrong_aaguid_leaf, inter_cert], good_sig, root_pem),
        ("tampered_sig", [leaf_cert, inter_cert], bad_sig, root_pem),
    ]:
        monkeypatch.delenv("VERIPR_WEBAUTHN_ATTESTATION_ROOTS_PEM", raising=False)
        with pytest.raises(ValueError, match=r".+"):
            verify_webauthn_registration(
                client_data_json_b64=client_data_b64,
                expected_challenge_b64url=chal,
                expected_rp_id=rp_id,
                allowed_origins={origin},
                attestation_object_b64=_att(certs, sig=sig),
                trusted_roots_pem=roots,
            ), f"expected rejection for {label}"

    # 3. Require-hardware policy rejects fmt: none and packed_self, allows valid packed_x5c
    monkeypatch.setenv("VERIPR_WEBAUTHN_REQUIRE_HARDWARE_ATTESTATION", "1")
    fake = FakeWebAuthnAuthenticator(rp_id=rp_id, origin=origin)
    for bad_fmt in ("none", "packed"):
        reg = fake.registration_payload({"challenge_id": "wreg-hw", "challenge": chal}, fmt=bad_fmt)
        with pytest.raises(ValueError, match="Hardware-attested"):
            verify_webauthn_registration(
                client_data_json_b64=reg["client_data_json_b64"],
                expected_challenge_b64url=chal,
                expected_rp_id=rp_id,
                allowed_origins={origin},
                attestation_object_b64=reg["attestation_object_b64"],
                trusted_roots_pem=root_pem,
            )
    hw_ok = verify_webauthn_registration(
        client_data_json_b64=client_data_b64,
        expected_challenge_b64url=chal,
        expected_rp_id=rp_id,
        allowed_origins={origin},
        attestation_object_b64=_att([leaf_cert, inter_cert]),
        trusted_roots_pem=root_pem,
    )
    assert hw_ok["hardware_attestation_verified"] is True
