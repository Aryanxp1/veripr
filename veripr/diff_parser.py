from __future__ import annotations

import fnmatch
import os
import re
import subprocess
from pathlib import Path
from typing import Literal

from .models import DiffFile, DiffLine, Hunk

_SKIP_SCAN_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".turbo",
    ".pytest_cache",
}
_SCAN_EXTENSIONS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".kt", ".cs", ".cpp", ".c", ".h", ".hpp",
    ".rb", ".php", ".swift", ".sol", ".sh", ".ps1", ".sql",
    ".yaml", ".yml", ".toml", ".json",
}

_SENSITIVE_FILENAMES = {
    ".env",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "credentials.json",
    "service-account.json",
}
_SAFE_ENV_TEMPLATES = {
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.dist",
}
_SENSITIVE_EXTENSIONS = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
}
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


def is_sensitive_repo_path(rel_path: str) -> bool:
    """Return True when a repository-relative path points to secrets, credentials, or .git internals."""
    cleaned = (rel_path or "").replace("\\", "/").lstrip("/")
    if not cleaned:
        return False
    parts = [p.lower() for p in cleaned.split("/") if p]
    if ".git" in parts:
        return True
    name = parts[-1]
    if name in _SAFE_ENV_TEMPLATES:
        return False
    if name in _SENSITIVE_FILENAMES or name.startswith(".env."):
        return True
    if Path(name).suffix.lower() in _SENSITIVE_EXTENSIONS:
        return True
    return False


def validate_git_ref(ref: str, *, label: str = "git ref") -> str:
    """Reject flag-like or malformed git refs that could inject git CLI options."""
    cleaned = (ref or "").strip()
    if not cleaned:
        raise ValueError(f"Empty {label}.")
    if cleaned.startswith("-"):
        raise ValueError(f"Invalid {label} {cleaned!r}: cannot start with '-'.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"Invalid {label} {cleaned!r}: whitespace or control characters are disallowed.")
    if "@{" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"Invalid {label} {cleaned!r}: unsafe ref syntax.")
    return cleaned


def _strip_diff_prefix(path: str) -> str:
    if path == "/dev/null":
        return "/dev/null"
    if path.startswith("a/") or path.startswith("b/"):
        return path[2:]
    return path


def parse_unified_diff(raw_diff: str) -> list[DiffFile]:
    """Parse multi-file unified git diff text into structured DiffFile objects."""
    if not raw_diff or not raw_diff.strip():
        return []

    lines = raw_diff.splitlines()
    files: list[DiffFile] = []
    current: DiffFile | None = None
    current_lines: list[str] = []
    current_hunk: Hunk | None = None
    old_ln = 0
    new_ln = 0

    def _flush_hunk() -> None:
        nonlocal current_hunk
        if current is not None and current_hunk is not None:
            current.hunks.append(current_hunk)
            current_hunk = None

    def _flush_file() -> None:
        nonlocal current, current_lines
        _flush_hunk()
        if current is not None:
            current.raw_diff = "\n".join(current_lines)
            files.append(current)
            current = None
            current_lines = []

    for line in lines:
        if line.startswith("diff --git "):
            _flush_file()
            parts = line[len("diff --git ") :].split(" ", 1)
            old_p = _strip_diff_prefix(parts[0].strip()) if parts else ""
            new_p = _strip_diff_prefix(parts[1].strip()) if len(parts) > 1 else old_p
            current = DiffFile(old_path=old_p, new_path=new_p, status="modified")
            current_lines = [line]
            continue

        if current is None:
            if line.startswith("--- ") or line.startswith("+++ ") or line.startswith("@@ "):
                current = DiffFile(old_path="", new_path="", status="modified")
                current_lines = []
            else:
                continue

        current_lines.append(line)

        if line.startswith("new file mode "):
            current.status = "added"
            current.old_path = "/dev/null"
        elif line.startswith("deleted file mode "):
            current.status = "deleted"
            current.new_path = "/dev/null"
        elif line.startswith("rename from "):
            current.status = "renamed"
            current.old_path = line[len("rename from ") :].strip()
        elif line.startswith("rename to "):
            current.status = "renamed"
            current.new_path = line[len("rename to ") :].strip()
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            current.is_binary = True
        elif line.startswith("--- "):
            raw_old = line[4:].strip().split("\t", 1)[0]
            current.old_path = _strip_diff_prefix(raw_old)
            if current.old_path == "/dev/null":
                current.status = "added"
        elif line.startswith("+++ "):
            raw_new = line[4:].strip().split("\t", 1)[0]
            current.new_path = _strip_diff_prefix(raw_new)
            if current.new_path == "/dev/null":
                current.status = "deleted"
        elif match := _HUNK_HEADER_RE.match(line):
            _flush_hunk()
            old_start = int(match.group(1))
            old_count = int(match.group(2)) if match.group(2) is not None else 1
            new_start = int(match.group(3))
            new_count = int(match.group(4)) if match.group(4) is not None else 1
            old_ln = old_start
            new_ln = new_start
            current_hunk = Hunk(
                old_start=old_start,
                old_count=old_count,
                new_start=new_start,
                new_count=new_count,
                header=match.group(5).strip(),
            )
        elif current_hunk is not None:
            if line.startswith("+"):
                current_hunk.lines.append(
                    DiffLine(kind="added", old_line=None, new_line=new_ln, content=line[1:])
                )
                new_ln += 1
            elif line.startswith("-"):
                current_hunk.lines.append(
                    DiffLine(kind="deleted", old_line=old_ln, new_line=None, content=line[1:])
                )
                old_ln += 1
            elif line.startswith(" ") or line == "":
                content = line[1:] if line.startswith(" ") else ""
                current_hunk.lines.append(
                    DiffLine(kind="context", old_line=old_ln, new_line=new_ln, content=content)
                )
                old_ln += 1
                new_ln += 1

    _flush_file()
    return files


