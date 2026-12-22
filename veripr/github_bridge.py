from __future__ import annotations

import base64
import json
import re
import subprocess
from pathlib import Path

from .diff_parser import parse_unified_diff
from .models import DiffFile, Finding

_PR_URL_RE = re.compile(r"https?://github\.com/([^/]+/[^/]+)/pull/(\d+)")
_PR_REF_RE = re.compile(r"^([^/#\s]+/[^/#\s]+)#(\d+)$")


def parse_pr_reference(ref: str) -> tuple[str, str]:
    """Parse 'owner/repo#123' or 'https://github.com/owner/repo/pull/123'."""
    if match := _PR_URL_RE.match(ref.strip()):
        return match.group(1), match.group(2)
    if match := _PR_REF_RE.match(ref.strip()):
        return match.group(1), match.group(2)
    raise ValueError(f"Unsupported PR reference: {ref!r}. Use owner/repo#123 or GitHub PR URL.")


def _fetch_pr_head_file(repo: str, head_sha: str, rel_path: str) -> str:
    if not head_sha or not rel_path or rel_path == "/dev/null":
        return ""
    proc = subprocess.run(
        ["gh", "api", f"repos/{repo}/contents/{rel_path}?ref={head_sha}", "--jq", ".content"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return ""
    try:
        return base64.b64decode(proc.stdout.strip()).decode("utf-8", errors="replace")
    except Exception:
        return ""


def fetch_github_pr_diff(pr_ref: str) -> tuple[list[DiffFile], str]:
    """Fetch PR diff and head file contents via authenticated `gh` without executing target code."""
    repo, pr_num = parse_pr_reference(pr_ref)
    proc = subprocess.run(
        ["gh", "pr", "diff", pr_num, "--repo", repo],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"gh pr diff failed for {repo}#{pr_num}: {proc.stderr.strip()}")
    files = parse_unified_diff(proc.stdout)

    head_sha = ""
    meta = subprocess.run(
        ["gh", "pr", "view", pr_num, "--repo", repo, "--json", "headRefOid"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if meta.returncode == 0:
        try:
            head_sha = str(json.loads(meta.stdout).get("headRefOid", ""))
        except json.JSONDecodeError:
            head_sha = ""

    if head_sha:
        for df in files:
            if not df.is_binary and df.new_path and df.new_path != "/dev/null":
                df.new_content = _fetch_pr_head_file(repo, head_sha, df.new_path)

    return files, f"PR {repo}#{pr_num}"


def format_pr_review_markdown(findings: list[Finding]) -> str:
    """Format only human-approved, verified findings into a GitHub PR review body."""
    approved = [f for f in findings if f.status == "verified" and f.human_decision in ("approved", "applied")]
    if not approved:
        return ""
    lines = ["## VeriPR Grounded Review (Human-Approved Findings)", ""]
    for f in approved:
        loc = f"`{f.anchor.resolved_path}:{f.anchor.start_line}-{f.anchor.end_line}`"
        cites = ", ".join(f"`[[{c}]]`" for c in f.citations)
        lines.append(f"### [{f.severity.upper()}] {f.title} ({loc})")
        lines.append(f"- **Category:** {f.category} | **Rule:** `{f.rule_matched}` | **Faithfulness:** `{f.eval_verdict.faithfulness_score:.2f}` | **Citations:** {cites}")
        lines.append("")
        lines.append(f.content)
        if f.suggestion_code.strip():
            lines.append("")
            lines.append("```suggestion")
            lines.append(f.suggestion_code.rstrip())
            lines.append("```")
        lines.append("")
    return "\n".join(lines)


def post_github_pr_comment(pr_ref: str, findings: list[Finding]) -> tuple[bool, str]:
    """Post human-approved findings to a GitHub PR via `gh pr comment`. Never runs without approved findings."""
    repo, pr_num = parse_pr_reference(pr_ref)
    body = format_pr_review_markdown(findings)
    if not body:
        return False, "No human-approved verified findings to post."
    proc = subprocess.run(
        ["gh", "pr", "comment", pr_num, "--repo", repo, "--body", body],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if proc.returncode == 0:
        return True, proc.stdout.strip() or f"Commented on {repo}#{pr_num}"
    return False, proc.stderr.strip() or "gh pr comment failed"


def apply_approved_patch(repo_path: str | Path, finding: Finding) -> tuple[bool, str]:
    """Apply patch ONLY if finding is verified, human-approved, and passes git apply --check."""
    if finding.status != "verified":
        return False, f"Refusing patch apply: finding status is {finding.status}, not verified."
    if finding.human_decision != "approved":
        return False, f"Refusing patch apply: human approval required (current={finding.human_decision})."
    if not finding.patch_diff.strip():
        return False, "Finding has no generated patch diff."

    repo_dir = Path(repo_path).resolve()
    check_proc = subprocess.run(
        ["git", "apply", "--check", "-"],
        cwd=str(repo_dir),
        input=finding.patch_diff,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if check_proc.returncode != 0:
        return False, f"git apply --check failed: {check_proc.stderr.strip()}"

    apply_proc = subprocess.run(
        ["git", "apply", "-"],
        cwd=str(repo_dir),
        input=finding.patch_diff,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if apply_proc.returncode != 0:
        return False, f"git apply failed: {apply_proc.stderr.strip()}"
    return True, f"Applied verified patch to {finding.anchor.resolved_path}:{finding.anchor.start_line}-{finding.anchor.end_line}"
