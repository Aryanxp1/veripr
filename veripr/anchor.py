from __future__ import annotations

import re
import subprocess
from pathlib import Path

from .models import AnchorResult, DiffFile, Hunk

_WS_RE = re.compile(r"[ \t]+")


def normalize_line(line: str) -> str:
    return _WS_RE.sub(" ", line.rstrip("\r")).strip()


def split_and_normalize(snippet: str) -> list[str]:
    out = [normalize_line(line) for line in snippet.splitlines()]
    return [line for line in out if line != ""]


def _find_all_consecutive(haystack: list[tuple[int, str]], needle: list[str]) -> list[tuple[int, int]]:
    if not needle or len(haystack) < len(needle):
        return []
    n = len(needle)
    hits: list[tuple[int, int]] = []
    for idx in range(len(haystack) - n + 1):
        if all(haystack[idx + offset][1] == needle[offset] for offset in range(n)):
            span = (haystack[idx][0], haystack[idx + n - 1][0])
            if span not in hits:
                hits.append(span)
    return hits


def _match_consecutive(haystack: list[tuple[int, str]], needle: list[str]) -> tuple[int, int] | None:
    hits = _find_all_consecutive(haystack, needle)
    return hits[0] if len(hits) == 1 else None


def _unique_hunk_match(
    hunks: list[Hunk],
    needle: list[str],
    *,
    new_side: bool,
    skip_blank: bool = False,
) -> tuple[str, tuple[int, int] | None]:
    spans: list[tuple[int, int]] = []
    for hunk in hunks:
        side = _extract_hunk_side(hunk, new_side=new_side, skip_blank=skip_blank)
        for sp in _find_all_consecutive(side, needle):
            if sp not in spans:
                spans.append(sp)
            if len(spans) > 1:
                return "ambiguous", None
    if len(spans) == 1:
        return "unique", spans[0]
    return "none", None


def _extract_hunk_side(hunk: Hunk, new_side: bool, *, skip_blank: bool = False) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for dl in hunk.lines:
        if new_side and dl.kind in ("context", "added") and dl.new_line is not None:
            norm = normalize_line(dl.content)
            if skip_blank and norm == "":
                continue
            out.append((dl.new_line, norm))
        elif not new_side and dl.kind in ("context", "deleted") and dl.old_line is not None:
            norm = normalize_line(dl.content)
            if skip_blank and norm == "":
                continue
            out.append((dl.old_line, norm))
    return out


def resolve_comment_in_file(existing_code: str, diff_file: DiffFile) -> AnchorResult:
    """Resolve line range of an existing_code excerpt in a single DiffFile."""
    needle = split_and_normalize(existing_code)
    if not needle:
        return AnchorResult(
            anchored=False,
            anchor_side="none",
            resolved_path=diff_file.display_path,
            reason="existing_code is empty after normalization",
        )

    # 1. Primary: new-side hunk lines
    st, hit = _unique_hunk_match(diff_file.hunks, needle, new_side=True)
    if st == "ambiguous":
        return AnchorResult(
            anchored=False,
            anchor_side="none",
            resolved_path=diff_file.display_path,
            reason="quoted existing_code is ambiguous (>1 match in file)",
        )
    if st == "unique" and hit is not None:
        return AnchorResult(
            anchored=True,
            anchor_side="new_hunk",
            resolved_path=diff_file.display_path,
            start_line=hit[0],
            end_line=hit[1],
            reason="matched added/context lines in diff hunk",
        )

    # 2. Secondary: new-side hunk lines skipping blank lines
    st_nb, hit_nb = _unique_hunk_match(diff_file.hunks, needle, new_side=True, skip_blank=True)
    if st_nb == "ambiguous":
        return AnchorResult(
            anchored=False,
            anchor_side="none",
            resolved_path=diff_file.display_path,
            reason="quoted existing_code is ambiguous (>1 match in file)",
        )
    if st_nb == "unique" and hit_nb is not None:
        return AnchorResult(
            anchored=True,
            anchor_side="new_hunk",
            resolved_path=diff_file.display_path,
            start_line=hit_nb[0],
            end_line=hit_nb[1],
            reason="matched added/context lines in diff hunk (blank-insensitive)",
        )

    # 3. Full new file content fallback
    if diff_file.new_content:
        indexed = [
            (i + 1, normalize_line(line))
            for i, line in enumerate(diff_file.new_content.splitlines())
        ]
        non_blank = [(ln, txt) for ln, txt in indexed if txt != ""]
        hits_idx = _find_all_consecutive(indexed, needle)
        if len(hits_idx) > 1:
            return AnchorResult(
                anchored=False,
                anchor_side="none",
                resolved_path=diff_file.display_path,
                reason="quoted existing_code is ambiguous (>1 match in file)",
            )
        if len(hits_idx) == 1:
            return AnchorResult(
                anchored=True,
                anchor_side="new_file",
                resolved_path=diff_file.display_path,
                start_line=hits_idx[0][0],
                end_line=hits_idx[0][1],
                reason="matched in full new file content",
            )
        hits_nb = _find_all_consecutive(non_blank, needle)
        if len(hits_nb) > 1:
            return AnchorResult(
                anchored=False,
                anchor_side="none",
                resolved_path=diff_file.display_path,
                reason="quoted existing_code is ambiguous (>1 match in file)",
            )
        if len(hits_nb) == 1:
            return AnchorResult(
                anchored=True,
                anchor_side="new_file",
                resolved_path=diff_file.display_path,
                start_line=hits_nb[0][0],
                end_line=hits_nb[0][1],
                reason="matched in full new file content",
            )

    # 4. Old-side hunk lines (for comments addressing deleted code)
    st_old, hit_old = _unique_hunk_match(diff_file.hunks, needle, new_side=False)
    if st_old == "ambiguous":
        return AnchorResult(
            anchored=False,
            anchor_side="none",
            resolved_path=diff_file.display_path,
            reason="quoted existing_code is ambiguous (>1 match in file)",
        )
    if st_old == "unique" and hit_old is not None:
        return AnchorResult(
            anchored=True,
            anchor_side="old_hunk",
            resolved_path=diff_file.display_path,
            start_line=hit_old[0],
            end_line=hit_old[1],
            reason="matched deleted/context lines on old side",
        )

    return AnchorResult(
        anchored=False,
        anchor_side="none",
        resolved_path=diff_file.display_path,
        reason="quoted existing_code not found in diff hunks or file content",
    )


