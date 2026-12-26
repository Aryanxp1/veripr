from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx

from . import __version__
from .anchor import validate_patch_targets
from .diff_parser import is_sensitive_repo_path, parse_unified_diff
from .models import DiffFile, Finding, PatchOverrideAudit, TRUSTED_HUMAN_APPROVAL_SOURCES, compute_patch_hash
from .paths import resolve_veripr_home

_SLUG_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
_PR_URL_RE = re.compile(r"^https?://github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)(?:[/?#].*)?$")
_PR_REF_RE = re.compile(r"^([^/#\s]+/[^/#\s]+)#(\d+)$")
_REPO_URL_RE = re.compile(r"^https?://github\.com/([^/\s]+/[^/\s#?]+?)(?:\.git)?/?(?:[?#].*)?$")
_SHORTHAND_REPO_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*)$")


def validate_owner_repo(owner_repo: str) -> str:
    """Strictly validate GitHub owner/repo slugs against traversal and CLI flag injection."""
    clean = (owner_repo or "").strip().removesuffix(".git").strip("/")
    parts = clean.split("/")
    if len(parts) != 2:
        raise ValueError(f"Invalid GitHub repository slug: {owner_repo!r}")
    owner, repo = parts
    for seg in (owner, repo):
        if seg in {".", ".."} or ".." in seg or not _SLUG_PART_RE.match(seg):
            raise ValueError(f"Unsafe GitHub repository slug: {owner_repo!r}")
    return f"{owner}/{repo}"


def _github_headers(accept: str = "application/vnd.github+json") -> dict[str, str]:
    headers = {"Accept": accept, "User-Agent": f"VeriPR/{__version__}"}
    token = (os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _run_gh(args: list[str], *, timeout: int = 30) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", "gh CLI is not installed"
    except subprocess.TimeoutExpired:
        return 124, "", f"gh CLI timed out after {timeout}s"


def _clones_dir() -> Path:
    base = resolve_veripr_home() / "clones"
    base.mkdir(parents=True, exist_ok=True)
    return base


def ensure_cloned_github_repo(owner_repo: str) -> Path:
    """Shallow-clone or fast-forward fetch a GitHub repository into VeriPR's clones directory."""
    clean = validate_owner_repo(owner_repo)
    safe_name = clean.replace("/", "__")
    clones_root = os.path.realpath(str(_clones_dir()))
    dest_real = os.path.realpath(os.path.join(clones_root, safe_name))
    if os.path.commonpath([clones_root, dest_real]) != clones_root:
        raise ValueError(f"Clone destination escapes clones root: {owner_repo!r}")
    dest = Path(dest_real)
    url = f"https://github.com/{clean}.git"
    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}

    if (dest / ".git").is_dir():
        try:
            proc = subprocess.run(
                ["git", "pull", "--ff-only"],
                cwd=str(dest),
                env=git_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
                check=False,
            )
            if proc.returncode == 0:
                return dest
        except subprocess.TimeoutExpired:
            return dest

    if dest.exists():
        if (dest / ".git").is_dir():
            return dest

    try:
        proc = subprocess.run(
            ["git", "clone", "--depth", "5", "--", url, str(dest)],
            env=git_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"git clone {url} timed out after 90s") from exc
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
    cleaned = (ref or "").strip()
    if match := _PR_URL_RE.match(cleaned):
        return validate_owner_repo(match.group(1)), match.group(2)
    if match := _PR_REF_RE.match(cleaned):
        return validate_owner_repo(match.group(1)), match.group(2)
    raise ValueError(f"Unsupported PR reference: {ref!r}. Use owner/repo#123 or GitHub PR URL.")


def _is_safe_remote_rel_path(rel_path: str) -> bool:
    p = (rel_path or "").replace("\\", "/")
    if not p or p == "/dev/null" or p.startswith("/") or "://" in p:
        return False
    parts = [seg for seg in p.split("/") if seg]
    if any(seg in {".", ".."} for seg in parts):
        return False
    return not is_sensitive_repo_path(p)


