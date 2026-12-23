from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .anchor import validate_patch_targets
from .models import Finding, SandboxVerificationResult


def _is_untrusted_remote_clone(repo_dir: Path) -> bool:
    clones_root = os.path.realpath(str(Path.home() / ".veripr" / "clones"))
    target_real = os.path.realpath(str(repo_dir))
    try:
        return os.path.commonpath([clones_root, target_real]) == clones_root
    except ValueError:
        return False


def _find_targeted_tests(wt_dir: Path, target_rel: str) -> list[str]:
    tests_dir = wt_dir / "tests"
    if not tests_dir.is_dir():
        return []
    stem = Path(target_rel).stem.lower()
    all_tests = sorted(p.relative_to(wt_dir).as_posix() for p in tests_dir.rglob("test_*.py"))
    if not all_tests:
        return []
    matched = [t for t in all_tests if stem and stem != "__init__" and stem in Path(t).stem.lower()]
    if matched:
        return matched
    if len(all_tests) <= 5:
        return all_tests
    return []


def verify_patch_in_sandbox(
    repo_path: str | Path,
    finding: Finding,
    *,
    timeout_seconds: int = 35,
) -> SandboxVerificationResult:
    """Apply a finding patch inside an isolated git worktree and run syntax/test checks."""
    started = time.perf_counter()
    if not finding.patch_diff.strip():
        return SandboxVerificationResult(
            ran=False,
            ok=False,
            verification_status="unavailable",
            checks_skipped=["git apply", "syntax_check", "unit_tests"],
            summary="No patch_diff generated for this finding.",
        )

    allowed_target = finding.anchor.resolved_path or finding.path
    ok_target, target_msg = validate_patch_targets(finding.patch_diff, allowed_path=allowed_target)
    if not ok_target:
        return SandboxVerificationResult(
            ran=False,
            ok=False,
            verification_status="failed",
            checks_skipped=["git apply", "syntax_check", "unit_tests"],
            summary=target_msg,
        )

    repo_dir = Path(repo_path).resolve()
    if not (repo_dir / ".git").exists():
        return SandboxVerificationResult(
            ran=False,
            ok=False,
            verification_status="unavailable",
            checks_skipped=["git worktree", "git apply", "syntax_check", "unit_tests"],
            summary="Sandbox worktree verification requires a git repository.",
        )

    wt_parent = Path(tempfile.mkdtemp(prefix="veripr-sandbox-"))
    wt_dir = wt_parent / "worktree"
    added_worktree = False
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
                ran=True,
                ok=False,
                verification_status="unavailable",
                command="git worktree add --detach",
                exit_code=add_proc.returncode,
                output=(add_proc.stderr or add_proc.stdout).strip()[:2000],
                summary="Failed to create isolated git worktree.",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        added_worktree = True

        # Preserve uncommitted workspace diff inside the isolated worktree so workspace/staged patches apply cleanly.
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
                    command="git apply (workspace baseline)",
                    exit_code=ws_apply.returncode,
                    output=(ws_apply.stderr or ws_apply.stdout).strip()[:2000],
                    summary="Could not replay uncommitted workspace diff inside isolated worktree (fail-closed).",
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
                command="path containment",
                exit_code=1,
                output=f"Refusing path outside worktree: {target_rel}",
                summary="Target path escaped isolated worktree.",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        target_file = Path(target_real)
        suffix = Path(target_rel).suffix.lower()
        is_remote_clone = _is_untrusted_remote_clone(repo_dir)
        allow_repo_tests = (
            not is_remote_clone
            or os.getenv("VERIPR_SANDBOX_RUN_UNTRUSTED_TESTS") == "1"
        )

        cmds: list[tuple[str, str, list[str]]] = []
        checks_skipped: list[str] = []
        if suffix == ".py" and target_file.is_file():
            cmds.append(("syntax", f"py_compile {target_rel}", [sys.executable, "-m", "py_compile", target_rel]))
            if allow_repo_tests:
                targets = _find_targeted_tests(wt_dir, target_rel)
                if targets:
                    cmds.append(("tests", f"pytest {' '.join(targets)}", [sys.executable, "-m", "pytest", "-q", *targets]))
                else:
                    checks_skipped.append("unit_tests (no matching tests/test_*.py found)")
            else:
                checks_skipped.append("unit_tests (skipped on untrusted remote clone; set VERIPR_SANDBOX_RUN_UNTRUSTED_TESTS=1 to opt in)")
        elif suffix in {".js", ".mjs", ".cjs"} and target_file.is_file():
            if shutil.which("node"):
                cmds.append(("syntax", f"node --check {target_rel}", ["node", "--check", target_rel]))
            else:
                checks_skipped.append("syntax_check (node binary not on PATH)")
            checks_skipped.append("unit_tests (JS test runner not configured in worktree sandbox)")
        elif suffix in {".ts", ".tsx"}:
            local_tsc = wt_dir / "node_modules" / ".bin" / ("tsc.cmd" if sys.platform.startswith("win") else "tsc")
            if allow_repo_tests and (wt_dir / "tsconfig.json").is_file() and local_tsc.is_file():
                cmds.append(("tests", "tsc --noEmit", [str(local_tsc), "--noEmit"]))
            else:
                checks_skipped.append("typecheck (local tsconfig/node_modules tsc unavailable or remote clone)")
        else:
            checks_skipped.append(f"syntax_check (no automated checker configured for {suffix or 'file'})")
            checks_skipped.append("unit_tests (none configured)")

        if not cmds:
            return SandboxVerificationResult(
                ran=True,
                ok=True,
                verification_status="partially_verified",
                checks_run=["git apply (worktree)"],
                checks_skipped=checks_skipped,
                command="git apply (worktree isolated)",
                exit_code=0,
                output=f"Applied cleanly in isolated worktree against HEAD ({target_rel}).",
                summary=f"Partially verified: patch applied cleanly, but no syntax/test checker ran for {suffix or 'file'}.",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )

        outputs: list[str] = []
        ran_labels: list[str] = []
        checks_run: list[str] = ["git apply (worktree)"]
        ran_tests = False
        for kind, label, cmd in cmds:
            ran_labels.append(label)
            proc = subprocess.run(
                cmd,
                cwd=str(wt_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                check=False,
            )
            combined = "\n".join(p for p in (proc.stdout.strip(), proc.stderr.strip()) if p).strip()
            outputs.append(f"$ {label}\n{combined or '(exit 0)'}")
            checks_run.append(label)
            if proc.returncode != 0:
                return SandboxVerificationResult(
                    ran=True,
                    ok=False,
                    verification_status="failed",
                    checks_run=checks_run,
                    checks_skipped=checks_skipped,
                    command=" && ".join(ran_labels),
                    exit_code=proc.returncode,
                    output="\n\n".join(outputs)[:3000],
                    summary=f"Sandbox verification failed at `{label}` (exit {proc.returncode}).",
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                )
            if kind == "tests":
                ran_tests = True

        status = "verified" if (ran_tests and not checks_skipped) else "partially_verified"
        prefix = "Fully verified" if status == "verified" else "Partially verified (syntax only — tests skipped)"
        return SandboxVerificationResult(
            ran=True,
            ok=True,
            verification_status=status,
            checks_run=checks_run,
            checks_skipped=checks_skipped,
            command=" && ".join(ran_labels),
            exit_code=0,
            output="\n\n".join(outputs)[:3000],
            summary=f"{prefix} in isolated worktree ({' && '.join(ran_labels)}).",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
    except subprocess.TimeoutExpired as exc:
        return SandboxVerificationResult(
            ran=True,
            ok=False,
            verification_status="failed",
            command=str(exc.cmd),
            exit_code=-1,
            output=f"Command timed out after {timeout_seconds}s.",
            summary=f"Sandbox check timed out after {timeout_seconds}s.",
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