def anchor_or_relocate(
    existing_code: str,
    target_path: str,
    diff_files: list[DiffFile],
) -> AnchorResult:
    """Anchor finding in target_path, or relocate uniquely across diff_files."""
    by_path: dict[str, DiffFile] = {}
    for df in diff_files:
        if df.new_path and df.new_path != "/dev/null":
            by_path[df.new_path] = df
        if df.old_path and df.old_path != "/dev/null":
            by_path.setdefault(df.old_path, df)

    primary = by_path.get(target_path)
    if primary is not None:
        res = resolve_comment_in_file(existing_code, primary)
        if res.anchored:
            return res

    # Cross-file unique match (only moves if exactly one other file matches)
    hits: list[tuple[str, AnchorResult]] = []
    for df in diff_files:
        if df is primary:
            continue
        probe = resolve_comment_in_file(existing_code, df)
        if probe.anchored:
            hits.append((df.display_path, probe))
            if len(hits) > 1:
                return AnchorResult(
                    anchored=False,
                    anchor_side="none",
                    resolved_path=target_path,
                    reason="cross-file quote match ambiguous (>1 file matches)",
                )

    if len(hits) == 1:
        moved_path, moved = hits[0]
        return AnchorResult(
            anchored=True,
            anchor_side="relocated",
            resolved_path=moved_path,
            start_line=moved.start_line,
            end_line=moved.end_line,
            relocated=True,
            reason=f"relocated from {target_path} to unique match in {moved_path}",
        )

    return AnchorResult(
        anchored=False,
        anchor_side="none",
        resolved_path=target_path,
        reason="existing_code could not be anchored in target file or uniquely relocated",
    )