def _fetch_pr_head_file(repo: str, head_sha: str, rel_path: str) -> str:
    if not head_sha or not _is_safe_remote_rel_path(rel_path):
        return ""
    encoded_path = quote(rel_path.lstrip("/"), safe="/")
    rc, stdout, _ = _run_gh(
        ["api", f"repos/{repo}/contents/{encoded_path}?ref={quote(head_sha, safe='')}", "--jq", ".content"],
        timeout=15,
    )
    if rc != 0 or not stdout.strip():
        return ""
    try:
        return base64.b64decode(stdout.strip()).decode("utf-8", errors="replace")
    except Exception:
        return ""


def fetch_github_pr_diff(pr_ref: str) -> tuple[list[DiffFile], str]:
    """Fetch PR diff and head file contents via `gh` CLI with authenticated HTTPS fallback."""
    repo, pr_num = parse_pr_reference(pr_ref)
    rc, stdout, stderr = _run_gh(["pr", "diff", pr_num, "--repo", repo], timeout=45)
    raw_diff = ""
    head_sha = ""

    if rc == 0 and stdout.strip():
        raw_diff = stdout
        m_rc, m_out, _ = _run_gh(["pr", "view", pr_num, "--repo", repo, "--json", "headRefOid"], timeout=15)
        if m_rc == 0:
            try:
                head_sha = str(json.loads(m_out).get("headRefOid", ""))
            except json.JSONDecodeError:
                head_sha = ""
    else:
        token = (os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
        if token:
            resp = httpx.get(
                f"https://api.github.com/repos/{repo}/pulls/{pr_num}",
                headers=_github_headers("application/vnd.github.v3.diff"),
                follow_redirects=True,
                timeout=30.0,
            )
        else:
            resp = httpx.get(
                f"https://github.com/{repo}/pull/{pr_num}.diff",
                headers={"User-Agent": f"VeriPR/{__version__}"},
                follow_redirects=True,
                timeout=30.0,
            )
        if resp.status_code != 200:
            gh_err = stderr.strip() or "gh unavailable"
            raise RuntimeError(f"Failed to fetch PR diff for {repo}#{pr_num} ({gh_err}; HTTPS {resp.status_code})")
        raw_diff = resp.text
        try:
            api_resp = httpx.get(
                f"https://api.github.com/repos/{repo}/pulls/{pr_num}",
                headers=_github_headers(),
                timeout=15.0,
            )
            if api_resp.status_code == 200:
                head_sha = str((api_resp.json().get("head") or {}).get("sha", ""))
        except Exception:
            head_sha = ""

    files = parse_unified_diff(raw_diff)
    if head_sha and re.match(r"^[0-9a-fA-F]{7,40}$", head_sha):
        for df in files:
            if df.is_binary or not _is_safe_remote_rel_path(df.new_path):
                continue
            content = _fetch_pr_head_file(repo, head_sha, df.new_path)
            if not content:
                try:
                    encoded_path = quote(df.new_path.lstrip("/"), safe="/")
                    raw_file = httpx.get(
                        f"https://raw.githubusercontent.com/{repo}/{head_sha}/{encoded_path}",
                        headers=_github_headers("text/plain"),
                        follow_redirects=True,
                        timeout=15.0,
                    )
                    if raw_file.status_code == 200:
                        content = raw_file.text
                except Exception:
                    content = ""
            df.new_content = content

    return files, f"PR {repo}#{pr_num}"


def format_pr_review_markdown(
    findings: list[Finding],
    *,
    include_verified_pending: bool = False,
) -> str:
    """Format verified findings into a GitHub PR review body (human-approved only by default)."""
    if include_verified_pending:
        selected = [f for f in findings if f.status == "verified"]
        quarantined = [f for f in findings if f.status != "verified"]
        heading = "## VeriPR Grounded Review (CI Verified Findings)"
    else:
        selected = [f for f in findings if f.status == "verified" and f.human_decision in ("approved", "applied")]
        quarantined = []
        heading = "## VeriPR Grounded Review (Human-Approved Findings)"

    if not selected:
        return ""
    lines = [heading, ""]
    for f in selected:
        loc = f"`{f.anchor.resolved_path}:{f.anchor.start_line}-{f.anchor.end_line}`"
        cites = ", ".join(f"`[[{c}]]`" for c in f.citations) or "—"
        check_lbl = f.eval_verdict.check_label or "local fallback"
        lines.append(f"### [{f.severity.upper()}] {f.title} ({loc})")
        lines.append(
            f"- **Category:** {f.category} | **Rule:** `{f.rule_matched}` | **Check:** `{check_lbl}` "
            f"| **Faithfulness:** `{f.eval_verdict.faithfulness_score:.2f}` | **Citations:** {cites}"
        )
        lines.append("")
        lines.append(f.content)
        if f.suggestion_code.strip():
            lines.append("")
            lines.append("```suggestion")
            lines.append(f.suggestion_code.rstrip())
            lines.append("```")
        lines.append("")
    if quarantined:
        lines.append(f"> *{len(quarantined)} ungrounded candidate(s) automatically blocked by VeriPR verification gates.*")
        lines.append("")
    return "\n".join(lines)


def post_github_pr_comment(
    pr_ref: str,
    findings: list[Finding],
    *,
    include_verified_pending: bool = False,
) -> tuple[bool, str]:
    """Post verified findings to a GitHub PR via `gh pr comment` or GITHUB_TOKEN REST API."""
    repo, pr_num = parse_pr_reference(pr_ref)
    body = format_pr_review_markdown(findings, include_verified_pending=include_verified_pending)
    if not body:
        return (
            False,
            "No verified findings to post."
            if include_verified_pending
            else "No human-approved verified findings to post.",
        )

    rc, stdout, stderr = _run_gh(["pr", "comment", pr_num, "--repo", repo, "--body", body], timeout=30)
    if rc == 0:
        return True, stdout.strip() or f"Commented on {repo}#{pr_num}"

    token = (os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
    if token:
        try:
            resp = httpx.post(
                f"https://api.github.com/repos/{repo}/issues/{pr_num}/comments",
                headers=_github_headers(),
                json={"body": body},
                timeout=20.0,
            )
            if resp.status_code in (200, 201):
                url = str(resp.json().get("html_url") or f"https://github.com/{repo}/pull/{pr_num}")
                return True, f"Commented on {repo}#{pr_num} via GitHub API ({url})"
            return False, f"GitHub API HTTP {resp.status_code}: {resp.text[:300]}"
        except Exception as exc:
            return False, f"GitHub API request failed: {exc}"

    return False, stderr.strip() or "gh pr comment failed (set GITHUB_TOKEN or login with gh auth)"


def apply_approved_patch(
    repo_path: str | Path,
    finding: Finding,
    *,
    allow_unverified_override: bool = False,
    override_reason: str = "",
    override_actor: str = "local",
    require_trusted_approval_source: bool = True,
    approval_token: str = "",
    approval_auth_id: str = "",
    channel_id: str = "",
    memory: object | None = None,
    owner_id: str = "local",
    run_id: str = "",
    require_authorization: bool = True,
) -> tuple[bool, str]:
    """
    Fail-closed patch application: requires verified finding, trusted UI human approval,
    single-use short-lived authorization bound to (owner, run, finding, exact patch_hash),
    single-target safety, a git repository passing `git apply --check`, AND a verified Docker sandbox run
    (`sandbox_mode='docker'`, `ran=True`, `ok=True`, `verification_status='verified'`).
    Explicit audited override is permitted ONLY when sandbox did NOT fail and reason >= 12 chars.
    """
    if finding.status != "verified":
        return False, f"Refusing patch apply: finding status is {finding.status}, not verified."
    if finding.human_decision != "approved":
        return False, f"Refusing patch apply: human approval required (current={finding.human_decision})."
    if finding.human_decision_source == "mcp_agent":
        return False, (
            "Refusing patch apply: automated MCP agent approvals are not trusted as independent human authorization. "
            "Confirm approval in an authenticated VeriPR UI session first."
        )
    if require_trusted_approval_source and finding.human_decision_source not in TRUSTED_HUMAN_APPROVAL_SOURCES:
        return False, (
            f"Refusing patch apply: trusted interactive UI approval provenance is required "
            f"(current source={finding.human_decision_source!r}; confirm approval in VeriPR Studio, Desktop, or Mobile)."
        )
    if not finding.patch_diff.strip():
        return False, "Finding has no generated patch diff."
    if finding.patch_valid is False:
        return False, "Refusing patch apply: patch failed git apply --check validation."

    current_patch_hash = compute_patch_hash(finding)
    if finding.approved_patch_hash and finding.approved_patch_hash != current_patch_hash:
        return False, "Refusing patch apply: patch content changed after human approval (patch hash mismatch)."

    if require_authorization:
        if memory is None or not run_id:
            return False, "Refusing patch apply: server-side single-use approval authorization context is required."
        if approval_token:
            _, auth_err = memory.validate_patch_authorization(  # type: ignore[attr-defined]
                approval_token,
                owner_id=owner_id,
                run_id=run_id,
                finding_id=finding.id,
                patch_hash=current_patch_hash,
                channel_id=channel_id,
            )
        elif approval_auth_id:
            _, auth_err = memory.validate_patch_authorization_by_id(  # type: ignore[attr-defined]
                approval_auth_id,
                owner_id=owner_id,
                run_id=run_id,
                finding_id=finding.id,
                patch_hash=current_patch_hash,
                channel_id=channel_id,
            )
        else:
            auth_err = "Missing single-use approval_token; confirm approval in an authenticated VeriPR UI session first."
        if auth_err:
            return False, f"Refusing patch apply: {auth_err}"

    allowed_target = finding.anchor.resolved_path or finding.path
    ok_target, target_msg = validate_patch_targets(finding.patch_diff, allowed_path=allowed_target)
    if not ok_target:
        return False, target_msg

    repo_dir = Path(repo_path).resolve()
    if not (repo_dir / ".git").exists():
        return False, "Refusing patch apply: target path is not a git repository (cannot run git apply --check)."

    sb = finding.sandbox_verification
    if sb is not None and (sb.verification_status == "failed" or (sb.ran and not sb.ok)):
        return False, (
            f"Refusing patch apply: isolated sandbox verification failed "
            f"({sb.summary or sb.command}). Failed checks cannot be overridden."
        )

    docker_verified = (
        sb is not None
        and sb.sandbox_mode == "docker"
        and sb.ran is True
        and sb.ok is True
        and sb.verification_status == "verified"
    )
    override_note = ""
    if not docker_verified:
        sb_state = sb.verification_status if sb is not None else "none"
        if not allow_unverified_override:
            return False, (
                f"Refusing patch apply: verified Docker sandbox execution is required "
                f"(sandbox_mode='docker', ran=true, ok=true, verification_status='verified'; current={sb_state}). "
                "Run Verify in Sandbox first, or pass an explicit audited override with reason >= 12 chars."
            )
        clean_reason = (override_reason or "").strip()
        if len(clean_reason) < 12:
            return False, (
                "Refusing patch apply: explicit unverified override requires an audit reason of at least 12 characters."
            )
        finding.patch_override_audit = PatchOverrideAudit(
            used=True,
            reason=clean_reason,
            actor=override_actor,
            timestamp=datetime.now(timezone.utc).isoformat(),
            sandbox_status_at_override=sb_state,
        )
        override_note = f" [AUDITED OVERRIDE by {override_actor} (sandbox={sb_state}): {clean_reason}]"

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

    if require_authorization and memory is not None:
        if approval_token:
            _, consume_err = memory.consume_patch_authorization(  # type: ignore[attr-defined]
                approval_token,
                owner_id=owner_id,
                run_id=run_id,
                finding_id=finding.id,
                patch_hash=current_patch_hash,
                channel_id=channel_id,
            )
        else:
            _, consume_err = memory.consume_patch_authorization_by_id(  # type: ignore[attr-defined]
                approval_auth_id,
                owner_id=owner_id,
                run_id=run_id,
                finding_id=finding.id,
                patch_hash=current_patch_hash,
                channel_id=channel_id,
            )
        if consume_err:
            return False, f"Refusing patch apply: {consume_err}"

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
    return (
        True,
        f"Applied verified patch to {finding.anchor.resolved_path}:{finding.anchor.start_line}-{finding.anchor.end_line}{override_note}",
    )
