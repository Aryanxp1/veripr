from __future__ import annotations

import re
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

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
    (repo / "tests").mkdir()
    (repo / "tests" / "test_mod.py").write_text(
        "from mod import x\n\ndef test_x_nonzero_div():\n    assert x() == 0\n",
        encoding="utf-8",
    )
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

    # Unlock interactive UI session -> enroll WebAuthn passkey -> challenge -> sign (UV=1) -> verify in Docker-only sandbox
    from tests._step_up_helpers import FakeWebAuthnAuthenticator, enroll_webauthn_on_client

    unlock_res = client.post("/api/auth/ui-session", json={"unlock_code": app.state.local_ui_unlock_code})
    assert unlock_res.status_code == 200
    wa = FakeWebAuthnAuthenticator()
    enroll_webauthn_on_client(client, wa)
    chal_res = client.post("/api/runs/run_hitl_1/findings/f-001/approval-challenge")
    assert chal_res.status_code == 200
    chal = chal_res.json()
    approved = client.post(
        "/api/runs/run_hitl_1/findings/f-001/decision",
        json={
            "decision": "approved",
            "reason": "Confirmed bug",
            "challenge_id": chal["challenge_id"],
            "patch_hash": chal["patch_hash"],
            "approval_proof": wa.assertion_proof(chal["canonical_message"]),
        },
    )
    assert approved.status_code == 200
    approval_token = approved.json()["approval_token"]

    sandbox_res = client.post("/api/runs/run_hitl_1/findings/f-001/verify-sandbox")
    assert sandbox_res.status_code == 200
    sb_payload = sandbox_res.json()["result"]
    assert sb_payload["verification_status"] in {"verified", "partially_verified", "unverified"}
    if sb_payload["sandbox_mode"] == "docker":
        assert sb_payload["ran"] is True
        assert sandbox_res.json()["ok"] is True
    else:
        assert sb_payload["ran"] is False
        assert sb_payload["verification_status"] == "unverified"
    wt_list = subprocess.run(["git", "worktree", "list"], cwd=str(repo), capture_output=True, text=True, check=True).stdout
    assert len([ln for ln in wt_list.splitlines() if ln.strip()]) == 1

    applied = client.post(
        "/api/runs/run_hitl_1/findings/f-001/apply",
        json={"approval_token": approval_token},
    )
    if sb_payload["sandbox_mode"] == "docker":
        assert applied.status_code == 200
        assert "return 0" in f.read_text(encoding="utf-8")
    else:
        assert applied.status_code == 409
        overridden = client.post(
            "/api/runs/run_hitl_1/findings/f-001/apply",
            json={
                "approval_token": approval_token,
                "allow_unverified_override": True,
                "override_reason": "Docker daemon offline in local test",
            },
        )
        assert overridden.status_code == 200
        assert "return 0" in f.read_text(encoding="utf-8")


