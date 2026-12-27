from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

from veripr.cli import main as cli_main
from veripr.models import AnchorResult, EvalVerdict, Finding, ObservationRecord, ReviewMetrics, ReviewRun
from veripr.reporting import render_github_step_summary


def _sample_run(repo_path: str) -> ReviewRun:
    return ReviewRun(
        run_id="run_action_01",
        repo_path=repo_path,
        target_label="PR #42",
        created_at="2026-12-25T10:00:00+00:00",
        model="gemini-3.5-flash-lite",
        observations=[
            ObservationRecord(
                obs_id="obs-000001",
                tool_name="read_repo_file",
                target="api/orders.py",
                summary="Read orders handler",
                excerpt="query = f'SELECT * FROM orders WHERE id={oid}'",
            )
        ],
        findings=[
            Finding(
                id="f-1",
                path="api/orders.py",
                title="SQL injection via f-string",
                content="Interpolates user input directly into SQL.",
                category="security",
                severity="critical",
                status="verified",
                citations=["obs-000001"],
                patch_valid=True,
                anchor=AnchorResult(anchored=True, resolved_path="api/orders.py", start_line=12, end_line=12),
                eval_verdict=EvalVerdict(passed=True, engine="turing", check_label="turing", turing_used=True),
            ),
            Finding(
                id="f-2",
                path="api/orders.py",
                title="Phantom symbol bug",
                content="Calls nonexistent foo().",
                category="bug",
                severity="high",
                status="quarantined_ungrounded",
                filter_reason="Verbatim quote not found in file",
            ),
        ],
        metrics=ReviewMetrics(files_changed=1, total_candidates=2, verified_count=1, total_tokens=1200, duration_ms=450.0),
    )


def test_action_yml_is_valid_and_keeps_secrets_in_env() -> None:
    root = Path(__file__).resolve().parents[1]
    raw = (root / "action.yml").read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert data["runs"]["using"] == "composite"
    for key in ("api-key", "fail-on", "sarif-file", "upload-sarif", "post-pr-comment"):
        assert key in data["inputs"]
    for key in ("run-id", "verified-count", "quarantined-count", "sarif-path"):
        assert key in data["outputs"]

    review_step = next(s for s in data["runs"]["steps"] if s.get("id") == "review")
    assert review_step["env"]["VERIPR_API_KEY"] == "${{ inputs.api-key }}"
    assert "${{ inputs.api-key }}" not in review_step["run"]
    assert "${{ inputs.fi-api-key }}" not in review_step["run"]
    assert "${{ inputs.fi-secret-key }}" not in review_step["run"]
    assert "--step-summary" in review_step["run"]


def test_pre_commit_hooks_yaml_is_valid() -> None:
    root = Path(__file__).resolve().parents[1]
    hooks = yaml.safe_load((root / ".pre-commit-hooks.yaml").read_text(encoding="utf-8"))
    assert isinstance(hooks, list) and len(hooks) >= 2
    ids = {h["id"] for h in hooks}
    assert "veripr-staged" in ids
    assert "veripr-staged-critical" in ids
    for h in hooks:
        assert h["language"] == "python"
        assert h["pass_filenames"] is False
        assert "pre-commit" in h["stages"]


def test_render_github_step_summary_contains_verified_and_quarantined() -> None:
    md = render_github_step_summary(_sample_run("/tmp/repo"))
    assert "## VeriPR Grounded Review Summary" in md
    assert "SQL injection via f-string" in md
    assert "`turing`" in md
    assert "`[[obs-000001]]`" in md
    assert "api/orders.py:L12" in md
    assert "**Blocked hallucinations (1):**" in md
    assert "`quarantined_ungrounded`: 1" in md