def _run_git(repo_dir: Path, args: list[str]) -> str:
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def _try_git_show(repo_dir: Path, ref: str, rel_path: str) -> str:
    if not rel_path or rel_path == "/dev/null":
        return ""
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "show", f"{ref}:{rel_path}"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    return proc.stdout if proc.returncode == 0 else ""


def _read_worktree_file(repo_dir: Path, rel_path: str, max_bytes: int = 512_000) -> str:
    if not rel_path or rel_path == "/dev/null":
        return ""
    root = os.path.realpath(str(repo_dir))
    candidate = os.path.realpath(os.path.join(root, rel_path))
    if os.path.commonpath([root, candidate]) != root:
        return ""
    p = Path(candidate)
    if not p.is_file() or p.stat().st_size > max_bytes:
        return ""
    return p.read_text(encoding="utf-8", errors="replace")


_PRIORITY_SOURCE_EXTS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".kt", ".cs", ".cpp", ".c", ".rb", ".php", ".swift", ".sol", ".sql",
}


def _scan_priority_key(rel: str) -> tuple[int, int, str]:
    """Rank core application source files ahead of configs, workflows, tests, and package stubs."""
    low = rel.lower()
    p = Path(low)
    ext = p.suffix
    is_config_or_ci = low.startswith(".github/") or ext in {".yaml", ".yml", ".toml", ".json", ".sh", ".ps1"}
    is_test = "/tests/" in f"/{low}" or p.name.startswith("test_") or ".test." in p.name or ".spec." in p.name
    is_init = p.name in {"__init__.py", "__main__.py", "setup.py"}
    if ext in _PRIORITY_SOURCE_EXTS and not is_test and not is_init:
        return (0, low.count("/"), rel)
    if ext in _PRIORITY_SOURCE_EXTS and is_init:
        return (1, low.count("/"), rel)
    if is_test:
        return (2, low.count("/"), rel)
    if is_config_or_ci:
        return (3, low.count("/"), rel)
    return (4, low.count("/"), rel)


