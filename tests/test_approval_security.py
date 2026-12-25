from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from veripr.anchor import build_unified_patch
from veripr.cli import main as cli_main
from veripr.diff_parser import load_git_diff
from veripr.github_bridge import apply_approved_patch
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


def _seed_verified_repo(tmp_path: Path, *, docker_verified: bool = True, owner_id: str = "local") -> tuple[Path, Path, VeriPRMemoryStore, ReviewRun, Finding]:
    repo = tmp_path / f"repo_{owner_id}"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)
    src = repo / "calc.py"
    src.write_text("def div(a, b):\n    return a / b\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    src.write_text("def div(a, b):\n    return a / 0\n", encoding="utf-8")

    diffs, _ = load_git_diff(repo, mode="workspace")
    patch = build_unified_patch(diffs[0], 2, 2, "    return 0 if b == 0 else a / b")
    sb = (
        SandboxVerificationResult(
            ran=True,
            ok=True,
            verification_status="verified",
            sandbox_mode="docker",
            checks_run=["py_compile"],
        )
        if docker_verified
        else SandboxVerificationResult(
            ran=False,
            ok=False,
            verification_status="unverified",
            sandbox_mode="unverified",
        )
    )
    finding = Finding(
        id="f-sec-1",
        path="calc.py",
        title="Zero division",
        content="Divides by zero.",
        existing_code="    return a / 0",
        suggestion_code="    return 0 if b == 0 else a / b",
        patch_diff=patch,
        patch_valid=True,
        anchor=AnchorResult(anchored=True, anchor_side="new_hunk", resolved_path="calc.py", start_line=2, end_line=2),
        eval_verdict=EvalVerdict(faithfulness_score=0.95, groundedness_score=0.95, citation_valid=True, passed=True),
        status="verified",
        human_decision="pending",
        sandbox_verification=sb,
    )
    run = ReviewRun(
        run_id=f"run_sec_{owner_id}",
        owner_id=owner_id,
        repo_path=str(repo),
        target_label="workspace",
        created_at="2026-12-26T00:00:00Z",
        model="test",
        findings=[finding],
        metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
    )
    db_path = tmp_path / "approval_sec.db"
    store = VeriPRMemoryStore(db_path)
    store.save_run(run)
    return db_path, repo, store, run, finding


def _unlock_local_ui(client: TestClient, app) -> None:
    resp = client.post("/api/auth/ui-session", json={"unlock_code": app.state.local_ui_unlock_code})
    assert resp.status_code == 200


def test_direct_api_spoofed_headers_and_secret_non_disclosure(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("VERIPR_API_KEYS", raising=False)
    monkeypatch.delenv("VERIPR_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("VERIPR_PUBLIC_DEPLOY", raising=False)
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    db_path, repo, store, run, finding = _seed_verified_repo(tmp_path)
    app = create_app(db_path=db_path)
    unlock = app.state.local_ui_unlock_code
    assert unlock and len(unlock) >= 20

    with TestClient(app) as client:
        # Unlock code MUST never leak via /api/health, /api/auth/me, or /studio HTML
        assert unlock not in client.get("/api/health").text
        assert unlock not in client.get("/api/auth/me").text
        assert unlock not in client.get("/studio").text

        # Unauthenticated localhost API + spoofed client headers MUST be rejected (403)
        for hdrs in (
            {},
            {"X-VeriPR-Client": "vscode"},
            {"X-VeriPR-Client": "studio"},
            {"X-VeriPR-Client": "studio_ui"},
        ):
            r_ch = client.post(f"/api/runs/{run.run_id}/findings/{finding.id}/approval-challenge", headers=hdrs)
            assert r_ch.status_code == 403, hdrs
            r_dec = client.post(
                f"/api/runs/{run.run_id}/findings/{finding.id}/decision",
                headers=hdrs,
                json={"decision": "approved", "reason": "spoof"},
            )
            assert r_dec.status_code == 403, hdrs

        # Wrong unlock code rejected (401)
        assert client.post("/api/auth/ui-session", json={"unlock_code": "wrong-code"}).status_code == 401

        # Reject/dismiss still works without interactive approval unlock
        r_rej = client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/decision",
            json={"decision": "rejected", "reason": "not relevant"},
        )
        assert r_rej.status_code == 200
        assert store.get_run(run.run_id).findings[0].human_decision == "rejected"  # type: ignore[union-attr]

        # Reset to pending, unlock interactive UI session, then complete real challenge -> apply -> replay rejected
        r_obj = store.get_run(run.run_id)
        assert r_obj is not None
        r_obj.findings[0].human_decision = "pending"
        store.save_run(r_obj)

        _unlock_local_ui(client, app)

        # Missing challenge fields rejected (400)
        assert client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/decision",
            json={"decision": "approved", "reason": "skip challenge"},
        ).status_code == 400

        # Valid challenge -> confirm -> single-use token
        chal = client.post(f"/api/runs/{run.run_id}/findings/{finding.id}/approval-challenge").json()
        # Wrong confirm code rejected (409)
        assert client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/decision",
            json={
                "decision": "approved",
                "challenge_id": chal["challenge_id"],
                "confirm_code": "BADCOD",
                "patch_hash": chal["patch_hash"],
            },
        ).status_code == 409

        dec = client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/decision",
            json={
                "decision": "approved",
                "reason": "Confirmed by human",
                "challenge_id": chal["challenge_id"],
                "confirm_code": chal["confirm_code"],
                "patch_hash": chal["patch_hash"],
            },
        )
        assert dec.status_code == 200
        body = dec.json()
        token = body["approval_token"]
        assert token.startswith("vpra_")
        assert body["findings"][0]["human_decision_source"] == "studio_ui"
        assert body["findings"][0]["approved_patch_hash"] == compute_patch_hash(finding)

        # Replaying the consumed challenge is rejected (409)
        assert client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/decision",
            json={
                "decision": "approved",
                "challenge_id": chal["challenge_id"],
                "confirm_code": chal["confirm_code"],
                "patch_hash": chal["patch_hash"],
            },
        ).status_code == 409

        # Applying without token or with forged token fails closed (409)
        assert client.post(f"/api/runs/{run.run_id}/findings/{finding.id}/apply", json={}).status_code == 409
        assert client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/apply",
            json={"approval_token": "vpra_fake.secret"},
        ).status_code == 409

        # Legitimate apply succeeds once
        ok_apply = client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/apply",
            json={"approval_token": token},
        )
        assert ok_apply.status_code == 200
        assert "return 0 if b == 0 else a / b" in (repo / "calc.py").read_text(encoding="utf-8")

        # Replaying the consumed approval_token is rejected (409)
        replay_apply = client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/apply",
            json={"approval_token": token},
        )
        assert replay_apply.status_code == 409


