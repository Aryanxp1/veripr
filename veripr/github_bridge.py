from __future__ import annotations

import base64
import json
import re
import subprocess
from pathlib import Path

import httpx

from .diff_parser import parse_unified_diff
from .models import DiffFile, Finding

_PR_URL_RE = re.compile(r"^https?://github\.com/([^/]+/[^/]+)/pull/(\d+)")
_PR_REF_RE = re.compile(r"^([^/#\s]+/[^/#\s]+)#(\d+)$")
_REPO_URL_RE = re.compile(r"^https?://github\.com/([^/\s]+/[^/\s#?]+?)(?:\.git)?/?(?:[?#].*)?$")
_SHORTHAND_REPO_RE = re.compile(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$")


def _clones_dir() -> Path:
    base = Path.home() / ".veripr" / "clones"
    base.mkdir(parents=True, exist_ok=True)
    return base


def ensure_cloned_github_repo(owner_repo: str) -> Path:
    """Shallow-clone or fast-forward fetch a GitHub repository into ~/.veripr/clones."""
    clean = owner_repo.strip().removesuffix(".git").strip("/")
    safe_name = clean.replace("/", "__")
    dest = _clones_dir() / safe_name
    url = f"https://github.com/{clean}.git"

    if (dest / ".git").is_dir():
        proc = subprocess.run(
            ["git", "pull", "--ff-only"],
            cwd=str(dest),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
            check=False,
        )
        if proc.returncode == 0:
            return dest

    if dest.exists():
        # Re-use existing clone even if upstream pull skipped/dirty, or clone fresh if invalid
        if (dest / ".git").is_dir():
            return dest

    proc = subprocess.run(
        ["git", "clone", "--depth", "5", url, str(dest)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git clone {url} failed: {proc.stderr.strip()}")
    return dest


def resolve_target_input(raw_target: str, pr_ref: str | None = None) -> tuple[Path, str | None, bool]:
    """
    Normalize a local directory path, GitHub repo URL, owner/repo slug, or GitHub PR URL/ref.
    Returns (local_repo_path, resolved_pr_ref, is_remote_clone).
    """
    cleaned = (raw_target or ".").strip()
    resolved_pr = pr_ref.strip() if pr_ref and pr_ref.strip() else None

    if resolved_pr:
        if cleaned.startswith(("http://", "https://")):
            m = _REPO_URL_RE.match(cleaned)
            if m:
                return ensure_cloned_github_repo(m.group(1)), resolved_pr, True
            pm = _PR_URL_RE.match(cleaned)
            if pm:
                return ensure_cloned_github_repo(pm.group(1)), resolved_pr, True
        local = Path(cleaned)
        if local.exists():
            return local.resolve(), resolved_pr, False
        owner_repo, _ = parse_pr_reference(resolved_pr)
        return ensure_cloned_github_repo(owner_repo), resolved_pr, True

    # If user pasted PR URL / owner/repo#123 into repo_path field directly
    if _PR_URL_RE.match(cleaned) or _PR_REF_RE.match(cleaned):
        owner_repo, _ = parse_pr_reference(cleaned)
        return ensure_cloned_github_repo(owner_repo), cleaned, True

    # If user pasted GitHub repo URL (e.g. https://github.com/Aryanxp1/catizen)
    if m := _REPO_URL_RE.match(cleaned):
        return ensure_cloned_github_repo(m.group(1)), None, True

    if cleaned.startswith(("http://", "https://")):
        raise ValueError(f"Unsupported URL: {cleaned}. Pass a GitHub repo URL (https://github.com/owner/repo) or PR URL.")

    local = Path(cleaned)
    if local.exists():
        if not local.is_dir():
            raise ValueError(f"Target path is a file, expected a directory: {cleaned}")
        return local.resolve(), None, False

    if "\\" not in cleaned and ":" not in cleaned and (sm := _SHORTHAND_REPO_RE.match(cleaned)):
        return ensure_cloned_github_repo(sm.group(1)), None, True

    raise ValueError(
        f"Local directory does not exist: {cleaned}. Check the folder path or pass a GitHub URL (https://github.com/owner/repo)."
    )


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
    """Fetch PR diff and head file contents via `gh` CLI with public HTTPS fallback."""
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
    raw_diff = ""
    head_sha = ""

    if proc.returncode == 0 and proc.stdout.strip():
        raw_diff = proc.stdout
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
    else:
        diff_url = f"https://github.com/{repo}/pull/{pr_num}.diff"
        resp = httpx.get(diff_url, follow_redirects=True, timeout=30.0)
        if resp.status_code != 200:
            gh_err = proc.stderr.strip() or "gh unavailable"
            raise RuntimeError(f"Failed to fetch PR diff for {repo}#{pr_num} ({gh_err}; HTTPS {resp.status_code})")
        raw_diff = resp.text
        try:
            api_resp = httpx.get(
                f"https://api.github.com/repos/{repo}/pulls/{pr_num}",
                headers={"Accept": "application/vnd.github+json"},
                timeout=15.0,
            )
            if api_resp.status_code == 200:
                head_sha = str((api_resp.json().get("head") or {}).get("sha", ""))
        except Exception:
            head_sha = ""

    files = parse_unified_diff(raw_diff)
    if head_sha:
        for df in files:
            if df.is_binary or not df.new_path or df.new_path == "/dev/null":
                continue
            content = _fetch_pr_head_file(repo, head_sha, df.new_path)
            if not content:
                try:
                    raw_file = httpx.get(
                        f"https://raw.githubusercontent.com/{repo}/{head_sha}/{df.new_path}",
                        follow_redirects=True,
                        timeout=15.0,
                    )
                    if raw_file.status_code == 200:
                        content = raw_file.text
                except Exception:
                    content = ""
            df.new_content = content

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