def load_scan_files(
    repo_path: str | Path,
    *,
    include_paths: list[str] | None = None,
    exclude_globs: list[str] | None = None,
    max_files: int = 12,
    max_lines_per_file: int = 250,
) -> tuple[list[DiffFile], str]:
    """Audit full repository source files cleanly when running in scan mode or on repos with no uncommitted diffs."""
    repo_dir = Path(repo_path).resolve()
    if not repo_dir.is_dir():
        raise ValueError(f"Repository directory does not exist: {repo_path}")

    rel_candidates: list[str] = []
    if (repo_dir / ".git").exists():
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "ls-files"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        if proc.returncode == 0:
            rel_candidates = [ln.strip().replace("\\", "/") for ln in proc.stdout.splitlines() if ln.strip()]

    if not rel_candidates:
        for root_dir, dirnames, filenames in os.walk(repo_dir):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_SCAN_DIRS and not d.startswith("."))
            for fname in sorted(filenames):
                full = Path(root_dir) / fname
                rel = full.relative_to(repo_dir).as_posix()
                rel_candidates.append(rel)

    inc_norms = [p.strip().replace("\\", "/").strip("/") for p in (include_paths or []) if p.strip()]
    exc_globs = [g.strip() for g in (exclude_globs or []) if g.strip()]

    selected: list[DiffFile] = []
    for rel in sorted(rel_candidates, key=_scan_priority_key):
        if len(selected) >= max_files:
            break
        parts = rel.split("/")
        if any(p in _SKIP_SCAN_DIRS for p in parts[:-1]) or is_sensitive_repo_path(rel):
            continue
        if inc_norms and not any(rel == inc or rel.startswith(inc + "/") or fnmatch.fnmatch(rel, inc) for inc in inc_norms):
            continue
        if exc_globs and any(fnmatch.fnmatch(rel, ex) for ex in exc_globs):
            continue
        suffix = Path(rel).suffix.lower()
        if suffix not in _SCAN_EXTENSIONS:
            continue
        if rel.endswith(("package-lock.json", "yarn.lock", "pnpm-lock.yaml")):
            continue
        text = _read_worktree_file(repo_dir, rel, max_bytes=128_000)
        if not text or "\x00" in text:
            continue
        all_lines = text.splitlines()
        excerpt_lines = all_lines[:max_lines_per_file]
        if not excerpt_lines:
            continue
        diff_lines = [
            DiffLine(kind="added", old_line=None, new_line=idx + 1, content=ln)
            for idx, ln in enumerate(excerpt_lines)
        ]
        hunk = Hunk(
            old_start=0,
            old_count=0,
            new_start=1,
            new_count=len(excerpt_lines),
            header=f"scan {rel}",
            lines=diff_lines,
        )
        raw_lines = [
            f"diff --git a/{rel} b/{rel}",
            "new file mode 100644",
            "--- /dev/null",
            f"+++ b/{rel}",
            f"@@ -0,0 +1,{len(excerpt_lines)} @@ scan",
            *[f"+{ln}" for ln in excerpt_lines],
        ]
        selected.append(
            DiffFile(
                old_path="/dev/null",
                new_path=rel,
                status="added",
                raw_diff="\n".join(raw_lines),
                hunks=[hunk],
                new_content=text,
                old_content="",
            )
        )

    scope_desc = ", ".join(inc_norms) if inc_norms else "repository"
    return selected, f"scan: {scope_desc} ({len(selected)} files)"


