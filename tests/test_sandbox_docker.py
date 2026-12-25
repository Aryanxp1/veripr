from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from veripr.anchor import build_unified_patch
from veripr.diff_parser import load_git_diff
from veripr.memory import VeriPRMemoryStore
from veripr.models import AnchorResult, EvalVerdict, Finding, ReviewMetrics, ReviewRun
from veripr.sandbox import (
    _build_docker_run_cmd,
    _sanitized_docker_client_env,
    _stage_secret_free_copy,
    docker_daemon_available,
    verify_patch_in_sandbox,
)
from veripr.server import create_app


def _make_git_repo_with_patch(tmp_path: Path, *, with_tests: bool = False) -> tuple[Path, Finding]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)

    mod = repo / "calc.py"
    mod.write_text("def double(n):\n    return n * 2\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET_TOKEN=must-not-enter-container\n", encoding="utf-8")
    if with_tests:
        tests_dir = repo / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_calc.py").write_text(
            "from calc import double\n\ndef test_double():\n    assert double(4) == 8\n",
            encoding="utf-8",
        )
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    mod.write_text("def double(n):\n    return n * 3\n", encoding="utf-8")
    diffs, _ = load_git_diff(repo, mode="workspace")
    patch = build_unified_patch(diffs[0], 2, 2, "    return n * 2")
    finding = Finding(
        id="f-dk-1",
        path="calc.py",
        title="Wrong multiplier",
        content="Multiplies by 3 instead of 2.",
        patch_diff=patch,
        patch_valid=True,
        anchor=AnchorResult(anchored=True, anchor_side="new_hunk", resolved_path="calc.py", start_line=2, end_line=2),
        eval_verdict=EvalVerdict(faithfulness_score=0.9, groundedness_score=0.9, citation_valid=True, passed=True),
        status="verified",
        human_decision="approved",
    )
    return repo, finding