def test_bearer_api_key_cannot_approve_and_patch_tamper_expiry_cross_binding_rejected(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_API_KEYS", "alice:tok_alice,bob:tok_bob")
    monkeypatch.setenv("VERIPR_DISABLE_RATE_LIMIT", "1")
    db_path, repo, store, run, finding = _seed_verified_repo(tmp_path, owner_id="alice")
    app = create_app(db_path=db_path)

    with TestClient(app) as client:
        # Local UI unlock is disabled when multi-user API keys are configured
        assert client.post("/api/auth/ui-session", json={"unlock_code": "anything"}).status_code == 403

        # Raw Bearer / header API key MUST NOT approve or mint challenges (403)
        assert client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/approval-challenge",
            headers={"Authorization": "Bearer tok_alice", "X-VeriPR-Client": "vscode"},
        ).status_code == 403
        assert client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/decision",
            headers={"X-VeriPR-Token": "tok_alice"},
            json={"decision": "approved"},
        ).status_code == 403

        # Sign in via /api/auth/login (cookie session)
        assert client.post("/api/auth/login", json={"token": "tok_alice"}).status_code == 200
        chal = client.post(f"/api/runs/{run.run_id}/findings/{finding.id}/approval-challenge").json()
        dec = client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/decision",
            json={
                "decision": "approved",
                "challenge_id": chal["challenge_id"],
                "confirm_code": chal["confirm_code"],
                "patch_hash": chal["patch_hash"],
            },
        ).json()
        token = dec["approval_token"]

        # Cross-owner / cross-run / cross-finding validation MUST fail
        _, err_owner = store.validate_patch_authorization(
            token, owner_id="bob", run_id=run.run_id, finding_id=finding.id, patch_hash=chal["patch_hash"]
        )
        assert err_owner
        _, err_run = store.validate_patch_authorization(
            token, owner_id="alice", run_id="run_other", finding_id=finding.id, patch_hash=chal["patch_hash"]
        )
        assert err_run
        _, err_finding = store.validate_patch_authorization(
            token, owner_id="alice", run_id=run.run_id, finding_id="f-other", patch_hash=chal["patch_hash"]
        )
        assert err_finding

        # 1-byte patch modification invalidates approval
        tampered_run = store.get_run(run.run_id, owner_id="alice")
        assert tampered_run is not None
        tampered_run.findings[0].patch_diff += " "
        store.save_run(tampered_run)
        tamper_res = client.post(
            f"/api/runs/{run.run_id}/findings/{finding.id}/apply",
            json={"approval_token": token},
        )
        assert tamper_res.status_code == 409
        assert "hash mismatch" in tamper_res.json()["detail"].lower()

        # Expired authorization token rejected
        fresh_approved = store.get_run(run.run_id, owner_id="alice")
        assert fresh_approved is not None
        approved_f = fresh_approved.findings[0]
        approved_f.patch_diff = finding.patch_diff
        expired_iso = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
        with store._session() as conn:
            conn.execute("UPDATE patch_authorizations SET expires_at = ?", (expired_iso,))
        ok_exp, msg_exp = apply_approved_patch(
            repo,
            approved_f,
            approval_token=token,
            memory=store,
            owner_id="alice",
            run_id=run.run_id,
            require_authorization=True,
        )
        assert ok_exp is False
        assert "expired" in msg_exp.lower()


