from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from veripr.anchor import validate_patch_targets
from veripr.diff_parser import is_sensitive_repo_path, load_git_diff, load_scan_files, validate_git_ref
from veripr.github_bridge import apply_approved_patch, parse_pr_reference, validate_owner_repo
from veripr.memory import VeriPRMemoryStore
from veripr.models import AnchorResult, EvalVerdict, Finding, ReviewMetrics, ReviewRun, compute_patch_hash
from veripr.observatory_proxy import create_observatory_proxy_app
from veripr.rules import TeamRuleEngine
from veripr.sandbox import verify_patch_in_sandbox
from veripr.server import create_app
from veripr.tools import ObservationLedger, RepoToolchain
from veripr.trajectory import sanitize_branch_name, validate_readonly_sql


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "sec@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "SecTest"], cwd=str(repo), check=True)


def test_git_ref_and_github_slug_validation(tmp_path: Path) -> None:
    for bad_ref in ("", "--output=/tmp/pwn", "-x", "HEAD;rm -rf /", "main..evil", "HEAD@{0}"):
        with pytest.raises(ValueError):
            validate_git_ref(bad_ref)

    assert validate_git_ref("HEAD~1") == "HEAD~1"
    assert validate_git_ref("feature/auth-v2.1") == "feature/auth-v2.1"

    repo = tmp_path / "gitref_repo"
    _init_repo(repo)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    with pytest.raises(ValueError):
        load_git_diff(repo, mode="range", base_ref="--output=evil.txt", head_ref="HEAD")
    with pytest.raises(ValueError):
        load_git_diff(repo, mode="commit", commit="--format=evil")

    for bad_slug in ("../evil/repo", "owner/..repo", "-flag/repo", "owner/-repo", "a/b/c", "./repo"):
        with pytest.raises(ValueError):
            validate_owner_repo(bad_slug)

    assert validate_owner_repo("Aryanxp1/veripr.git") == "Aryanxp1/veripr"
    assert parse_pr_reference("https://github.com/Aryanxp1/veripr/pull/42") == ("Aryanxp1/veripr", "42")
    with pytest.raises(ValueError):
        parse_pr_reference("../evil/repo#1")


def test_sensitive_file_blocking_and_grep_flag_safety(tmp_path: Path) -> None:
    repo = tmp_path / "secrets_repo"
    _init_repo(repo)
    (repo / "app.py").write_text("def greet():\n    return '--version'\n", encoding="utf-8")
    (repo / ".env").write_text("API_KEY=super-secret-value\n", encoding="utf-8")
    (repo / ".env.local").write_text("SECRET=should-not-leak\n", encoding="utf-8")
    (repo / ".env.example").write_text("API_KEY=your-key-here\n", encoding="utf-8")
    (repo / "prod.pem").write_text("-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    assert is_sensitive_repo_path(".env") is True
    assert is_sensitive_repo_path(".env.production") is True
    assert is_sensitive_repo_path("certs/prod.pem") is True
    assert is_sensitive_repo_path(".git/config") is True
    assert is_sensitive_repo_path(".env.example") is False
    assert is_sensitive_repo_path("app.py") is False

    scanned, _ = load_scan_files(repo)
    scanned_paths = {df.display_path for df in scanned}
    assert "app.py" in scanned_paths
    assert ".env" not in scanned_paths
    assert ".env.local" not in scanned_paths
    assert "prod.pem" not in scanned_paths

    ledger = ObservationLedger()
    tc = RepoToolchain(repo, scanned, TeamRuleEngine(repo), ledger)

    env_res = tc.read_repo_file(".env")
    assert "super-secret-value" not in env_res
    assert "blocked" in env_res.lower()

    git_cfg = tc.read_repo_file(".git/config")
    assert "blocked" in git_cfg.lower()

    # Query starting with '-' must be treated as literal string via `-e`, not a git CLI flag
    grep_dash = tc.search_codebase("--version")
    assert "app.py" in grep_dash
    assert "super-secret-value" not in tc.search_codebase("API_KEY")

    bad_glob = tc.search_codebase("greet", glob="--open-files-in-pager=calc")
    assert "invalid glob" in bad_glob.lower()


def test_patch_target_containment_in_sandbox_and_apply(tmp_path: Path) -> None:
    repo = tmp_path / "patch_repo"
    _init_repo(repo)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "other.py").write_text("y = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    evil_git_patch = (
        "--- a/.git/config\n"
        "+++ b/.git/config\n"
        "@@ -1,1 +1,2 @@\n"
        " [core]\n"
        "+\tfsmonitor = evil\n"
    )
    ok, _ = validate_patch_targets(evil_git_patch, allowed_path="app.py")
    assert ok is False

    wrong_file_patch = (
        "--- a/other.py\n"
        "+++ b/other.py\n"
        "@@ -1,1 +1,1 @@\n"
        "-y = 1\n"
        "+y = 999\n"
    )
    ok_wrong, msg_wrong = validate_patch_targets(wrong_file_patch, allowed_path="app.py")
    assert ok_wrong is False
    assert "other.py" in msg_wrong

    finding = Finding(
        id="f-evil",
        path="app.py",
        title="Malicious patch target mismatch",
        content="Tries to patch other.py instead of app.py.",
        existing_code="x = 1",
        suggestion_code="x = 2",
        patch_diff=wrong_file_patch,
        patch_valid=True,
        anchor=AnchorResult(anchored=True, anchor_side="new_hunk", resolved_path="app.py", start_line=1, end_line=1),
        eval_verdict=EvalVerdict(faithfulness_score=0.95, groundedness_score=0.95, citation_valid=True, passed=True),
        status="verified",
        human_decision="approved",
        human_decision_source="studio_ui",
    )
    finding.approved_patch_hash = compute_patch_hash(finding)

    sb = verify_patch_in_sandbox(repo, finding)
    assert sb.ok is False
    assert sb.ran is False

    applied_ok, applied_msg = apply_approved_patch(repo, finding, require_authorization=False)
    assert applied_ok is False
    assert "other.py" in applied_msg
    assert (repo / "other.py").read_text(encoding="utf-8") == "y = 1\n"