def test_viewer_replica_endpoints_compare_and_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setattr("veripr.evaluation._select_eval_engine", lambda: ("local", None, False))
    db_path = tmp_path / "viewer.db"
    store = VeriPRMemoryStore(db_path)
    repo_a = str(tmp_path / "repo-a")
    repo_b = str(tmp_path / "repo-b")

    run_1 = ReviewRun(
        run_id="run_cmp_1",
        repo_path=repo_a,
        target_label="workspace vs HEAD",
        created_at="2026-12-22T01:00:00Z",
        model="gpt-4o-mini",
        findings=[
            Finding(
                id="f-old-resolved",
                path="app.py",
                title="Resolved bug",
                content="Was fixed before run 2.",
                category="bug",
                severity="high",
                existing_code="return 1 / 0",
                status="verified",
            ),
            Finding(
                id="f-persist",
                path="app.py",
                title="Persisting bug",
                content="Still present in run 2.",
                category="security",
                severity="critical",
                existing_code="eval(user_input)",
                status="verified",
            ),
        ],
        metrics=ReviewMetrics(files_changed=1, total_candidates=2, verified_count=2, avg_faithfulness=0.92),
    )
    run_2 = ReviewRun(
        run_id="run_cmp_2",
        repo_path=repo_a,
        target_label="workspace vs HEAD",
        created_at="2026-12-22T02:00:00Z",
        model="gpt-4o-mini",
        findings=[
            Finding(
                id="f-persist-2",
                path="app.py",
                title="Persisting bug",
                content="Still present in run 2.",
                category="security",
                severity="critical",
                existing_code="eval(user_input)",
                status="verified",
            ),
            Finding(
                id="f-new",
                path="db.py",
                title="New SQL injection",
                content="Unsanitized SQL query.",
                category="security",
                severity="critical",
                existing_code="cur.execute(f'SELECT * FROM u WHERE id={uid}')",
                suggestion_code="cur.execute('SELECT * FROM u WHERE id=?', (uid,))",
                status="verified",
            ),
            Finding(
                id="f-quar",
                path="db.py",
                title="Hallucinated helper",
                content="Mentions nonexistent helper.",
                status="quarantined_ungrounded",
                filter_reason="Quoted snippet not found in diff",
            ),
        ],
        metrics=ReviewMetrics(
            files_changed=2,
            total_candidates=3,
            verified_count=2,
            quarantined_ungrounded=1,
            avg_faithfulness=0.89,
        ),
    )
    run_other = ReviewRun(
        run_id="run_other_repo",
        repo_path=repo_b,
        target_label="workspace vs HEAD",
        created_at="2026-12-22T03:00:00Z",
        model="gpt-4o-mini",
    )

    store.save_run(run_1)
    store.save_run(run_2)
    store.save_run(run_other)

    client = TestClient(create_app(db_path=db_path))

    # Company portal SPA routes & built Vite/Three.js assets serve cleanly (including /docs without Swagger collision)
    for route in ("/", "/features", "/benchmark", "/docs", "/docs/quickstart", "/blog", "/studio"):
        page_res = client.get(route)
        assert page_res.status_code == 200, route
        assert "VeriPR" in page_res.text
        assert "/assets/" in page_res.text
        assert "SwaggerUIBundle" not in page_res.text

    assert client.get("/api/docs").status_code == 200

    html_res = client.get("/")
    asset_paths = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html_res.text)
    assert asset_paths
    for asset in (*asset_paths, "/favicon.svg", "/static/style.css", "/static/icons/logo.svg"):
        res = client.get(asset)
        assert res.status_code == 200, asset

    # Unknown API routes stay 404 (not caught by SPA fallback)
    assert client.get("/api/does-not-exist").status_code == 404

    # Live verification gate benchmark API executes cleanly
    bench = client.get("/api/benchmark")
    assert bench.status_code == 200
    assert bench.json()["veripr_true_positives_kept"] == 12
    assert bench.json()["veripr_false_positives_leaked"] == 0
    assert bench.json()["veripr_hallucinations_caught"] == 12
    assert len(bench.json()["ablation"]) == 3

    # Repositories grouping endpoint
    repos = client.get("/api/repos").json()
    assert len(repos) == 2
    repo_a_entry = next(r for r in repos if r["repo_name"] == "repo-a")
    assert repo_a_entry["session_count"] == 2
    assert repo_a_entry["latest_run_id"] == "run_cmp_2"

    # Repo sessions endpoint links previous_run_id
    sess_payload = client.get(f"/api/repos/{repo_a_entry['repo_id']}/sessions").json()
    assert sess_payload["sessions"][0]["run_id"] == "run_cmp_2"
    assert sess_payload["sessions"][0]["previous_run_id"] == "run_cmp_1"

    # Compare endpoint classifies New, Persisting, and Resolved cleanly
    cmp_res = client.get("/api/compare", params={"before": "run_cmp_1", "after": "run_cmp_2"})
    assert cmp_res.status_code == 200
    buckets = {b["key"]: b["findings"] for b in cmp_res.json()["buckets"]}
    assert [f["title"] for f in buckets["new"]] == ["New SQL injection"]
    assert [f["title"] for f in buckets["persisting"]] == ["Persisting bug"]
    assert [f["title"] for f in buckets["resolved"]] == ["Resolved bug"]

    # Cross-repo comparison is rejected cleanly
    cross = client.get("/api/compare", params={"before": "run_cmp_1", "after": "run_other_repo"})
    assert cross.status_code == 400

    # Standalone offline export works and contains inline stylesheet + findings
    export_res = client.get("/api/runs/run_cmp_2/export")
    assert export_res.status_code == 200
    assert "attachment;" in export_res.headers.get("content-disposition", "")
    assert "New SQL injection" in export_res.text
    assert "<style>" in export_res.text
