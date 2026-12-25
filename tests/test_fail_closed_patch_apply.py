from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from veripr.anchor import build_unified_patch
from veripr.diff_parser import load_git_diff
from veripr.github_bridge import apply_approved_patch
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


def _make_repo(tmp_path: Path) -> tuple[Path, Finding]:
    repo = tmp_path / "repo"
    repo.mkdir()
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
    finding = Finding(
        id="f-fc-1",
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
        human_decision="approved",
        human_decision_source="studio_ui",
    )
    finding.approved_patch_hash = compute_patch_hash(finding)
    return repo, finding


def test_apply_refuses_without_verified_docker_sandbox(tmp_path: Path) -> None:
    repo, finding = _make_repo(tmp_path)

    # 1. No sandbox run at all -> refused
    ok, msg = apply_approved_patch(repo, finding, require_authorization=False)
    assert ok is False
    assert "verified docker sandbox" in msg.lower()

    # 2. Unverified sandbox -> refused
    finding.sandbox_verification = SandboxVerificationResult(
        ran=False, ok=False, verification_status="unverified", sandbox_mode="unverified"
    )
    ok, msg = apply_approved_patch(repo, finding, require_authorization=False)
    assert ok is False
    assert "current=unverified" in msg.lower()

    # 3. Partially verified sandbox -> refused
    finding.sandbox_verification = SandboxVerificationResult(
        ran=True, ok=True, verification_status="partially_verified", sandbox_mode="docker"
    )
    ok, msg = apply_approved_patch(repo, finding, require_authorization=False)
    assert ok is False
    assert "partially_verified" in msg.lower()

    # 4. Failed sandbox -> refused EVEN WITH explicit override
    finding.sandbox_verification = SandboxVerificationResult(
        ran=True, ok=False, verification_status="failed", sandbox_mode="docker", summary="pytest failed"
    )
    ok, msg = apply_approved_patch(
        repo,
        finding,
        allow_unverified_override=True,
        override_reason="emergency hotfix attempted despite failure",
        override_actor="alice",
        require_authorization=False,
    )
    assert ok is False
    assert "cannot be overridden" in msg.lower()

    # 5. Unverified + short override reason -> refused
    finding.sandbox_verification = SandboxVerificationResult(
        ran=False, ok=False, verification_status="unverified", sandbox_mode="unverified"
    )
    ok, msg = apply_approved_patch(
        repo, finding, allow_unverified_override=True, override_reason="too short", override_actor="alice", require_authorization=False
    )
    assert ok is False
    assert "at least 12 characters" in msg.lower()

    # 6. Unverified + explicit audited override (>=12 chars) -> succeeds AND records audit
    ok, msg = apply_approved_patch(
        repo,
        finding,
        allow_unverified_override=True,
        override_reason="Docker daemon offline; reviewed tests manually on CI",
        override_actor="alice",
        require_authorization=False,
    )
    assert ok is True
    assert "AUDITED OVERRIDE" in msg
    assert finding.patch_override_audit is not None
    assert finding.patch_override_audit.used is True
    assert finding.patch_override_audit.actor == "alice"
    assert finding.patch_override_audit.sandbox_status_at_override == "unverified"


def test_apply_succeeds_only_with_docker_verified_and_human_approval(tmp_path: Path) -> None:
    repo, finding = _make_repo(tmp_path)
    finding.human_decision = "pending"
    finding.sandbox_verification = SandboxVerificationResult(
        ran=True, ok=True, verification_status="verified", sandbox_mode="docker", checks_run=["py_compile", "unittest"]
    )
    ok, msg = apply_approved_patch(repo, finding, require_authorization=False)
    assert ok is False
    assert "human approval required" in msg.lower()

    finding.human_decision = "approved"
    ok, msg = apply_approved_patch(repo, finding, require_authorization=False)
    assert ok is True
    assert finding.patch_override_audit is None
    assert "return 0 if b == 0 else a / b" in (repo / "calc.py").read_text(encoding="utf-8")


def test_apply_endpoint_blocks_override_on_public_deploy_and_persists_audit(tmp_path: Path, monkeypatch) -> None:
    repo, finding = _make_repo(tmp_path)
    finding.sandbox_verification = SandboxVerificationResult(
        ran=False, ok=False, verification_status="unverified", sandbox_mode="unverified"
    )
    db_path = tmp_path / "apply.db"
    store = VeriPRMemoryStore(db_path)
    store.save_run(
        ReviewRun(
            run_id="run_ov",
            owner_id="local",
            repo_path=str(repo),
            target_label="workspace",
            created_at="2026-12-23T00:00:00Z",
            model="test",
            findings=[finding],
            metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
        )
    )
    auth_obj = store.issue_trusted_patch_authorization(
        owner_id="local",
        run_id="run_ov",
        finding_id="f-fc-1",
        patch_hash=compute_patch_hash(finding),
        ui_source="studio_ui",
        actor="local",
    )
    app = create_app(db_path=db_path)
    client = TestClient(app)

    # Default apply fails closed (409)
    assert client.post("/api/runs/run_ov/findings/f-fc-1/apply", json={"approval_token": auth_obj["approval_token"]}).status_code == 409

    # Explicit override with audit reason + valid approval token succeeds and records audit in SQLite
    ok_res = client.post(
        "/api/runs/run_ov/findings/f-fc-1/apply",
        json={
            "approval_token": auth_obj["approval_token"],
            "allow_unverified_override": True,
            "override_reason": "Emergency fix verified by CI runner",
        },
    )
    assert ok_res.status_code == 200
    saved = store.get_run("run_ov")
    assert saved is not None
    assert saved.findings[0].patch_override_audit is not None
    assert saved.findings[0].patch_override_audit.used is True
    fb = store.list_feedback(str(repo), decision="applied")
    assert any("AUDITED OVERRIDE" in str(item["reason"]) for item in fb)

    # Public deploy blocks override cleanly (403)
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    monkeypatch.setenv("VERIPR_ACCESS_TOKEN", "adm_tok")
    pub_res = client.post(
        "/api/runs/run_ov/findings/f-fc-1/apply",
        headers={"Authorization": "Bearer adm_tok"},
        json={"allow_unverified_override": True, "override_reason": "Attempting override on public deploy"},
    )
    assert pub_res.status_code == 403
