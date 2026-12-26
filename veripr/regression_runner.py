from __future__ import annotations

import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .anchor import validate_patch_targets, validate_stage_target_no_symlink_escape
from .models import Finding
from .sandbox import (
    _build_docker_run_cmd,
    _sanitized_docker_client_env,
    _stage_secret_free_copy,
    docker_daemon_available,
    is_sandbox_disabled_on_public_deploy,
)

# Pure-stdlib fallback runner used inside minimal Docker images (e.g. python:3.12-slim) without pytest.
# Exit codes: 0=all passed, 1=test failure, 2=import/syntax error, 5=0 tests collected.
_CONTAINER_TEST_RUNNER_SCRIPT = r"""
import importlib.util, inspect, sys, traceback, unittest
target = sys.argv[1]
try:
    import pytest  # type: ignore
except ImportError:
    pytest = None
if pytest is not None:
    raise SystemExit(pytest.main(["-q", "--no-header", "-o", "addopts=", "-p", "no:cacheprovider", target]))
spec = importlib.util.spec_from_file_location("_veripr_regr_mod", target)
if spec is None or spec.loader is None:
    print("Could not load regression test module", file=sys.stderr)
    raise SystemExit(2)
mod = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(mod)
except (ImportError, ModuleNotFoundError, SyntaxError) as exc:
    traceback.print_exc()
    raise SystemExit(2)
funcs = [obj for name, obj in inspect.getmembers(mod, inspect.isfunction) if name.startswith("test_") and obj.__module__ == mod.__name__]
suite = unittest.defaultTestLoader.loadTestsFromModule(mod)
total = len(funcs) + suite.countTestCases()
if total == 0:
    print("Collected 0 tests.", file=sys.stderr)
    raise SystemExit(5)
failed = 0
for fn in funcs:
    try:
        fn()
    except Exception:
        failed += 1
        traceback.print_exc()
if suite.countTestCases() > 0:
    res = unittest.TextTestRunner(verbosity=0).run(suite)
    if not res.wasSuccessful():
        failed += len(res.failures) + len(res.errors)
raise SystemExit(1 if failed else 0)
""".strip()


