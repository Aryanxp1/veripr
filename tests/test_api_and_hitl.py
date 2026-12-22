from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from veripr.anchor import build_unified_patch
from veripr.diff_parser import load_git_diff
from veripr.memory import VeriPRMemoryStore
from veripr.models import AnchorResult, EvalVerdict, Finding, ReviewMetrics, ReviewRun
from veripr.server import create_app


def test_server_host_guard_and_hitl_patch_gate(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)

    f = repo / "mod.py"
    f.write_text("def x():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    f.write_text("def x():\n    return 1 / 0\n", encoding="utf-8")

    diffs, label = load_git_diff(repo, mode="workspace")
    patch = build_unified_patch(diffs[0], 2, 2, "    return 0")

    db_path = tmp_path / "ui.db"
    store = VeriPRMemoryStore(db_path)
    run = ReviewRun(
        run_id="run_hitl_1",
        repo_path=str(repo),
        target_label=label,
        created_at="2026-12-22T00:00:00Z",
        model="test",
        diff_files=diffs,
        findings=[
            Finding(
                id="f-001",
                path="mod.py",
                title="Zero division",
                content="Division by zero.",
                existing_code="    return 1 / 0",
                suggestion_code="    return 0",
                patch_diff=patch,
                patch_valid=True,
                citations=["obs-000001"],
                anchor=AnchorResult(anchored=True, anchor_side="new_hunk", resolved_path="mod.py", start_line=2, end_line=2),
                eval_verdict=EvalVerdict(faithfulness_score=0.95, groundedness_score=0.95, citation_valid=True, passed=True),
                status="verified",
                human_decision="pending",
            )
        ],
        metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
    )
    store.save_run(run)

    app = create_app(db_path=db_path)
    client = TestClient(app)

    # DNS rebinding Host guard check
    blocked = client.get("/api/health", headers={"Host": "evil.attacker.com"})
    assert blocked.status_code == 403

    ok_health = client.get("/api/health")
    assert ok_health.status_code == 200
    assert "Content-Security-Policy" in ok_health.headers

    # Cannot apply patch before human approval
    early_apply = client.post("/api/runs/run_hitl_1/findings/f-001/apply")
    assert early_apply.status_code == 409

    # Cannot post to GitHub before human approval
    early_gh = client.post("/api/runs/run_hitl_1/post-github", json={"pr_ref": "org/repo#1"})
    assert early_gh.status_code == 409

    # Approve finding -> apply succeeds cleanly
    approved = client.post(
        "/api/runs/run_hitl_1/findings/f-001/decision",
        json={"decision": "approved", "reason": "Confirmed bug"},
    )
    assert approved.status_code == 200

    applied = client.post("/api/runs/run_hitl_1/findings/f-001/apply")
    assert applied.status_code == 200
    assert "return 0" in f.read_text(encoding="utf-8")
