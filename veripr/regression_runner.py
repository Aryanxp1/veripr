from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .anchor import validate_patch_targets, validate_stage_target_no_symlink_escape
from .models import Finding
from .sandbox import (
    _DEFAULT_GO_IMAGE,
    _DEFAULT_NODE_IMAGE,
    _DEFAULT_RUST_IMAGE,
    _build_docker_run_cmd,
    _sanitized_docker_client_env,
    _stage_secret_free_copy,
    docker_daemon_available,
    is_sandbox_disabled_on_public_deploy,
)

_REPO_TEST_CONFIGS_PATH = Path(__file__).resolve().parent.parent / "benchmarks" / "repo_test_configs.json"
_DEFAULT_TS_IMAGE = "node:22-slim"
_GITHUB_SLUG_RE = re.compile(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", re.IGNORECASE)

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


def _detect_regression_language(target_path: str) -> str:
    suffix = Path((target_path or "").replace("\\", "/")).suffix.lower()
    if suffix == ".py":
        return "python"
    if suffix in {".js", ".mjs", ".cjs", ".jsx"}:
        return "javascript"
    if suffix in {".ts", ".mts", ".cts", ".tsx"}:
        return "typescript"
    if suffix == ".go":
        return "go"
    if suffix == ".rs":
        return "rust"
    return "unsupported"


def _resolve_local_repo_image(repo_dir: Path, default_image: str) -> str:
    """Use a repo-pinned Docker image ONLY when already present locally (never pulls from network)."""
    if not _REPO_TEST_CONFIGS_PATH.is_file() or not (repo_dir / ".git").exists():
        return default_image
    try:
        data = json.loads(_REPO_TEST_CONFIGS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return default_image
    repos = data.get("repos")
    if not isinstance(repos, dict):
        return default_image

    slug = ""
    try:
        proc = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            m = _GITHUB_SLUG_RE.search((proc.stdout or "").strip())
            if m:
                slug = m.group(1)
    except Exception:
        slug = ""

    matched_cfg: dict[str, Any] | None = None
    if slug:
        for key, cfg in repos.items():
            if key.lower() == slug.lower() and isinstance(cfg, dict):
                matched_cfg = cfg
                break
    if matched_cfg is None:
        folder = repo_dir.name.lower()
        for key, cfg in repos.items():
            if key.split("/")[-1].lower() == folder and isinstance(cfg, dict):
                matched_cfg = cfg
                break
    if not matched_cfg or not matched_cfg.get("runnable_offline"):
        return default_image

    candidate_image = str(matched_cfg.get("image") or "").strip()
    if not candidate_image:
        return default_image
    try:
        inspect_proc = subprocess.run(
            ["docker", "image", "inspect", candidate_image],
            env=_sanitized_docker_client_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if inspect_proc.returncode == 0:
            return candidate_image
    except Exception:
        pass
    return default_image


def _run_docker_command(
    worktree_dir: Path,
    *,
    image: str,
    inner_cmd: list[str],
    timeout_s: int,
) -> tuple[int | None, str]:
    container_name = f"veripr-regr-{uuid.uuid4().hex[:12]}"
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


def _run_pytest_in_docker(
    worktree_dir: Path,
    test_rel_path: str,
    *,
    image: str,
    pythonpath: list[str],
    timeout_s: int,
) -> tuple[int | None, str]:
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
    return _run_docker_command(worktree_dir, image=image, inner_cmd=inner_cmd, timeout_s=timeout_s)


def _run_js_regression_in_docker(
    worktree_dir: Path,
    test_rel_path: str,
    *,
    image: str,
    timeout_s: int,
    strip_types: bool = False,
) -> tuple[int | None, str]:
    inner_cmd = ["node"]
    if strip_types:
        inner_cmd.append("--experimental-strip-types")
    inner_cmd.extend(["--test", test_rel_path])
    return _run_docker_command(worktree_dir, image=image, inner_cmd=inner_cmd, timeout_s=timeout_s)


def _run_go_regression_in_docker(
    worktree_dir: Path,
    pkg_rel_dir: str,
    *,
    image: str,
    timeout_s: int,
) -> tuple[int | None, str]:
    norm_pkg = (pkg_rel_dir or ".").replace("\\", "/").strip("/") or "."
    pkg_spec = "." if norm_pkg == "." else f"./{norm_pkg}"
    inner_cmd = [
        "env",
        "GOPROXY=off",
        "GOCACHE=/tmp/go-build",
        "GOPATH=/tmp/gopath",
        "go",
        "test",
        "-count=1",
        pkg_spec,
    ]
    return _run_docker_command(worktree_dir, image=image, inner_cmd=inner_cmd, timeout_s=timeout_s)


def _run_rust_regression_in_docker(
    worktree_dir: Path,
    test_rel_path: str,
    *,
    image: str,
    timeout_s: int,
) -> tuple[int | None, str]:
    if (worktree_dir / "Cargo.toml").is_file():
        test_stem = Path(test_rel_path).stem
        inner_cmd = [
            "env",
            "CARGO_HOME=/tmp/cargo",
            "CARGO_TARGET_DIR=/tmp/target",
            "cargo",
            "test",
            "--offline",
            "--test",
            test_stem,
        ]
    else:
        inner_cmd = [
            "sh",
            "-c",
            'rustc --test "$1" -o /tmp/veripr_regr && /tmp/veripr_regr',
            "--",
            test_rel_path,
        ]
    return _run_docker_command(worktree_dir, image=image, inner_cmd=inner_cmd, timeout_s=timeout_s)


def _is_env_unsupported(lang: str, rc: int | None, output: str) -> bool:
    if rc is None:
        return False
    if lang == "python":
        return rc in (2, 4) and (
            "ModuleNotFoundError" in output or "ImportError" in output or "SyntaxError" in output
        )
    if lang in ("javascript", "typescript"):
        markers = (
            "ERR_MODULE_NOT_FOUND",
            "MODULE_NOT_FOUND",
            "Cannot find module",
            "Cannot find package",
            "bad option: --experimental-strip-types",
            "ERR_UNKNOWN_FILE_EXTENSION",
            "SyntaxError",
        )
        return any(m in output for m in markers)
    if lang == "go":
        markers = ("no required module provides package", "GOPROXY=off", "module lookup disabled")
        return any(m in output for m in markers)
    if lang == "rust":
        markers = ("can't find crate", "no matching package", "failed to select a version", "offline")
        return any(m in output for m in markers)
    return False


def _prepare_test_rel_path(lang: str, target_rel: str, stage_dir: Path, test_code: str) -> str:
    if lang == "python":
        return "_veripr_generated_regression_test.py"
    if lang == "javascript":
        return "_veripr_generated_regression_test.js" if "require(" in test_code else "_veripr_generated_regression_test.mjs"
    if lang == "typescript":
        return "_veripr_generated_regression_test.ts" if "require(" in test_code else "_veripr_generated_regression_test.mts"
    if lang == "go":
        parent = Path(target_rel.replace("\\", "/").lstrip("/")).parent
        rel_dir = "" if str(parent) in ("", ".") else parent.as_posix()
        return f"{rel_dir}/veripr_generated_regression_test.go" if rel_dir else "veripr_generated_regression_test.go"
    if lang == "rust":
        if (stage_dir / "Cargo.toml").is_file():
            return "tests/_veripr_generated_regression_test.rs"
        return "_veripr_generated_regression_test.rs"
    return "_veripr_generated_regression_test.txt"


def _default_image_for_lang(lang: str, repo_dir: Path, requested_python_image: str) -> str:
    if lang == "python":
        if requested_python_image == "python:3.12-slim":
            return _resolve_local_repo_image(repo_dir, requested_python_image)
        return requested_python_image
    if lang == "javascript":
        import os

        return (os.getenv("VERIPR_SANDBOX_NODE_IMAGE") or _DEFAULT_NODE_IMAGE).strip()
    if lang == "typescript":
        import os

        return (os.getenv("VERIPR_SANDBOX_TS_IMAGE") or _DEFAULT_TS_IMAGE).strip()
    if lang == "go":
        import os

        return (os.getenv("VERIPR_SANDBOX_GO_IMAGE") or _DEFAULT_GO_IMAGE).strip()
    if lang == "rust":
        import os

        return (os.getenv("VERIPR_SANDBOX_RUST_IMAGE") or _DEFAULT_RUST_IMAGE).strip()
    return requested_python_image


def _execute_regression_for_lang(
    lang: str,
    stage_dir: Path,
    rel_test: str,
    *,
    target_rel: str,
    image: str,
    pythonpath: list[str] | None,
    timeout_s: int,
) -> tuple[int | None, str]:
    if lang == "python":
        return _run_pytest_in_docker(
            stage_dir,
            rel_test,
            image=image,
            pythonpath=pythonpath or ["src", "."],
            timeout_s=timeout_s,
        )
    if lang == "javascript":
        return _run_js_regression_in_docker(
            stage_dir, rel_test, image=image, timeout_s=timeout_s, strip_types=False
        )
    if lang == "typescript":
        return _run_js_regression_in_docker(
            stage_dir, rel_test, image=image, timeout_s=timeout_s, strip_types=True
        )
    if lang == "go":
        pkg_dir = Path(target_rel.replace("\\", "/").lstrip("/")).parent.as_posix()
        return _run_go_regression_in_docker(stage_dir, pkg_dir, image=image, timeout_s=timeout_s)
    if lang == "rust":
        return _run_rust_regression_in_docker(stage_dir, rel_test, image=image, timeout_s=timeout_s)
    return None, f"Unsupported regression language: {lang}"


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

    Supports Python, JavaScript, TypeScript, Go, and Rust.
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
    target_rel = finding.anchor.resolved_path or finding.path
    lang = _detect_regression_language(target_rel)
    if lang == "unsupported":
        return {
            "status": "unsupported",
            "detail": f"No offline Docker regression runner configured for '{Path(target_rel).suffix or target_rel}'.",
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
    eff_image = _default_image_for_lang(lang, repo_dir, image)
    tmp_root = Path(tempfile.mkdtemp(prefix="veripr_regr_"))
    try:
        buggy_stage = tmp_root / "buggy"
        _stage_secret_free_copy(repo_dir, buggy_stage)
        rel_test = _prepare_test_rel_path(lang, target_rel, buggy_stage, test_code)
        test_file = buggy_stage / Path(rel_test)
        test_file.parent.mkdir(parents=True, exist_ok=True)
        test_file.write_text(test_code + "\n", encoding="utf-8")

        buggy_rc, buggy_out = _execute_regression_for_lang(
            lang,
            buggy_stage,
            rel_test,
            target_rel=target_rel,
            image=eff_image,
            pythonpath=pythonpath,
            timeout_s=timeout_s,
        )
        if buggy_rc is None or buggy_rc in {125, 126, 127}:
            return {
                "status": "unavailable",
                "detail": f"Docker runtime/image unavailable ({eff_image}, rc={buggy_rc}): {buggy_out[:400]}",
                "buggy_rc": buggy_rc,
                "patched_rc": None,
            }
        if _is_env_unsupported(lang, buggy_rc, buggy_out):
            return {"status": "unsupported", "detail": buggy_out[:400], "buggy_rc": buggy_rc, "patched_rc": None}
        if buggy_rc == 0:
            return {
                "status": "passed_on_buggy",
                "detail": "Generated regression test already passed on buggy code (bug not reproduced).",
                "buggy_rc": 0,
                "patched_rc": None,
            }
        if lang == "python" and buggy_rc == 5:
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

        ok_target, target_msg = validate_patch_targets(finding.patch_diff, allowed_path=target_rel)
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

        patched_test_file = patched_stage / Path(rel_test)
        patched_test_file.parent.mkdir(parents=True, exist_ok=True)
        patched_test_file.write_text(test_code + "\n", encoding="utf-8")
        patched_rc, patched_out = _execute_regression_for_lang(
            lang,
            patched_stage,
            rel_test,
            target_rel=target_rel,
            image=eff_image,
            pythonpath=pythonpath,
            timeout_s=timeout_s,
        )
        if patched_rc is None or patched_rc in {125, 126, 127}:
            return {
                "status": "unavailable",
                "detail": f"Docker runtime/image unavailable on patched run ({eff_image}, rc={patched_rc}): {patched_out[:400]}",
                "buggy_rc": buggy_rc,
                "patched_rc": patched_rc,
            }
        if patched_rc == 0:
            return {
                "status": "reproduced_fail_to_pass",
                "detail": f"Reproduced regression in offline Docker ({lang}, {eff_image}): buggy rc={buggy_rc} -> patched rc=0.",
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
