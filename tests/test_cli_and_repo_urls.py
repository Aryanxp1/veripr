from __future__ import annotations

import json
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from veripr.cli import main as cli_main
from veripr.diff_parser import load_git_diff
from veripr.github_bridge import parse_pr_reference, resolve_target_input
from veripr.memory import VeriPRMemoryStore
from veripr.models import AnchorResult, EvalVerdict, Finding, ReviewMetrics, ReviewRun
from veripr.server import create_app


def test_parse_github_pr_and_resolve_local_and_invalid_targets(tmp_path: Path) -> None:
    repo, pr = parse_pr_reference("https://github.com/Aryanxp1/veripr/pull/42")
    assert (repo, pr) == ("Aryanxp1/veripr", "42")

    local_repo = tmp_path / "local"
    local_repo.mkdir()
    resolved, pr_out, is_remote = resolve_target_input(str(local_repo))
    assert resolved == local_repo.resolve()
    assert pr_out is None
    assert is_remote is False

    # Missing local folder raises clear ValueError instead of WinError 267 later
    missing = tmp_path / "does_not_exist"
    try:
        resolve_target_input(str(missing))
    except ValueError as exc:
        assert "does not exist" in str(exc)
    else:
        raise AssertionError("Expected ValueError for missing directory")


def test_scan_mode_and_cli_full_workflow(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "demo_repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)
    (repo / "app.py").write_text("def run_sql(cur, uid):\n    cur.execute(f'SELECT * FROM t WHERE id={uid}')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=str(repo), check=True, capture_output=True)

    # Auto / scan mode finds files even when working tree is clean after initial commit
    files, label = load_git_diff(repo, mode="auto")
    assert len(files) == 1
    assert files[0].display_path == "app.py"
    assert label.startswith("scan:")

    db_path = tmp_path / "cli.db"
    store = VeriPRMemoryStore(db_path)
    r1 = ReviewRun(
        run_id="run_cli_1",
        repo_path=str(repo),
        target_label=label,
        created_at="2026-12-22T01:00:00Z",
        model="nvidia/nemotron-3.5-lightning:free",
        diff_files=files,
        findings=[
            Finding(
                id="f-001",
                path="app.py",
                title="SQL injection",
                content="Interpolated query.",
                existing_code="    cur.execute(f'SELECT * FROM t WHERE id={uid}')",
                citations=["obs-000001"],
                anchor=AnchorResult(anchored=True, anchor_side="new_hunk", resolved_path="app.py", start_line=2, end_line=2),
                eval_verdict=EvalVerdict(faithfulness_score=0.9, groundedness_score=0.9, citation_valid=True, passed=True),
                status="verified",
            )
        ],
        metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
    )
    r2 = ReviewRun(
        run_id="run_cli_2",
        repo_path=str(repo),
        target_label="scan: repository (1 files)",
        created_at="2026-12-22T02:00:00Z",
        model="nvidia/nemotron-3.5-lightning:free",
        diff_files=files,
        findings=[],
        metrics=ReviewMetrics(files_changed=1, total_candidates=0, verified_count=0),
    )
    store.save_run(r1)
    store.save_run(r2)

    # CLI dry-run review preview works cleanly
    assert cli_main(["--db", str(db_path), "review", "--repo", str(repo), "--dry-run"]) == 0
    preview_out = json.loads(capsys.readouterr().out)
    assert preview_out["files_count"] == 1

    # CLI repos / sessions list / show / compare / export / decide
    assert cli_main(["--db", str(db_path), "repos", "--json"]) == 0
    repos_out = json.loads(capsys.readouterr().out)
    assert len(repos_out) == 1 and repos_out[0]["session_count"] == 2

    assert cli_main(["--db", str(db_path), "sessions", "list", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2

    assert cli_main(["--db", str(db_path), "sessions", "show", "run_cli_1", "--evidence", "--spans"]) == 0
    assert "SQL injection" in capsys.readouterr().out

    assert cli_main(["--db", str(db_path), "sessions", "compare", "run_cli_1", "run_cli_2", "--json"]) == 0
    cmp_json = json.loads(capsys.readouterr().out)
    resolved = next(b for b in cmp_json["buckets"] if b["key"] == "resolved")
    assert len(resolved["findings"]) == 1

    export_file = tmp_path / "cli_export.html"
    assert cli_main(["--db", str(db_path), "sessions", "export", "run_cli_1", "--out", str(export_file)]) == 0
    capsys.readouterr()
    assert export_file.is_file() and "SQL injection" in export_file.read_text(encoding="utf-8")

    # CLI scripted approval MUST be refused; rejection/dismissal works
    assert cli_main(["--db", str(db_path), "decide", "run_cli_1", "f-001", "--decision", "approved"]) == 2
    capsys.readouterr()
    assert store.get_run("run_cli_1").findings[0].human_decision == "pending"  # type: ignore[union-attr]
    assert cli_main(["--db", str(db_path), "decide", "run_cli_1", "f-001", "--decision", "rejected"]) == 0
    capsys.readouterr()
    assert store.get_run("run_cli_1").findings[0].human_decision == "rejected"  # type: ignore[union-attr]

    # Server /api/review/preview works identically
    client = TestClient(create_app(db_path=db_path))
    pre = client.post("/api/review/preview", json={"repo_path": str(repo), "mode": "auto"})
    assert pre.status_code == 200
    assert pre.json()["files_count"] == 1

    # Verify source-code ranking in scan mode puts .py source ahead of .github/workflows/ci.yml
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text("name: CI\non: push\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "add ci and src"], cwd=str(repo), check=True, capture_output=True)
    prioritized, _ = load_git_diff(repo, mode="scan", max_files=2)
    assert all(f.display_path.endswith(".py") for f in prioritized)


def test_maybe_autostart_trajectdb_guards(tmp_path: Path, monkeypatch) -> None:
    import argparse

    import veripr.cli as cli_mod

    called = 0

    class FakeLayer:
        def start_server(self) -> dict[str, object]:
            nonlocal called
            called += 1
            return {"ok": True, "already_running": False}

    monkeypatch.setattr(cli_mod, "trajectdb_binary_path", lambda: tmp_path / "trajectdb.exe")
    monkeypatch.setattr(cli_mod, "VeriPRTrajectLayer", FakeLayer)

    monkeypatch.setenv("VERIPR_AUTO_START_TRAJECTDB", "force")
    monkeypatch.delenv("VERIPR_PUBLIC_DEPLOY", raising=False)
    assert cli_mod._maybe_autostart_trajectdb(argparse.Namespace(no_trajectdb=True)) is None
    assert called == 0

    monkeypatch.setenv("VERIPR_AUTO_START_TRAJECTDB", "0")
    assert cli_mod._maybe_autostart_trajectdb(argparse.Namespace(no_trajectdb=False)) is None
    assert called == 0

    monkeypatch.setenv("VERIPR_AUTO_START_TRAJECTDB", "force")
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "1")
    assert cli_mod._maybe_autostart_trajectdb(argparse.Namespace(no_trajectdb=False)) is None
    assert called == 0

    monkeypatch.delenv("VERIPR_PUBLIC_DEPLOY", raising=False)
    res = cli_mod._maybe_autostart_trajectdb(argparse.Namespace(no_trajectdb=False))
    assert res == {"ok": True, "already_running": False}
    assert called == 1
