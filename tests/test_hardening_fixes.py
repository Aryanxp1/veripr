from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from veripr import github_bridge, sandbox
from veripr.models import AnchorResult, Finding
from veripr.security import InMemoryRateLimiter


def test_gh_cli_timeout_returns_124_and_clones_uses_veripr_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIPR_HOME", str(tmp_path / "vh"))
    assert github_bridge._clones_dir() == tmp_path / "vh" / "clones"

    def raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="gh", timeout=5)

    monkeypatch.setattr(github_bridge.subprocess, "run", raise_timeout)
    rc, out, err = github_bridge._run_gh(["pr", "view", "1"], timeout=5)
    assert rc == 124
    assert out == ""
    assert "timed out" in err


def test_rate_limiter_bounds_memory_and_evicts_stale_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VERIPR_DISABLE_RATE_LIMIT", raising=False)
    limiter = InMemoryRateLimiter(max_keys=64)
    for idx in range(200):
        allowed, _, _ = limiter.check(f"ip-{idx}", "read", limit=10, window_s=60.0)
        assert allowed is True
    assert len(limiter._hits) <= 64


def test_docker_sandbox_assigns_container_name_and_force_removes_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@veripr.local"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "VeriPR"], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    finding = Finding(
        id="f-timeout",
        path="app.py",
        title="Update constant",
        content="Change x to 2",
        existing_code="x = 1",
        suggestion_code="x = 2",
        patch_diff="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n",
        anchor=AnchorResult(anchored=True, resolved_path="app.py", start_line=1, end_line=1),
    )

    monkeypatch.setattr(sandbox, "is_sandbox_disabled_on_public_deploy", lambda: False)
    monkeypatch.setattr(sandbox, "docker_daemon_available", lambda: (True, "27.0.0"))

    removed: list[str] = []
    seen_name: list[str] = []
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd[:2] == ["docker", "run"]:
            assert "--name" in cmd
            name_val = cmd[cmd.index("--name") + 1]
            assert name_val.startswith("veripr-sb-")
            seen_name.append(name_val)
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)
        if isinstance(cmd, list) and cmd[:3] == ["docker", "rm", "-f"]:
            removed.append(cmd[3])
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(sandbox.subprocess, "run", fake_run)

    res = sandbox.verify_patch_in_sandbox(repo, finding, timeout_seconds=5)
    assert res.ok is False
    assert res.verification_status == "failed"
    assert len(seen_name) == 1
    assert removed == seen_name
