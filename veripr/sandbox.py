from __future__ import annotations

import os
import posixpath
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from .anchor import validate_patch_targets
from .diff_parser import is_sensitive_repo_path
from .models import Finding, SandboxVerificationResult

_DEFAULT_PYTHON_IMAGE = "python:3.12-slim"
_DEFAULT_NODE_IMAGE = "node:20-slim"
_DEFAULT_GO_IMAGE = "golang:1.22-alpine"
_DEFAULT_RUST_IMAGE = "rust:1.82-slim"
_SAFE_DOCKER_ENV_KEYS = (
    "PATH",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "WINDIR",
    "USERPROFILE",
    "HOME",
    "TMP",
    "TEMP",
    "TMPDIR",
)


def is_sandbox_disabled_on_public_deploy() -> bool:
    """Return True on public cloud deployments or when execution is explicitly disabled."""
    if os.getenv("VERIPR_DISABLE_SANDBOX_EXEC") == "1":
        return True
    if os.getenv("VERIPR_PUBLIC_DEPLOY") == "1":
        return True
    if os.getenv("RENDER") or os.getenv("RENDER_EXTERNAL_HOSTNAME"):
        return True
    if os.getenv("VERIPR_DISALLOW_LOCAL_PATHS") == "1":
        return True
    return False


def _sanitized_docker_client_env() -> dict[str, str]:
    """Build a secret-free host env containing only Docker CLI transport variables."""
    return {k: v for k in _SAFE_DOCKER_ENV_KEYS if (v := os.environ.get(k)) is not None}


def docker_daemon_available(timeout: float = 5.0) -> tuple[bool, str]:
    """Check whether Docker CLI is installed and the Docker daemon is reachable."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False, "docker CLI not found on PATH"
    try:
        proc = subprocess.run(
            [docker_bin, "info", "--format", "{{.ServerVersion}}"],
            env=_sanitized_docker_client_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return True, proc.stdout.strip()
        detail = (proc.stderr or proc.stdout).strip().splitlines()[:1]
        return False, detail[0] if detail else f"docker info exited {proc.returncode}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


_FIXTURE_DIR_NAMES = {"data", "fixtures", "cases", "testdata", "samples", "mocks", "snapshots"}


def _is_fixture_path(rel_posix: str) -> bool:
    parts = {seg.lower() for seg in rel_posix.replace("\\", "/").split("/")}
    return bool(parts & _FIXTURE_DIR_NAMES)


def _find_targeted_tests(staged_dir: Path, target_rel: str) -> list[str]:
    tests_dir = staged_dir / "tests"
    if not tests_dir.is_dir():
        return []
    stem = Path(target_rel).stem.lower()
    all_tests = sorted(
        rel
        for p in tests_dir.rglob("test_*.py")
        if not _is_fixture_path(rel := p.relative_to(staged_dir).as_posix())
    )
    if not all_tests:
        return []
    matched = [t for t in all_tests if stem and stem != "__init__" and stem in Path(t).stem.lower()]
    if matched:
        return matched
    if len(all_tests) <= 5:
        return all_tests
    return []


def _find_targeted_js_tests(staged_dir: Path, target_rel: str) -> list[str]:
    stem = Path(target_rel).stem.lower()
    patterns = ("*.test.js", "*.test.mjs", "*.test.cjs", "*.spec.js", "*.spec.mjs")
    found: set[str] = set()
    parent = (staged_dir / Path(target_rel)).parent
    search_roots = [parent]
    tests_dir = staged_dir / "tests"
    if tests_dir.is_dir():
        search_roots.append(tests_dir)
    for root in search_roots:
        if not root.is_dir():
            continue
        for pat in patterns:
            for p in root.rglob(pat):
                rel = p.relative_to(staged_dir).as_posix()
                if not _is_fixture_path(rel):
                    found.add(rel)
    all_tests = sorted(found)
    if not all_tests:
        return []
    matched = [t for t in all_tests if stem and stem not in ("index", "main") and stem in Path(t).name.lower()]
    if matched:
        return matched[:6]
    if len(all_tests) <= 4:
        return all_tests
    return []


def _stage_secret_free_copy(src_dir: Path, dst_dir: Path) -> None:
    """Copy patched worktree files into a clean directory with .git and secret files stripped."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    skip_dirs = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules"}
    for root_str, dirnames, filenames in os.walk(src_dir):
        root_path = Path(root_str)
        rel_root = root_path.relative_to(src_dir).as_posix()
        dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs and not (root_path / d).is_symlink())
        for fname in sorted(filenames):
            rel_posix = fname if rel_root == "." else f"{rel_root}/{fname}"
            if is_sensitive_repo_path(rel_posix):
                continue
            src_file = root_path / fname
            if src_file.is_symlink():
                continue
            out_file = dst_dir / Path(rel_posix)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, out_file)


