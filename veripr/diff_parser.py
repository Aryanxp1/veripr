from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Literal

from .models import DiffFile, DiffLine, Hunk

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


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


def load_git_diff(
    repo_path: str | Path,
    *,
    mode: Literal["workspace", "staged", "range", "commit"] = "workspace",
    base_ref: str | None = None,
    head_ref: str | None = None,
    commit: str | None = None,
) -> tuple[list[DiffFile], str]:
    """Load unified diff and file contents from a local git repository."""
    repo_dir = Path(repo_path).resolve()
    if not (repo_dir / ".git").exists():
        # Support worktrees or nested subdirectories inside a git repo
        top = _run_git(repo_dir, ["rev-parse", "--show-toplevel"]).strip()
        repo_dir = Path(top)

    if mode == "commit":
        if not commit:
            raise ValueError("commit is required when mode='commit'")
        raw_diff = _run_git(repo_dir, ["show", "--format=", "--unified=5", commit])
        label = f"commit {commit[:12]}"
        old_ref, new_ref = f"{commit}~1", commit
    elif mode == "range":
        b_ref = base_ref or "HEAD~1"
        h_ref = head_ref or "HEAD"
        raw_diff = _run_git(repo_dir, ["diff", "--unified=5", f"{b_ref}..{h_ref}"])
        label = f"{b_ref}..{h_ref}"
        old_ref, new_ref = b_ref, h_ref
    elif mode == "staged":
        raw_diff = _run_git(repo_dir, ["diff", "--cached", "--unified=5"])
        label = "staged changes"
        old_ref, new_ref = "HEAD", None
    else:
        raw_diff = _run_git(repo_dir, ["diff", "HEAD", "--unified=5"])
        label = "workspace diff vs HEAD"
        old_ref, new_ref = "HEAD", None

    files = parse_unified_diff(raw_diff)
    for df in files:
        if df.is_binary:
            continue
        if df.old_path and df.old_path != "/dev/null":
            df.old_content = _try_git_show(repo_dir, old_ref, df.old_path)
        if df.new_path and df.new_path != "/dev/null":
            if new_ref is None:
                df.new_content = _read_worktree_file(repo_dir, df.new_path)
            else:
                df.new_content = _try_git_show(repo_dir, new_ref, df.new_path)

    return files, label