def compute_line_diff(old_text: str, new_text: str) -> list[dict[str, str]]:
    """Compute LCS line-level diff matching open-code-review's suggestdiff engine."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    m, n = len(old_lines), len(new_lines)
    if m == 0 and n == 0:
        return []

    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if old_lines[i - 1].strip().lower() == new_lines[j - 1].strip().lower():
                dp[i][j] = dp[i - 1][j - 1] + 1
            else:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])

    rev: list[dict[str, str]] = []
    i, j = m, n
    while i > 0 or j > 0:
        if i > 0 and j > 0 and old_lines[i - 1].strip().lower() == new_lines[j - 1].strip().lower():
            if old_lines[i - 1] == new_lines[j - 1]:
                rev.append({"type": "context", "content": old_lines[i - 1]})
            else:
                rev.append({"type": "added", "content": new_lines[j - 1]})
                rev.append({"type": "deleted", "content": old_lines[i - 1]})
            i -= 1
            j -= 1
        elif j > 0 and (i == 0 or dp[i][j - 1] >= dp[i - 1][j]):
            rev.append({"type": "added", "content": new_lines[j - 1]})
            j -= 1
        else:
            rev.append({"type": "deleted", "content": old_lines[i - 1]})
            i -= 1

    rev.reverse()
    return rev


def build_unified_patch(
    diff_file: DiffFile,
    start_line: int,
    end_line: int,
    suggestion_code: str,
) -> str:
    """Build a valid unified patch replacing lines [start_line, end_line] in diff_file.new_content."""
    if not suggestion_code.strip() or not diff_file.new_content or start_line <= 0 or end_line < start_line:
        return ""

    file_lines = diff_file.new_content.splitlines()
    if end_line > len(file_lines):
        return ""

    ctx_before_start = max(1, start_line - 3)
    ctx_after_end = min(len(file_lines), end_line + 3)

    before_ctx = file_lines[ctx_before_start - 1 : start_line - 1]
    target_old = file_lines[start_line - 1 : end_line]
    target_new = suggestion_code.splitlines()
    after_ctx = file_lines[end_line:ctx_after_end]

    old_count = len(before_ctx) + len(target_old) + len(after_ctx)
    new_count = len(before_ctx) + len(target_new) + len(after_ctx)
    path = diff_file.display_path

    patch_lines = [
        f"--- a/{path}",
        f"+++ b/{path}",
        f"@@ -{ctx_before_start},{old_count} +{ctx_before_start},{new_count} @@",
    ]
    patch_lines.extend(f" {line}" for line in before_ctx)
    patch_lines.extend(f"-{line}" for line in target_old)
    patch_lines.extend(f"+{line}" for line in target_new)
    patch_lines.extend(f" {line}" for line in after_ctx)
    return "\n".join(patch_lines) + "\n"


def validate_patch_targets(patch_text: str, allowed_path: str | None = None) -> tuple[bool, str]:
    """Ensure a unified patch touches only one safe repository-relative file matching allowed_path."""
    if not patch_text or not patch_text.strip():
        return False, "empty patch"

    from .diff_parser import is_sensitive_repo_path, parse_unified_diff

    for raw_line in patch_text.splitlines():
        if raw_line.startswith(("rename from ", "rename to ", "copy from ", "copy to ", "GIT binary patch")):
            return False, "Refusing patch containing rename/copy/binary directives."

    parsed = parse_unified_diff(patch_text)
    if len(parsed) != 1:
        return False, f"Refusing patch touching {len(parsed)} files; expected exactly 1 target file."

    df = parsed[0]
    if df.is_binary:
        return False, "Refusing binary patch."

    def _norm_patch_path(raw: str) -> tuple[bool, str]:
        p = (raw or "").strip().replace("\\", "/")
        if not p or p == "/dev/null":
            return True, "/dev/null"
        if p.startswith("/") or ":" in p.split("/", 1)[0]:
            return False, f"Refusing absolute or drive-qualified patch path: {raw!r}"
        parts = [seg for seg in p.split("/") if seg]
        if any(seg in {".", ".."} for seg in parts):
            return False, f"Refusing path traversal in patch: {raw!r}"
        if is_sensitive_repo_path(p):
            return False, f"Refusing patch targeting sensitive or .git path: {raw!r}"
        return True, "/".join(parts)

    ok_old, norm_old = _norm_patch_path(df.old_path)
    if not ok_old:
        return False, norm_old
    ok_new, norm_new = _norm_patch_path(df.new_path)
    if not ok_new:
        return False, norm_new

    target_paths = {p for p in (norm_old, norm_new) if p != "/dev/null"}
    if len(target_paths) != 1:
        return False, f"Refusing patch with ambiguous target paths: {df.old_path!r} -> {df.new_path!r}"
    patch_target = next(iter(target_paths))

    if allowed_path:
        allowed_norm = "/".join(seg for seg in allowed_path.replace("\\", "/").lstrip("/").split("/") if seg)
        if patch_target != allowed_norm:
            return False, f"Refusing patch targeting {patch_target!r}; finding belongs to {allowed_norm!r}."

    return True, patch_target


def validate_patch_with_git(repo_path: str | Path, patch_text: str) -> tuple[bool, str]:
    """Dry-run check whether patch applies cleanly via `git apply --check` without modifying files."""
    if not patch_text.strip():
        return False, "empty patch"
    ok_target, target_msg = validate_patch_targets(patch_text)
    if not ok_target:
        return False, target_msg
    proc = subprocess.run(
        ["git", "apply", "--check", "-"],
        cwd=str(Path(repo_path).resolve()),
        input=patch_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if proc.returncode == 0:
        return True, "git apply --check passed"
    return False, proc.stderr.strip() or "git apply --check failed"