def _build_docker_run_cmd(
    staged_dir: Path,
    image: str,
    inner_cmd: list[str],
    *,
    container_name: str | None = None,
) -> list[str]:
    """Construct a hardened, secret-free, network-isolated (`--network=none`) docker run invocation."""
    mount_src = str(staged_dir.resolve())
    cmd = ["docker", "run", "--rm"]
    if container_name:
        cmd.extend(["--name", container_name])
    cmd.extend(
        [
            "--network=none",
            "--read-only",
            "--user",
            "65534:65534",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--pids-limit=128",
            "--memory=512m",
            "--cpus=1",
            "--tmpfs",
            "/tmp:rw,nosuid,size=64m",
            "-e",
            "HOME=/tmp",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "PYTHONNOUSERSITE=1",
            "-e",
            "PIP_NO_INDEX=1",
            "-w",
            "/workspace",
            "-v",
            f"{mount_src}:/workspace:ro",
            image,
            *inner_cmd,
        ]
    )
    return cmd


def _force_remove_container(container_name: str, clean_env: dict[str, str]) -> None:
    """Stop and remove a timed-out sandbox container so runaway checks never leak in Docker."""
    if not container_name:
        return
    try:
        subprocess.run(
            ["docker", "rm", "-f", container_name],
            env=clean_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except Exception:
        pass


def verify_patch_in_sandbox(
    repo_path: str | Path,
    finding: Finding,
    *,
    timeout_seconds: int = 45,
) -> SandboxVerificationResult:
    """
    Apply a finding patch in a temporary git worktree, strip secrets & .git,
    and execute syntax/test verification strictly inside a network-isolated Docker container.
    Never executes patch code on the host; marks patch `unverified` if Docker is unavailable
    or when running on a public deployment.
    """
    started = time.perf_counter()

    if is_sandbox_disabled_on_public_deploy():
        return SandboxVerificationResult(
            ran=False,
            ok=False,
            verification_status="unverified",
            sandbox_mode="disabled_public",
            checks_skipped=["docker_sandbox (disabled on public deploy)"],
            summary="Sandbox patch execution is disabled on public deploys; patch marked unverified.",
        )

    if not finding.patch_diff.strip():
        return SandboxVerificationResult(
            ran=False,
            ok=False,
            verification_status="unverified",
            sandbox_mode="unverified",
            checks_skipped=["git apply", "docker_sandbox"],
            summary="No patch_diff generated for this finding; patch marked unverified.",
        )

    allowed_target = finding.anchor.resolved_path or finding.path
    ok_target, target_msg = validate_patch_targets(finding.patch_diff, allowed_path=allowed_target)
    if not ok_target:
        return SandboxVerificationResult(
            ran=False,
            ok=False,
            verification_status="failed",
            sandbox_mode="unverified",
            checks_skipped=["git apply", "docker_sandbox"],
            summary=target_msg,
        )

    repo_dir = Path(repo_path).resolve()
    if not (repo_dir / ".git").exists():
        return SandboxVerificationResult(
            ran=False,
            ok=False,
            verification_status="unverified",
            sandbox_mode="unverified",
            checks_skipped=["git worktree", "docker_sandbox"],
            summary="Sandbox verification requires a git repository; patch marked unverified.",
        )

    docker_ok, docker_info = docker_daemon_available()
    if not docker_ok:
        return SandboxVerificationResult(
            ran=False,
            ok=False,
            verification_status="unverified",
            sandbox_mode="unverified",
            checks_skipped=[f"docker_sandbox ({docker_info})"],
            summary=f"Docker is unavailable ({docker_info}); skipped execution on host and marked patch unverified.",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    wt_parent = Path(tempfile.mkdtemp(prefix="veripr-sandbox-"))
    wt_dir = wt_parent / "worktree"
    staged_dir = wt_parent / "staged"
    added_worktree = False
    active_container = ""
    clean_env = _sanitized_docker_client_env()
    try:
        add_proc = subprocess.run(
            ["git", "worktree", "add", "--detach", str(wt_dir), "HEAD"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        if add_proc.returncode != 0:
            return SandboxVerificationResult(
                ran=False,
                ok=False,
                verification_status="unverified",
                sandbox_mode="unverified",
                command="git worktree add --detach",
                exit_code=add_proc.returncode,
                output=(add_proc.stderr or add_proc.stdout).strip()[:2000],
                summary="Failed to create temporary git worktree; patch marked unverified.",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        added_worktree = True

        # Replay uncommitted workspace diff inside the isolated worktree (fail-closed on error)
        ws_diff = subprocess.run(
            ["git", "diff", "HEAD"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        if ws_diff.returncode != 0:
            return SandboxVerificationResult(
                ran=True,
                ok=False,
                verification_status="failed",
                sandbox_mode="docker",
                command="git diff HEAD",
                exit_code=ws_diff.returncode,
                output=(ws_diff.stderr or ws_diff.stdout).strip()[:2000],
                summary="Failed to capture uncommitted workspace diff for sandbox worktree.",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        if ws_diff.stdout.strip():
            ws_apply = subprocess.run(
                ["git", "apply", "--whitespace=nowarn", "-"],
                cwd=str(wt_dir),
                input=ws_diff.stdout,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                check=False,
            )
            if ws_apply.returncode != 0:
                return SandboxVerificationResult(
                    ran=True,
                    ok=False,
                    verification_status="failed",
                    sandbox_mode="docker",
                    command="git apply (workspace baseline)",
                    exit_code=ws_apply.returncode,
                    output=(ws_apply.stderr or ws_apply.stdout).strip()[:2000],
                    summary="Could not replay uncommitted workspace diff inside temporary worktree.",
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                )

        apply_proc = subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"],
            cwd=str(wt_dir),
            input=finding.patch_diff,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        if apply_proc.returncode != 0:
            return SandboxVerificationResult(
                ran=True,
                ok=False,
                verification_status="failed",
                sandbox_mode="docker",
                checks_run=["git apply"],
                command="git apply",
                exit_code=apply_proc.returncode,
                output=(apply_proc.stderr or apply_proc.stdout).strip()[:2000],
                summary="Patch failed to apply cleanly inside isolated worktree.",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )

        target_rel = (finding.anchor.resolved_path or finding.path).replace("\\", "/").lstrip("/")
        wt_root = os.path.realpath(str(wt_dir))
        target_real = os.path.realpath(os.path.join(wt_root, target_rel))
        if os.path.commonpath([wt_root, target_real]) != wt_root:
            return SandboxVerificationResult(
                ran=True,
                ok=False,
                verification_status="failed",
                sandbox_mode="docker",
                command="path containment",
                exit_code=1,
                output=f"Refusing path outside worktree: {target_rel}",
                summary="Target path escaped isolated worktree.",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )

        # Stage a secret-free, .git-free copy before mounting read-only into Docker
        _stage_secret_free_copy(wt_dir, staged_dir)
        staged_target = staged_dir / Path(target_rel)
        suffix = Path(target_rel).suffix.lower()

        image = ""
        container_checks: list[tuple[str, str, list[str]]] = []
        checks_skipped: list[str] = []
        container_target = posixpath.join("/workspace", target_rel)

        if suffix == ".py" and staged_target.is_file():
            image = (os.getenv("VERIPR_SANDBOX_PYTHON_IMAGE") or _DEFAULT_PYTHON_IMAGE).strip()
            container_checks.append(
                (
                    "syntax",
                    f"docker({image}): py_compile {target_rel}",
                    [
                        "python",
                        "-B",
                        "-c",
                        "import py_compile, sys; py_compile.compile(sys.argv[1], cfile='/tmp/check.pyc', doraise=True)",
                        container_target,
                    ],
                )
            )
            targets = _find_targeted_tests(staged_dir, target_rel)
            if targets:
                runner_script = (
                    "import importlib.util, inspect, subprocess, sys, unittest\n"
                    "sys.path.insert(0, '/workspace')\n"
                    "targets = sys.argv[1:]\n"
                    "if importlib.util.find_spec('pytest') is not None:\n"
                    "    raise SystemExit(subprocess.run([sys.executable, '-B', '-m', 'pytest', '-q', '-o', 'cache_dir=/tmp/.pytest_cache', *targets], cwd='/workspace').returncode)\n"
                    "ran = 0\n"
                    "failures = 0\n"
                    "loader = unittest.TestLoader()\n"
                    "for t in targets:\n"
                    "    spec = importlib.util.spec_from_file_location('_vpr_t', f'/workspace/{t}')\n"
                    "    if spec is None or spec.loader is None:\n"
                    "        continue\n"
                    "    mod = importlib.util.module_from_spec(spec)\n"
                    "    spec.loader.exec_module(mod)\n"
                    "    suite = loader.loadTestsFromModule(mod)\n"
                    "    if suite.countTestCases() > 0:\n"
                    "        res = unittest.TextTestRunner(verbosity=1).run(suite)\n"
                    "        ran += res.testsRun\n"
                    "        failures += len(res.failures) + len(res.errors)\n"
                    "    for name, fn in inspect.getmembers(mod, inspect.isfunction):\n"
                    "        if not name.startswith('test_'):\n"
                    "            continue\n"
                    "        sig = inspect.signature(fn)\n"
                    "        if any(p.default is inspect.Parameter.empty and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY) for p in sig.parameters.values()):\n"
                    "            continue\n"
                    "        ran += 1\n"
                    "        try:\n"
                    "            fn()\n"
                    "            print(f'PASS {t}::{name}')\n"
                    "        except Exception as exc:\n"
                    "            failures += 1\n"
                    "            print(f'FAIL {t}::{name}: {type(exc).__name__}: {exc}')\n"
                    "print(f'Summary: {ran} test(s) run, {failures} failed (stdlib runner, no pytest in image)')\n"
                    "raise SystemExit(5 if ran == 0 else (1 if failures else 0))\n"
                )
                container_checks.append(
                    (
                        "tests",
                        f"docker({image}): tests {' '.join(targets)}",
                        ["python", "-B", "-c", runner_script, *targets],
                    )
                )
            else:
                checks_skipped.append("unit_tests (no matching tests/test_*.py found)")
        elif suffix in {".js", ".mjs", ".cjs"} and staged_target.is_file():
            image = (os.getenv("VERIPR_SANDBOX_NODE_IMAGE") or _DEFAULT_NODE_IMAGE).strip()
            container_checks.append(
                (
                    "syntax",
                    f"docker({image}): node --check {target_rel}",
                    ["node", "--check", container_target],
                )
            )
            js_tests = _find_targeted_js_tests(staged_dir, target_rel)
            if js_tests:
                container_checks.append(
                    (
                        "tests",
                        f"docker({image}): node --test {' '.join(js_tests)}",
                        ["node", "--test", *[posixpath.join("/workspace", t) for t in js_tests]],
                    )
                )
            else:
                checks_skipped.append("unit_tests (no matching *.test.js/*.spec.js found)")
        elif suffix == ".go" and staged_target.is_file():
            image = (os.getenv("VERIPR_SANDBOX_GO_IMAGE") or _DEFAULT_GO_IMAGE).strip()
            pkg_rel = Path(target_rel).parent.as_posix()
            pkg_spec = "." if pkg_rel in ("", ".") else f"./{pkg_rel}"
            container_checks.append(
                (
                    "syntax",
                    f"docker({image}): go vet {pkg_spec}",
                    [
                        "env",
                        "GOPROXY=off",
                        "GOCACHE=/tmp/go-build",
                        "GOPATH=/tmp/gopath",
                        "go",
                        "vet",
                        pkg_spec,
                    ],
                )
            )
            pkg_dir = staged_dir / Path(pkg_rel) if pkg_rel not in ("", ".") else staged_dir
            if any(pkg_dir.glob("*_test.go")):
                container_checks.append(
                    (
                        "tests",
                        f"docker({image}): go test -count=1 {pkg_spec}",
                        [
                            "env",
                            "GOPROXY=off",
                            "GOCACHE=/tmp/go-build",
                            "GOPATH=/tmp/gopath",
                            "go",
                            "test",
                            "-count=1",
                            pkg_spec,
                        ],
                    )
                )
            else:
                checks_skipped.append(f"unit_tests (no *_test.go in {pkg_spec})")
        elif suffix == ".rs" and staged_target.is_file():
            image = (os.getenv("VERIPR_SANDBOX_RUST_IMAGE") or _DEFAULT_RUST_IMAGE).strip()
            if (staged_dir / "Cargo.toml").is_file():
                container_checks.append(
                    (
                        "syntax",
                        f"docker({image}): cargo check --offline",
                        [
                            "env",
                            "CARGO_HOME=/tmp/cargo",
                            "CARGO_TARGET_DIR=/tmp/target",
                            "cargo",
                            "check",
                            "--offline",
                        ],
                    )
                )
                checks_skipped.append("unit_tests (cargo test skipped in patch-check sandbox)")
            else:
                container_checks.append(
                    (
                        "syntax",
                        f"docker({image}): rustc --emit=metadata {target_rel}",
                        [
                            "rustc",
                            "--crate-type",
                            "lib",
                            "--emit=metadata",
                            "-o",
                            "/tmp/check.rmeta",
                            container_target,
                        ],
                    )
                )
                checks_skipped.append("unit_tests (standalone .rs syntax check only)")
        else:
            return SandboxVerificationResult(
                ran=False,
                ok=False,
                verification_status="unverified",
                sandbox_mode="unverified",
                checks_run=["git apply (worktree)"],
                checks_skipped=[f"docker_sandbox (no container runner configured for {suffix or 'file'})"],
                command="git apply (no container runner)",
                exit_code=0,
                output=f"Patch applied cleanly, but no Docker checker exists for {suffix or 'file'}.",
                summary=f"No Docker test runner configured for {suffix or 'file'}; patch marked unverified.",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )

        outputs: list[str] = []
        ran_labels: list[str] = []
        checks_run: list[str] = ["git apply (worktree)", "docker (--network=none, secret-free)"]
        ran_tests = False

        for kind, label, inner_cmd in container_checks:
            active_container = f"veripr-sb-{uuid.uuid4().hex[:12]}"
            docker_cmd = _build_docker_run_cmd(staged_dir, image, inner_cmd, container_name=active_container)
            ran_labels.append(label)
            proc = subprocess.run(
                docker_cmd,
                env=clean_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                check=False,
            )
            active_container = ""
            combined = "\n".join(p for p in (proc.stdout.strip(), proc.stderr.strip()) if p).strip()
            outputs.append(f"$ {label}\n{combined or '(exit 0)'}")
            # Exit code 125/126/127 from `docker run` indicates container runtime/image error, not test failure.
            if proc.returncode in {125, 126, 127}:
                return SandboxVerificationResult(
                    ran=False,
                    ok=False,
                    verification_status="unverified",
                    sandbox_mode="unverified",
                    docker_image=image,
                    checks_run=checks_run,
                    checks_skipped=[*checks_skipped, f"docker runtime error (exit {proc.returncode})"],
                    command=" && ".join(ran_labels),
                    exit_code=proc.returncode,
                    output="\n\n".join(outputs)[:3000],
                    summary=f"Docker container could not start ({image}, exit {proc.returncode}); patch marked unverified.",
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                )
            checks_run.append(label)
            if proc.returncode != 0:
                # Exit 5 from test runner indicates zero runnable tests matched (e.g. pytest fixtures without pytest installed).
                if kind == "tests" and proc.returncode == 5:
                    checks_skipped.append(f"{label} (0 runnable tests without pytest in image)")
                    continue
                return SandboxVerificationResult(
                    ran=True,
                    ok=False,
                    verification_status="failed",
                    sandbox_mode="docker",
                    docker_image=image,
                    checks_run=checks_run,
                    checks_skipped=checks_skipped,
                    command=" && ".join(ran_labels),
                    exit_code=proc.returncode,
                    output="\n\n".join(outputs)[:3000],
                    summary=f"Docker sandbox check failed at `{label}` (exit {proc.returncode}).",
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                )
            if kind == "tests":
                ran_tests = True

        status = "verified" if (ran_tests and not checks_skipped) else "partially_verified"
        prefix = (
            "Verified in offline Docker sandbox (syntax + tests)"
            if status == "verified"
            else "Partially verified in offline Docker sandbox (syntax only)"
        )
        return SandboxVerificationResult(
            ran=True,
            ok=True,
            verification_status=status,
            sandbox_mode="docker",
            docker_image=image,
            checks_run=checks_run,
            checks_skipped=checks_skipped,
            command=" && ".join(ran_labels),
            exit_code=0,
            output="\n\n".join(outputs)[:3000],
            summary=f"{prefix} ({image}, --network=none).",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
    except subprocess.TimeoutExpired as exc:
        if active_container:
            _force_remove_container(active_container, clean_env)
        return SandboxVerificationResult(
            ran=True,
            ok=False,
            verification_status="failed",
            sandbox_mode="docker",
            command=str(exc.cmd),
            exit_code=-1,
            output=f"Docker sandbox command timed out after {timeout_seconds}s.",
            summary=f"Docker sandbox timed out after {timeout_seconds}s.",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
    finally:
        if added_worktree:
            rm_proc = subprocess.run(
                ["git", "worktree", "remove", "--force", str(wt_dir)],
                cwd=str(repo_dir),
                capture_output=True,
                check=False,
            )
            if rm_proc.returncode != 0:
                subprocess.run(
                    ["git", "worktree", "prune"],
                    cwd=str(repo_dir),
                    capture_output=True,
                    check=False,
                )
        shutil.rmtree(wt_parent, ignore_errors=True)