def _has_git_commit(repo_dir: Path, ref: str = "HEAD") -> bool:
    proc = subprocess.run(
        ["git", "rev-parse", "--verify", ref],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return proc.returncode == 0


def load_git_diff(
    repo_path: str | Path,
    *,
    mode: Literal["auto", "workspace", "staged", "range", "commit", "scan"] = "workspace",
    base_ref: str | None = None,
    head_ref: str | None = None,
    commit: str | None = None,
    include_paths: list[str] | None = None,
    exclude_globs: list[str] | None = None,
    max_files: int = 12,
) -> tuple[list[DiffFile], str]:
    """Load unified diff or full-file scan contents cleanly from a local git repository."""
    repo_dir = Path(repo_path).resolve()
    if not repo_dir.is_dir():
        raise ValueError(
            f"Repository path does not exist locally: {repo_path}. Pass a local folder path, a GitHub repo URL (https://github.com/owner/repo), or a GitHub PR URL."
        )

    if mode == "scan":
        return load_scan_files(
            repo_dir,
            include_paths=include_paths,
            exclude_globs=exclude_globs,
            max_files=max_files,
        )

    if not (repo_dir / ".git").exists():
        try:
            top = _run_git(repo_dir, ["rev-parse", "--show-toplevel"]).strip()
            repo_dir = Path(top)
        except Exception:
            if mode == "auto":
                return load_scan_files(repo_dir, include_paths=include_paths, exclude_globs=exclude_globs, max_files=max_files)
            raise

    if mode == "auto":
        if _has_git_commit(repo_dir, "HEAD"):
            ws_files, ws_label = load_git_diff(repo_dir, mode="workspace")
            if ws_files:
                return ws_files, ws_label
        st_files, st_label = load_git_diff(repo_dir, mode="staged")
        if st_files:
            return st_files, st_label
        if _has_git_commit(repo_dir, "HEAD~1"):
            rng_files, rng_label = load_git_diff(repo_dir, mode="range", base_ref="HEAD~1", head_ref="HEAD")
            if rng_files:
                return rng_files, rng_label
        return load_scan_files(repo_dir, include_paths=include_paths, exclude_globs=exclude_globs, max_files=max_files)

    if mode == "commit":
        target_commit = validate_git_ref(commit or "HEAD", label="commit")
        raw_diff = _run_git(repo_dir, ["show", "--format=", "--unified=5", target_commit, "--"])
        label = f"commit {target_commit[:12]}"
        old_ref, new_ref = f"{target_commit}~1", target_commit
    elif mode == "range":
        b_ref = validate_git_ref(base_ref or "HEAD~1", label="base_ref")
        h_ref = validate_git_ref(head_ref or "HEAD", label="head_ref")
        mb_proc = subprocess.run(
            ["git", "merge-base", b_ref, h_ref],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        merge_base = mb_proc.stdout.strip() if mb_proc.returncode == 0 else ""
        if merge_base:
            raw_diff = _run_git(repo_dir, ["diff", "--unified=5", f"{b_ref}...{h_ref}", "--"])
            label = f"{b_ref}...{h_ref}"
            old_ref, new_ref = merge_base, h_ref
        else:
            raw_diff = _run_git(repo_dir, ["diff", "--unified=5", f"{b_ref}..{h_ref}", "--"])
            label = f"{b_ref}..{h_ref}"
            old_ref, new_ref = b_ref, h_ref
    elif mode == "staged":
        raw_diff = _run_git(repo_dir, ["diff", "--cached", "--unified=5"])
        label = "staged changes"
        old_ref, new_ref = "HEAD", None
    else:
        if _has_git_commit(repo_dir, "HEAD"):
            raw_diff = _run_git(repo_dir, ["diff", "HEAD", "--unified=5"])
            label = "workspace diff vs HEAD"
            old_ref, new_ref = "HEAD", None
        else:
            raw_diff = _run_git(repo_dir, ["diff", "--cached", "--unified=5"])
            label = "staged changes"
            old_ref, new_ref = "HEAD", None

    inc_norms = [p.strip().replace("\\", "/").strip("/") for p in (include_paths or []) if p.strip()]
    exc_globs = [g.strip().replace("\\", "/") for g in (exclude_globs or []) if g.strip()]
    files: list[DiffFile] = []
    for df in parse_unified_diff(raw_diff):
        rel = df.display_path
        if is_sensitive_repo_path(rel):
            continue
        if inc_norms and not any(rel == inc or rel.startswith(inc + "/") or fnmatch.fnmatch(rel, inc) for inc in inc_norms):
            continue
        if exc_globs and any(fnmatch.fnmatch(rel, ex) for ex in exc_globs):
            continue
        if not df.is_binary:
            if df.old_path and df.old_path != "/dev/null" and _has_git_commit(repo_dir, old_ref):
                df.old_content = _try_git_show(repo_dir, old_ref, df.old_path)
            if df.new_path and df.new_path != "/dev/null":
                if new_ref is None:
                    df.new_content = _read_worktree_file(repo_dir, df.new_path)
                else:
                    df.new_content = _try_git_show(repo_dir, new_ref, df.new_path)
        files.append(df)

    return files, label