def test_install_hook_chains_backup_is_idempotent_and_uninstalls(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "--local", "core.hooksPath", ".git/hooks"], cwd=str(repo), check=True, capture_output=True)
    hooks_dir = repo / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook = hooks_dir / "pre-commit"
    original_content = "#!/bin/sh\necho custom-hook\n"
    hook.write_text(original_content, encoding="utf-8")

    rc = cli_main(["install-hook", "--repo", str(repo), "--fail-on", "critical", "--json"])
    assert rc == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["action"] == "installed"
    backup = hooks_dir / "pre-commit.veripr.bak"
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == original_content
    installed_text = hook.read_text(encoding="utf-8")
    assert "pre-commit.veripr.bak" in installed_text
    assert '--fail-on "critical"' in installed_text

    # Idempotent re-install must preserve original backup
    rc2 = cli_main(["install-hook", "--repo", str(repo), "--fail-on", "high", "--json"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["action"] == "updated"
    assert backup.read_text(encoding="utf-8") == original_content
    assert '--fail-on "high"' in hook.read_text(encoding="utf-8")

    # Uninstall restores original hook cleanly
    rc3 = cli_main(["install-hook", "--repo", str(repo), "--uninstall", "--json"])
    assert rc3 == 0
    out3 = json.loads(capsys.readouterr().out)
    assert out3["action"] == "restored_backup"
    assert not backup.exists()
    assert hook.read_text(encoding="utf-8") == original_content


def test_review_step_summary_flag_writes_file(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@veripr.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "VeriPR"], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    summary_file = tmp_path / "step_summary.md"
    run = _sample_run(str(repo))

    class _FakeAgent:
        def __init__(self, **_kw):
            pass

        def review_repository(self, *_a, **_kw):
            return run

    monkeypatch.setattr("veripr.cli.VeriPRAgent", _FakeAgent)
    rc = cli_main(
        [
            "--db",
            str(tmp_path / "cli.db"),
            "review",
            "--repo",
            str(repo),
            "--step-summary",
            str(summary_file),
            "--json",
        ]
    )
    assert rc == 0
    assert summary_file.is_file()
    content = summary_file.read_text(encoding="utf-8")
    assert "VeriPR Grounded Review Summary" in content
    assert "SQL injection via f-string" in content


def test_ci_verified_pr_comment_and_action_range_mode() -> None:
    from veripr.github_bridge import format_pr_review_markdown

    run = _sample_run("/tmp/repo")
    # Default mode requires human approval (fail-closed)
    assert format_pr_review_markdown(run.findings) == ""
    # Explicit CI mode posts verified findings with check label and blocked count
    ci_md = format_pr_review_markdown(run.findings, include_verified_pending=True)
    assert "CI Verified Findings" in ci_md
    assert "Check:** `turing`" in ci_md
    assert "1 ungrounded candidate(s) automatically blocked" in ci_md

    root = Path(__file__).resolve().parents[1]
    action_text = (root / "action.yml").read_text(encoding="utf-8")
    assert "PR_BASE_SHA" in action_text
    assert "PR_HEAD_SHA" in action_text
    assert "--ci-verified" in action_text


def test_all_github_actions_pinned_to_commit_shas() -> None:
    import re

    sha_re = re.compile(r"^[0-9a-f]{40}$")
    root = Path(__file__).resolve().parents[1]
    checked = 0

    def _walk(node: object, rel: str) -> None:
        nonlocal checked
        if isinstance(node, dict):
            uses = node.get("uses")
            if isinstance(uses, str) and not uses.startswith("./"):
                assert "@" in uses, f"{rel}: uses missing @ref: {uses}"
                _, ref = uses.rsplit("@", 1)
                assert sha_re.match(ref), f"{rel}: action not pinned to 40-hex commit SHA: {uses}"
                checked += 1
            for val in node.values():
                _walk(val, rel)
        elif isinstance(node, list):
            for item in node:
                _walk(item, rel)

    for rel in (
        ".github/workflows/ci.yml",
        ".github/workflows/release-desktop-mobile.yml",
        "action.yml",
    ):
        doc = yaml.safe_load((root / rel).read_text(encoding="utf-8"))
        _walk(doc, rel)
    assert checked >= 15