def _run_pytest_in_docker(
    worktree_dir: Path,
    test_rel_path: str,
    *,
    image: str,
    pythonpath: list[str],
    timeout_s: int,
) -> tuple[int | None, str]:
    container_name = f"veripr-regr-{uuid.uuid4().hex[:12]}"
    py_paths = [f"/workspace/{p}" if p != "." else "/workspace" for p in (pythonpath or ["src", "."])]
    inner_cmd = [
        "env",
        f"PYTHONPATH={':'.join(py_paths)}",
        "PYTHONDONTWRITEBYTECODE=1",
        "python3",
        "-c",
        _CONTAINER_TEST_RUNNER_SCRIPT,
        test_rel_path,
    ]
    cmd = _build_docker_run_cmd(worktree_dir, image, inner_cmd, container_name=container_name)
    try:
        proc = subprocess.run(
            cmd,
            env=_sanitized_docker_client_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        return proc.returncode, out[-1200:]
    except subprocess.TimeoutExpired:
        subprocess.run(
            ["docker", "rm", "-f", container_name],
            env=_sanitized_docker_client_env(),
            capture_output=True,
            timeout=10,
            check=False,
        )
        return None, f"Timed out after {timeout_s}s inside isolated Docker."
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _is_env_unsupported(rc: int | None, output: str) -> bool:
    if rc is None:
        return False
    return rc in (2, 4) and (
        "ModuleNotFoundError" in output or "ImportError" in output or "SyntaxError" in output
    )


def verify_finding_regression_in_docker(
    repo_path: str | Path,
    finding: Finding,
    *,
    image: str = "python:3.12-slim",
    pythonpath: list[str] | None = None,
    timeout_s: int = 30,
) -> dict[str, Any]:
    """
    Execute a finding's generated regression test strictly inside a hardened,
    secret-free, `--network=none` Docker container against:
      1. The buggy repository state (expect assertion/runtime failure).
      2. The patched repository state (when patch_diff passes strict path/symlink validation
         and applies cleanly without `--unsafe-paths`; expect pass).

    NEVER executes untrusted code on the host. Honestly classifies unavailable/unsupported/rejected.
    """
    test_code = (finding.regression_test_code or "").strip()
    if not test_code:
        return {
            "status": "not_run",
            "detail": "No generated regression test code provided.",
            "buggy_rc": None,
            "patched_rc": None,
        }
    if is_sandbox_disabled_on_public_deploy():
        return {
            "status": "unavailable",
            "detail": "Docker regression execution disabled on public deployments.",
            "buggy_rc": None,
            "patched_rc": None,
        }
    docker_ok, docker_info = docker_daemon_available(timeout=3.0)
    if not docker_ok:
        return {
            "status": "unavailable",
            "detail": f"Docker daemon unavailable ({docker_info}); regression test not executed.",
            "buggy_rc": None,
            "patched_rc": None,
        }

    repo_dir = Path(repo_path).resolve()
    tmp_root = Path(tempfile.mkdtemp(prefix="veripr_regr_"))
    try:
        buggy_stage = tmp_root / "buggy"
        _stage_secret_free_copy(repo_dir, buggy_stage)
        rel_test = "_veripr_generated_regression_test.py"
        (buggy_stage / rel_test).write_text(test_code + "\n", encoding="utf-8")

        buggy_rc, buggy_out = _run_pytest_in_docker(
            buggy_stage,
            rel_test,
            image=image,
            pythonpath=pythonpath or ["src", "."],
            timeout_s=timeout_s,
        )
        if buggy_rc is None:
            return {"status": "unavailable", "detail": buggy_out, "buggy_rc": None, "patched_rc": None}
        if _is_env_unsupported(buggy_rc, buggy_out):
            return {"status": "unsupported", "detail": buggy_out[:400], "buggy_rc": buggy_rc, "patched_rc": None}
        if buggy_rc == 0:
            return {
                "status": "passed_on_buggy",
                "detail": "Generated regression test already passed on buggy code (bug not reproduced).",
                "buggy_rc": 0,
                "patched_rc": None,
            }
        if buggy_rc == 5:
            return {
                "status": "unsupported",
                "detail": "Collected 0 tests from generated regression snippet.",
                "buggy_rc": 5,
                "patched_rc": None,
            }

        if not finding.patch_diff.strip() or not (repo_dir / ".git").exists():
            return {
                "status": "failed_on_buggy_only",
                "detail": f"Test failed on buggy code (rc={buggy_rc}); no git patch applied for fail->pass check.",
                "buggy_rc": buggy_rc,
                "patched_rc": None,
            }

        allowed_target = finding.anchor.resolved_path or finding.path
        ok_target, target_msg = validate_patch_targets(finding.patch_diff, allowed_path=allowed_target)
        if not ok_target:
            return {
                "status": "rejected_unsafe_patch",
                "detail": target_msg,
                "buggy_rc": buggy_rc,
                "patched_rc": None,
            }

        patched_stage = tmp_root / "patched"
        _stage_secret_free_copy(repo_dir, patched_stage)
        ok_sym, sym_msg = validate_stage_target_no_symlink_escape(patched_stage, target_msg)
        if not ok_sym:
            return {
                "status": "rejected_unsafe_patch",
                "detail": sym_msg,
                "buggy_rc": buggy_rc,
                "patched_rc": None,
            }

        check_proc = subprocess.run(
            ["git", "apply", "--check", "-"],
            cwd=str(patched_stage),
            input=finding.patch_diff,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        if check_proc.returncode != 0:
            return {
                "status": "failed_on_buggy_only",
                "detail": f"Failed on buggy (rc={buggy_rc}); patch failed git apply --check: {(check_proc.stderr or '').strip()[:260]}",
                "buggy_rc": buggy_rc,
                "patched_rc": None,
            }

        apply_proc = subprocess.run(
            ["git", "apply", "-"],
            cwd=str(patched_stage),
            input=finding.patch_diff,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        if apply_proc.returncode != 0:
            return {
                "status": "failed_on_buggy_only",
                "detail": f"Failed on buggy (rc={buggy_rc}); patch did not apply cleanly: {(apply_proc.stderr or '').strip()[:260]}",
                "buggy_rc": buggy_rc,
                "patched_rc": None,
            }

        (patched_stage / rel_test).write_text(test_code + "\n", encoding="utf-8")
        patched_rc, patched_out = _run_pytest_in_docker(
            patched_stage,
            rel_test,
            image=image,
            pythonpath=pythonpath or ["src", "."],
            timeout_s=timeout_s,
        )
        if patched_rc == 0:
            return {
                "status": "reproduced_fail_to_pass",
                "detail": f"Reproduced regression in offline Docker ({image}): buggy rc={buggy_rc} -> patched rc=0.",
                "buggy_rc": buggy_rc,
                "patched_rc": 0,
            }
        return {
            "status": "failed_on_buggy_only",
            "detail": f"Buggy rc={buggy_rc}, patched rc={patched_rc}: {patched_out[:260]}",
            "buggy_rc": buggy_rc,
            "patched_rc": patched_rc,
        }
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