def test_secret_free_staging_and_hardened_docker_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    (src / ".git").mkdir()
    (src / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (src / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    (src / ".env.local").write_text("TOKEN=secret\n", encoding="utf-8")
    (src / "prod.pem").write_text("PRIVATE KEY\n", encoding="utf-8")
    (src / "app.py").write_text("print('ok')\n", encoding="utf-8")

    _stage_secret_free_copy(src, dst)
    assert (dst / "app.py").is_file()
    assert not (dst / ".git").exists()
    assert not (dst / ".env").exists()
    assert not (dst / ".env.local").exists()
    assert not (dst / "prod.pem").exists()

    cmd = _build_docker_run_cmd(dst, "python:3.12-slim", ["python", "-V"])
    assert "--rm" in cmd
    assert "--network=none" in cmd
    assert "--read-only" in cmd
    assert "--cap-drop=ALL" in cmd
    assert "--security-opt=no-new-privileges:true" in cmd
    assert any(part.endswith(":/workspace:ro") for part in cmd)

    monkeypatch.setenv("VERIPR_API_KEY", "leak-me-not")
    monkeypatch.setenv("FI_API_KEY", "leak-me-not")
    monkeypatch.setenv("GITHUB_TOKEN", "leak-me-not")
    clean_env = _sanitized_docker_client_env()
    assert "VERIPR_API_KEY" not in clean_env
    assert "FI_API_KEY" not in clean_env
    assert "GITHUB_TOKEN" not in clean_env


def test_sandbox_disabled_on_public_deploy_and_unverified_without_docker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, finding = _make_git_repo_with_patch(tmp_path)

    # Docker unavailable -> NEVER runs on host, marks unverified
    monkeypatch.setattr("veripr.sandbox.docker_daemon_available", lambda timeout=5.0: (False, "daemon stopped"))
    res_unavail = verify_patch_in_sandbox(repo, finding)
    assert res_unavail.ran is False
    assert res_unavail.ok is False
    assert res_unavail.verification_status == "unverified"
    assert res_unavail.sandbox_mode == "unverified"

    # Public deploy flag disables both Python API and HTTP endpoint
    monkeypatch.setenv("RENDER", "true")
    res_pub = verify_patch_in_sandbox(repo, finding)
    assert res_pub.ran is False
    assert res_pub.ok is False
    assert res_pub.verification_status == "unverified"
    assert res_pub.sandbox_mode == "disabled_public"

    db_path = tmp_path / "pub.db"
    store = VeriPRMemoryStore(db_path)
    store.save_run(
        ReviewRun(
            run_id="r-pub",
            repo_path=str(repo),
            target_label="workspace",
            created_at="2026-12-23T00:00:00Z",
            model="test",
            findings=[finding],
            metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
        )
    )
    monkeypatch.setenv("VERIPR_ACCESS_TOKEN", "pub-admin-tok")
    client = TestClient(create_app(db_path=db_path))
    assert client.post("/api/runs/r-pub/findings/f-dk-1/verify-sandbox").status_code == 401
    http_res = client.post(
        "/api/runs/r-pub/findings/f-dk-1/verify-sandbox",
        headers={"Authorization": "Bearer pub-admin-tok"},
    )
    assert http_res.status_code == 403
    assert "disabled on public deployments" in http_res.json()["detail"].lower()

    unauth_health = client.get("/api/health").json()
    assert unauth_health["sandbox_disabled_public"] is True
    assert "sandbox_docker_available" not in unauth_health

    auth_health = client.get("/api/health", headers={"Authorization": "Bearer pub-admin-tok"}).json()
    assert auth_health["sandbox_disabled_public"] is True
    assert auth_health["sandbox_docker_available"] is False


def test_sandbox_docker_runner_states_verified_failed_and_runtime_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, finding = _make_git_repo_with_patch(tmp_path, with_tests=True)
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("VERIPR_DISABLE_SANDBOX_EXEC", raising=False)
    monkeypatch.setattr("veripr.sandbox.docker_daemon_available", lambda timeout=5.0: (True, "29.9.3"))

    seen_docker_cmds: list[list[str]] = []
    real_run = subprocess.run

    def _make_fake_run(docker_rc: int, docker_out: str = ""):
        def _fake(cmd, *args, **kwargs):
            if cmd and cmd[0] == "docker":
                seen_docker_cmds.append(list(cmd))
                return SimpleNamespace(returncode=docker_rc, stdout=docker_out, stderr="")
            return real_run(cmd, *args, **kwargs)

        return _fake

    # Case 1: Docker succeeds for both py_compile and tests -> `verified`
    monkeypatch.setattr("veripr.sandbox.subprocess.run", _make_fake_run(0, "1 passed"))
    ok_res = verify_patch_in_sandbox(repo, finding)
    assert ok_res.ran is True
    assert ok_res.ok is True
    assert ok_res.verification_status == "verified"
    assert ok_res.sandbox_mode == "docker"
    assert seen_docker_cmds and "--network=none" in seen_docker_cmds[0]

    # Case 2: Docker test fails (exit 1) -> `failed`
    monkeypatch.setattr("veripr.sandbox.subprocess.run", _make_fake_run(1, "AssertionError"))
    fail_res = verify_patch_in_sandbox(repo, finding)
    assert fail_res.ran is True
    assert fail_res.ok is False
    assert fail_res.verification_status == "failed"

    # Case 3: Docker engine error (exit 125) -> `unverified` (never falsely verified or blamed on patch)
    monkeypatch.setattr("veripr.sandbox.subprocess.run", _make_fake_run(125, "image pull failed"))
    err_res = verify_patch_in_sandbox(repo, finding)
    assert err_res.ran is False
    assert err_res.ok is False
    assert err_res.verification_status == "unverified"


def test_live_docker_sandbox_no_network_no_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docker_ok, info = docker_daemon_available()
    if not docker_ok:
        pytest.skip(f"Docker daemon not running locally: {info}")
    monkeypatch.setenv("VERIPR_API_KEY", "host-secret-must-never-leak")
    repo, finding = _make_git_repo_with_patch(tmp_path, with_tests=True)
    # Add an explicit in-container assertion verifying zero network & zero secrets inside Docker
    test_file = repo / "tests" / "test_calc.py"
    test_file.write_text(
        "import os, socket\n"
        "from pathlib import Path\n"
        "from calc import double\n\n"
        "def test_double_and_isolation():\n"
        "    assert double(4) == 8\n"
        "    assert 'VERIPR_API_KEY' not in os.environ\n"
        "    assert not Path('/workspace/.env').exists()\n"
        "    assert not Path('/workspace/.git').exists()\n"
        "    try:\n"
        "        socket.create_connection(('1.1.1.1', 53), timeout=1.0)\n"
        "    except OSError:\n"
        "        pass\n"
        "    else:\n"
        "        raise AssertionError('network should be disabled inside Docker sandbox')\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "tests/test_calc.py"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "assert docker isolation"], cwd=str(repo), check=True, capture_output=True)

    res = verify_patch_in_sandbox(repo, finding)
    assert res.sandbox_mode == "docker"
    assert res.ok is True
    assert res.verification_status == "verified"
    assert "--network=none" in " ".join(res.checks_run)