def test_sql_comment_smuggling_branch_names_and_proxy_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # SQL validator hardening: block comments & destructive verbs while keeping ATQL presets working
    for good_sql in (
        "SELECT trace_id FROM spans WHERE name != 'a--b' LIMIT 5",
        "SHOW TABLES",
        "MINE DPO PAIRS MIN_MARGIN 0.3",
        "STATS",
    ):
        ok, _ = validate_readonly_sql(good_sql)
        assert ok is True, good_sql

    for bad_sql in (
        "SELECT 1 /* comment */",
        "SELECT 1 -- trailing comment",
        "COPY spans TO '/tmp/out.csv'",
        "EXPORT DATABASE '/tmp/dump'",
        "PRAGMA table_info('spans')",
        "SHOW TABLES; DROP TABLE spans",
        "DIFF TRAJECTORIES 'a' VS 'b' DELETE",
    ):
        ok, _ = validate_readonly_sql(bad_sql)
        assert ok is False, bad_sql

    assert sanitize_branch_name("cf/strict-rules") == "cf/strict-rules"
    for bad_branch in ("../admin", "cf//double", "/leading", "bad branch"):
        with pytest.raises(ValueError):
            sanitize_branch_name(bad_branch)

    # Set up test server + store with a finding for line-diff & export verification
    db_path = tmp_path / "sec.db"
    store = VeriPRMemoryStore(db_path)
    run = ReviewRun(
        run_id="run_sec_1",
        repo_path=str(tmp_path),
        target_label="workspace vs HEAD",
        created_at="2026-12-23T00:00:00Z",
        model="test",
        findings=[
            Finding(
                id="f-diff-1",
                path="app.py",
                title="SQLi",
                content="Use parameterized query.",
                existing_code="q = f'SELECT * FROM t WHERE id={uid}'\nreturn cur.execute(q)",
                suggestion_code="q = 'SELECT * FROM t WHERE id=?'\nreturn cur.execute(q, (uid,))",
                status="verified",
            )
        ],
        metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
    )
    store.save_run(run)

    client = TestClient(create_app(db_path=db_path))

    # 1. Line diff contract matches compute_line_diff (type + content)
    ld_res = client.get("/api/runs/run_sec_1/findings/f-diff-1/line-diff")
    assert ld_res.status_code == 200
    rows = ld_res.json()
    assert any(r["type"] == "deleted" and "f'SELECT" in r["content"] for r in rows)
    assert any(r["type"] == "added" and "id=?" in r["content"] for r in rows)

    # 2. Export HTML embeds the updated VeriPR shield-V logo (not old eye icon)
    exp_res = client.get("/api/runs/run_sec_1/export")
    assert exp_res.status_code == 200
    assert "veripr-shield-v" in exp_res.text

    # 3. /api/v1/* proxy allowlist blocks admin/lake/drop/DELETE and mutating SQL
    assert client.post("/api/v1/admin/backup", json={}).status_code == 403
    assert client.post("/api/v1/branches/drop", json={"name": "main"}).status_code == 403
    assert client.get("/api/v1/lake/export").status_code == 403
    assert client.delete("/api/v1/stats").status_code == 403
    assert client.post("/api/v1/query", json={"query": "DROP TABLE spans"}).status_code == 400
    assert client.post("/api/v1/query", json={"query": "SELECT 1 /* x */"}).status_code == 400

    # 4. Cross-origin CSRF guard on server.py and observatory_proxy.py
    csrf_main = client.post(
        "/api/trajectdb/query",
        headers={"Origin": "https://evil.attacker.example"},
        json={"sql": "SELECT 1"},
    )
    assert csrf_main.status_code == 403

    obs_client = TestClient(create_observatory_proxy_app(upstream_url="http://127.0.0.1:59999"))
    assert obs_client.get("/", headers={"Host": "evil.attacker.example"}).status_code == 403
    assert obs_client.post(
        "/api/v1/query",
        headers={"Origin": "https://evil.attacker.example"},
        json={"query": "SELECT 1"},
    ).status_code == 403
    ui_res = obs_client.get("/")
    assert ui_res.status_code == 200
    assert ui_res.headers.get("x-frame-options") == "DENY"

    # 5. Public deploy (RENDER) fails closed: unauthenticated -> 401; authenticated host path/admin -> 403
    monkeypatch.setenv("RENDER", "true")
    blocked_unauth = client.post("/api/review/preview", json={"repo_path": str(tmp_path), "mode": "scan"})
    assert blocked_unauth.status_code == 401
    assert client.post("/api/v1/admin/compact", json={}).status_code == 401

    # 6. VERIPR_ACCESS_TOKEN gates API calls cleanly; valid bearer still hits 403 local path & admin policies
    monkeypatch.setenv("VERIPR_ACCESS_TOKEN", "top-secret-token-123")
    unauth = client.post("/api/review/preview", json={"repo_path": str(tmp_path)})
    assert unauth.status_code == 401
    # Valid bearer token passes auth gate (then hits 403 local path policy cleanly)
    authed = client.post(
        "/api/review/preview",
        headers={"Authorization": "Bearer top-secret-token-123"},
        json={"repo_path": str(tmp_path)},
    )
    assert authed.status_code == 403
    assert client.post(
        "/api/v1/admin/compact",
        headers={"Authorization": "Bearer top-secret-token-123"},
        json={},
    ).status_code == 403