def test_cli_and_mcp_cannot_manufacture_approval(tmp_path: Path, capsys) -> None:
    db_path, repo, store, run, finding = _seed_verified_repo(tmp_path)

    # CLI decide --decision approved refused unconditionally
    rc_dec = cli_main(["--db", str(db_path), "decide", run.run_id, finding.id, "--decision", "approved"])
    assert rc_dec == 2
    assert "refusing scripted cli approval" in capsys.readouterr().err.lower()
    assert store.get_run(run.run_id).findings[0].human_decision == "pending"  # type: ignore[union-attr]

    # CLI apply-patch --approve refused unconditionally
    rc_app = cli_main(["--db", str(db_path), "apply-patch", run.run_id, finding.id, "--approve"])
    assert rc_app == 2
    assert "disabled" in capsys.readouterr().err.lower()

    # CLI apply-patch without token refused
    rc_no_tok = cli_main(["--db", str(db_path), "apply-patch", run.run_id, finding.id])
    assert rc_no_tok == 1
    assert "approval" in capsys.readouterr().err.lower()

    # MCP decide approval refused AND apply without token refused
    mcp = McpServer(db_path=db_path)
    m_dec = mcp.handle_message({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "veripr_decide_finding", "arguments": {"run_id": run.run_id, "finding_id": finding.id, "decision": "approved"}},
    })
    assert m_dec is not None and m_dec["result"]["isError"] is True
    payload = json.loads(m_dec["result"]["content"][0]["text"])
    assert "cli_hint" not in payload
    assert payload["requires_human_approval"] is True

    m_app = mcp.handle_message({
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "veripr_apply_patch", "arguments": {"run_id": run.run_id, "finding_id": finding.id}},
    })
    assert m_app is not None and m_app["result"]["isError"] is True
