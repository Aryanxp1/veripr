from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from veripr.anchor import build_unified_patch, validate_patch_targets, validate_stage_target_no_symlink_escape
from veripr.diff_parser import load_git_diff
from veripr.models import AnchorResult, Finding
from veripr.regression_runner import verify_finding_regression_in_docker
from veripr.sandbox import docker_daemon_available


def _init_buggy_repo(repo: Path) -> tuple[str, str]:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)
    mod = repo / "calc.py"
    mod.write_text("def add_fee(amount):\n    return amount + 5\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=must-stay-out\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    mod.write_text("def add_fee(amount):\n    return amount - 5\n", encoding="utf-8")
    diffs, _ = load_git_diff(repo, mode="workspace")
    good_patch = build_unified_patch(diffs[0], 2, 2, "    return amount + 5")
    bad_patch = build_unified_patch(diffs[0], 2, 2, "    return amount - 99")
    return good_patch, bad_patch


def test_validate_patch_targets_blocks_adversarial_paths_and_symlinks(tmp_path: Path) -> None:
    malicious_patches = [
        ("abs_unix", "--- a//etc/passwd\n+++ b//etc/passwd\n@@ -1,1 +1,1 @@\n-x\n+y\n"),
        ("abs_win", "--- a/C:/Windows/win.ini\n+++ b/C:/Windows/win.ini\n@@ -1,1 +1,1 @@\n-x\n+y\n"),
        ("traversal", "--- a/../outside.py\n+++ b/../outside.py\n@@ -1,1 +1,1 @@\n-x\n+y\n"),
        ("git_dir", "--- a/.git/config\n+++ b/.git/config\n@@ -1,1 +1,1 @@\n-x\n+y\n"),
        ("symlink_mode", "diff --git a/link b/link\nnew file mode 120000\n--- /dev/null\n+++ b/link\n@@ -0,0 +1 @@\n+/etc/passwd\n"),
        ("nul_byte", "--- a/calc.py\x00.txt\n+++ b/calc.py\n@@ -1,1 +1,1 @@\n-x\n+y\n"),
        ("multi_file", "--- a/calc.py\n+++ b/calc.py\n@@ -1,1 +1,1 @@\n-x\n+y\n--- a/other.py\n+++ b/other.py\n@@ -1,1 +1,1 @@\n-a\n+b\n"),
        ("quoted_header", 'diff --git "a/calc.py" "b/calc.py"\n--- a/calc.py\n+++ b/calc.py\n@@ -1,1 +1,1 @@\n-x\n+y\n'),
    ]
    for label, patch_text in malicious_patches:
        ok, msg = validate_patch_targets(patch_text, allowed_path="calc.py")
        assert ok is False, f"{label} should have been rejected: {msg}"

    # Wrong allowed_path rejected
    ok_wrong, _ = validate_patch_targets(
        "--- a/other.py\n+++ b/other.py\n@@ -1,1 +1,1 @@\n-x\n+y\n",
        allowed_path="calc.py",
    )
    assert ok_wrong is False

    # Symlink escape check (skip only if OS forbids unprivileged symlink creation)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "target.py"
    outside_file.write_text("SAFE = True\n", encoding="utf-8")
    stage = tmp_path / "stage"
    stage.mkdir()
    link_file = stage / "calc.py"
    try:
        os.symlink(outside_file, link_file)
    except OSError as exc:
        pytest.skip(f"OS does not permit unprivileged symlinks: {exc}")
    ok_sym, msg_sym = validate_stage_target_no_symlink_escape(stage, "calc.py")
    assert ok_sym is False
    assert "symlink" in msg_sym.lower()
    assert outside_file.read_text(encoding="utf-8") == "SAFE = True\n"


def test_regression_runner_rejects_unsafe_malformed_and_unavailable_patches(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_buggy_repo(repo)
    traversal_finding = Finding(
        id="f-trav",
        path="calc.py",
        title="Traversal",
        content="bad",
        patch_diff="--- a/../escape.py\n+++ b/../escape.py\n@@ -1,1 +1,1 @@\n-a\n+b\n",
        regression_test_code="def test_fail():\n    assert False\n",
        anchor=AnchorResult(anchored=True, resolved_path="calc.py"),
    )
    with (
        patch("veripr.regression_runner.is_sandbox_disabled_on_public_deploy", return_value=False),
        patch("veripr.regression_runner.docker_daemon_available", return_value=(True, "mock-docker")),
        patch("veripr.regression_runner._run_pytest_in_docker", return_value=(1, "AssertionError")),
    ):
        res_trav = verify_finding_regression_in_docker(repo, traversal_finding)
        assert res_trav["status"] == "rejected_unsafe_patch"

    malformed_finding = Finding(
        id="f-mal",
        path="calc.py",
        title="Malformed",
        content="bad",
        patch_diff="--- a/calc.py\n+++ b/calc.py\n@@ -99,1 +99,1 @@\n-nope\n+yes\n",
        regression_test_code="def test_fail():\n    assert False\n",
        anchor=AnchorResult(anchored=True, resolved_path="calc.py"),
    )
    with (
        patch("veripr.regression_runner.is_sandbox_disabled_on_public_deploy", return_value=False),
        patch("veripr.regression_runner.docker_daemon_available", return_value=(True, "mock-docker")),
        patch("veripr.regression_runner._run_pytest_in_docker", return_value=(1, "AssertionError")),
    ):
        res_mal = verify_finding_regression_in_docker(repo, malformed_finding)
        assert res_mal["status"] == "failed_on_buggy_only"

    with patch("veripr.regression_runner.docker_daemon_available", return_value=(False, "daemon stopped")):
        res_off = verify_finding_regression_in_docker(repo, malformed_finding)
        assert res_off["status"] == "unavailable"


def test_live_docker_regression_fail_to_pass_and_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docker_ok, info = docker_daemon_available()
    if not docker_ok:
        pytest.skip(f"Docker daemon not running locally: {info}")
    monkeypatch.setenv("VERIPR_API_KEY", "host-secret-must-not-enter-regression")
    repo = tmp_path / "repo"
    good_patch, bad_patch = _init_buggy_repo(repo)
    test_code = (
        "import os, socket\n"
        "from pathlib import Path\n"
        "from calc import add_fee\n\n"
        "def test_fee_and_sandbox_isolation():\n"
        "    assert 'VERIPR_API_KEY' not in os.environ\n"
        "    assert not Path('/workspace/.env').exists()\n"
        "    assert not Path('/workspace/.git').exists()\n"
        "    try:\n"
        "        socket.create_connection(('1.1.1.1', 53), timeout=1.0)\n"
        "    except OSError:\n"
        "        pass\n"
        "    else:\n"
        "        raise AssertionError('network must be disabled')\n"
        "    assert add_fee(10) == 15\n"
    )
    good_finding = Finding(
        id="f-live-good",
        path="calc.py",
        title="Subtracts fee instead of adding",
        content="Uses - instead of +.",
        patch_diff=good_patch,
        regression_test_code=test_code,
        anchor=AnchorResult(anchored=True, resolved_path="calc.py"),
    )
    res_good = verify_finding_regression_in_docker(repo, good_finding)
    assert res_good["status"] == "reproduced_fail_to_pass", res_good
    assert res_good["buggy_rc"] != 0
    assert res_good["patched_rc"] == 0

    bad_finding = Finding(
        id="f-live-bad",
        path="calc.py",
        title="Wrong patch",
        content="Still broken.",
        patch_diff=bad_patch,
        regression_test_code=test_code,
        anchor=AnchorResult(anchored=True, resolved_path="calc.py"),
    )
    res_bad = verify_finding_regression_in_docker(repo, bad_finding)
    assert res_bad["status"] == "failed_on_buggy_only", res_bad
    assert res_bad["buggy_rc"] != 0
    assert res_bad["patched_rc"] != 0
