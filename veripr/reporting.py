from __future__ import annotations

import html
from pathlib import Path
from typing import Literal

from .memory import VeriPRMemoryStore
from . import __version__
from .models import Finding, ReviewRun

_SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}
_SARIF_LEVEL = {"critical": "error", "high": "error", "medium": "warning", "low": "note"}


def should_fail_ci(run: ReviewRun, fail_on: str | None) -> tuple[bool, list[Finding]]:
    """Evaluate CI exit-code gate strictly against verified findings (never quarantined hallucinations)."""
    if not fail_on:
        return False, []
    threshold = _SEVERITY_RANK.get(fail_on.strip().lower())
    if threshold is None:
        raise ValueError(f"Unsupported --fail-on severity: {fail_on!r}")
    triggered = [
        f
        for f in run.findings
        if f.status == "verified" and _SEVERITY_RANK.get(f.severity.lower(), 0) >= threshold
    ]
    return bool(triggered), triggered


def _md_cell(value: str) -> str:
    return (value or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def render_github_step_summary(run: ReviewRun) -> str:
    """Render GitHub Actions Job Summary Markdown strictly surfacing verified findings and honest check labels."""
    verified = [f for f in run.findings if f.status == "verified"]
    quarantined = [f for f in run.findings if f.status != "verified"]
    m = run.metrics
    lines: list[str] = [
        "## VeriPR Grounded Review Summary",
        "",
        f"**Target:** `{run.target_label}` · **Run ID:** `{run.run_id}` · **Model:** `{run.model}`",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Files Changed | {m.files_changed} |",
        f"| Verified Findings | **{len(verified)}** |",
        f"| Quarantined (Blocked) | {len(quarantined)} |",
        f"| Total Tokens | {m.total_tokens:,} |",
        f"| Duration | {m.duration_ms:.0f} ms |",
        "",
    ]

    if not verified:
        lines.append("No verified findings triggered.")
        lines.append("")
    else:
        lines.extend(
            [
                "### Verified Findings",
                "",
                "| Severity | Location | Finding | Check Label | Evidence | Patch Valid |",
                "|---|---|---|---|---|---|",
            ]
        )
        for f in verified:
            loc_path = (f.anchor.resolved_path or f.path).replace("\\", "/")
            line_no = int(f.anchor.start_line or 0)
            loc = f"{loc_path}:L{line_no}" if line_no > 0 else loc_path
            cites = " ".join(f"`[[{c}]]`" for c in f.citations) or "—"
            check_lbl = f.eval_verdict.check_label or "local fallback"
            patch_lbl = "yes" if f.patch_valid else "no"
            lines.append(
                f"| `{_md_cell(f.severity)}` | `{_md_cell(loc)}` | {_md_cell(f.title)} "
                f"| `{_md_cell(check_lbl)}` | {cites} | {patch_lbl} |"
            )
        lines.append("")

    if quarantined:
        by_status: dict[str, int] = {}
        for f in quarantined:
            by_status[f.status] = by_status.get(f.status, 0) + 1
        breakdown = ", ".join(f"`{k}`: {v}" for k, v in sorted(by_status.items()))
        lines.append(f"**Blocked hallucinations ({len(quarantined)}):** {breakdown}")
        lines.append("")

    return "\n".join(lines)


def render_export_sarif(run: ReviewRun) -> dict[str, object]:
    """Export ONLY verified findings as OASIS SARIF 2.1.0 for GitHub Code Scanning & CI/CD."""
    verified = [f for f in run.findings if f.status == "verified"]
    rules_by_id: dict[str, dict[str, object]] = {}
    results: list[dict[str, object]] = []

    for f in verified:
        rule_id = f"veripr/{f.category}/{f.rule_matched or 'default'}"
        level = _SARIF_LEVEL.get(f.severity.lower(), "warning")
        if rule_id not in rules_by_id:
            rules_by_id[rule_id] = {
                "id": rule_id,
                "name": f"{f.category.title()}Rule",
                "shortDescription": {"text": f"VeriPR grounded {f.category} rule ({f.rule_matched or 'default'})"},
                "defaultConfiguration": {"level": level},
                "properties": {"tags": ["veripr", f.category, "anti-hallucination"]},
            }

        loc_path = (f.anchor.resolved_path or f.path).replace("\\", "/").lstrip("/")
        start_line = max(1, int(f.anchor.start_line or 1))
        end_line = max(start_line, int(f.anchor.end_line or start_line))
        msg_lines = [f"{f.title}: {f.content}"]
        if f.citations:
            msg_lines.append("Evidence: " + ", ".join(f"[[{c}]]" for c in f.citations))

        results.append(
            {
                "ruleId": rule_id,
                "level": level,
                "message": {"text": "\n".join(msg_lines)},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": loc_path},
                            "region": {
                                "startLine": start_line,
                                "endLine": end_line,
                                "snippet": {"text": f.existing_code[:1000]} if f.existing_code else {},
                            },
                        }
                    }
                ],
                "properties": {
                    "finding_id": f.id,
                    "severity": f.severity,
                    "category": f.category,
                    "rule_matched": f.rule_matched,
                    "faithfulness_score": round(float(f.eval_verdict.faithfulness_score), 4),
                    "groundedness_score": round(float(f.eval_verdict.groundedness_score), 4),
                    "eval_engine": f.eval_verdict.engine,
                    "check_label": f.eval_verdict.check_label,
                    "citations": list(f.citations),
                    "human_decision": f.human_decision,
                    "trace_id": run.trace_id,
                },
            }
        )

    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "VeriPR",
                        "version": __version__,
                        "informationUri": "https://github.com/Aryanxp1/veripr",
                        "rules": list(rules_by_id.values()),
                    }
                },
                "results": results,
                "properties": {
                    "run_id": run.run_id,
                    "target_label": run.target_label,
                    "model": run.model,
                    "trace_id": run.trace_id,
                    "verified_count": len(verified),
                    "quarantined_count": max(0, len(run.findings) - len(verified)),
                },
            }
        ],
    }


def finding_compare_key(f: Finding) -> tuple[str, str, str]:
    code = (f.existing_code or f.title or f.content).strip()
    return (f.path.strip(), f.category, code)


def build_compare_payload(
    memory: VeriPRMemoryStore,
    before_id: str,
    after_id: str,
    scope: Literal["verified", "all"] = "verified",
    *,
    owner_id: str | None = None,
) -> dict[str, object]:
    before_run = memory.get_run(before_id, owner_id=owner_id)
    if before_run is None:
        raise KeyError(f"Before run not found: {before_id}")
    after_run = memory.get_run(after_id, owner_id=owner_id)
    if after_run is None:
        raise KeyError(f"After run not found: {after_id}")

    if memory.canonical_repo_path(before_run.repo_path) != memory.canonical_repo_path(after_run.repo_path):
        raise ValueError("Sessions belong to different repositories")

    before_findings = (
        [f for f in before_run.findings if f.status == "verified"]
        if scope == "verified"
        else list(before_run.findings)
    )
    after_findings = (
        [f for f in after_run.findings if f.status == "verified"]
        if scope == "verified"
        else list(after_run.findings)
    )

    before_keys = {finding_compare_key(f) for f in before_findings}
    after_keys = {finding_compare_key(f) for f in after_findings}
    reviewed_paths = {df.display_path for df in after_run.diff_files}

    new_items = [f.model_dump() for f in after_findings if finding_compare_key(f) not in before_keys]
    persisting_items = [f.model_dump() for f in after_findings if finding_compare_key(f) in before_keys]
    resolved_items: list[dict[str, object]] = []
    not_reviewed_items: list[dict[str, object]] = []
    for f in before_findings:
        if finding_compare_key(f) in after_keys:
            continue
        if not reviewed_paths or f.path in reviewed_paths:
            resolved_items.append(f.model_dump())
        else:
            not_reviewed_items.append(f.model_dump())

    before_mode = memory.infer_mode(before_run.target_label)
    after_mode = memory.infer_mode(after_run.target_label)
    warning = (
        f"review modes differ ({before_mode} vs {after_mode}); the two runs may not have examined the same files"
        if before_mode != after_mode
        else ""
    )

    return {
        "repo_id": memory.repo_id_for_path(after_run.repo_path),
        "repo_name": Path(after_run.repo_path).name or after_run.repo_path,
        "repo_path": after_run.repo_path,
        "before": {
            "run_id": before_run.run_id,
            "target_label": before_run.target_label,
            "mode": before_mode,
            "created_at": before_run.created_at,
            "model": before_run.model,
            "metrics": before_run.metrics.model_dump(),
        },
        "after": {
            "run_id": after_run.run_id,
            "target_label": after_run.target_label,
            "mode": after_mode,
            "created_at": after_run.created_at,
            "model": after_run.model,
            "metrics": after_run.metrics.model_dump(),
        },
        "warning": warning,
        "buckets": [
            {"key": "new", "title": "New", "findings": new_items},
            {"key": "persisting", "title": "Persisting", "findings": persisting_items},
            {"key": "resolved", "title": "Resolved", "findings": resolved_items},
            {"key": "not_reviewed", "title": "Not reviewed", "findings": not_reviewed_items},
        ],
    }


def render_export_html(run: ReviewRun, static_dir: Path) -> str:
    css_path = static_dir / "style.css"
    css = css_path.read_text(encoding="utf-8") if css_path.is_file() else ""
    logo_path = static_dir / "icons" / "logo.svg"
    logo_svg = logo_path.read_text(encoding="utf-8") if logo_path.is_file() else ""
    esc = html.escape
    m = run.metrics
    caught = max(0, m.total_candidates - m.verified_count)
    repo_name = Path(run.repo_path).name or run.repo_path
    short_id = run.run_id[:16]

    def _code_lines(text: str, start_line: int) -> str:
        lines = (text or "").splitlines()
        if not lines:
            return ""
        base = start_line if start_line > 0 else 1
        return "".join(
            f'<div class="code-line"><span class="line-no">{base + idx}</span>'
            f'<span class="line-text">{esc(line)}</span></div>'
            for idx, line in enumerate(lines)
        )

    cards_html: list[str] = []
    for f in run.findings:
        a = f.anchor
        loc = f"{a.resolved_path}:{a.start_line}-{a.end_line}" if a.anchored else f.path
        cites = " ".join(f'<span class="evidence-citation">[{esc(c)}]</span>' for c in f.citations)
        existing_block = (
            '<div class="code-panel code-existing"><div class="code-panel-label">Existing Code</div>'
            f'<pre class="code-numbered"><code>{_code_lines(f.existing_code, a.start_line)}</code></pre></div>'
            if f.existing_code
            else ""
        )
        suggestion_block = (
            '<div class="code-panel code-suggestion"><div class="code-panel-label">Suggested Change</div>'
            f'<pre class="code-numbered code-gutter-offset"><code>{esc(f.suggestion_code)}</code></pre></div>'
            if f.suggestion_code
            else ""
        )
        diff_wrap = (
            f'<div class="comment-code-diff">{existing_block}{suggestion_block}</div>'
            if (existing_block or suggestion_block)
            else ""
        )
        reason_banner = (
            f'<div class="veripr-quarantine-note"><strong>Blocked ({esc(f.status)}):</strong> {esc(f.filter_reason)}</div>'
            if f.filter_reason and f.status != "verified"
            else ""
        )
        cards_html.append(
            f'<div class="comment-card">'
            f'<div class="comment-meta">'
            f'<span class="comment-badge severity-{esc(f.severity)}">{esc(f.severity)}</span>'
            f'<span class="comment-badge cat-{esc(f.category)}">{esc(f.category)}</span>'
            f'<span class="comment-badge veripr-status-{esc(f.status)}">{esc(f.status)}</span>'
            f'<span class="comment-badge">check: {esc(f.eval_verdict.check_label)}</span>'
            f'<span class="comment-lines">{esc(loc)}</span>'
            f'<span class="comment-badge">faithfulness {f.eval_verdict.faithfulness_score:.2f}</span>'
            f'<span class="comment-badge">HITL: {esc(f.human_decision)}</span>'
            f"</div>"
            f'<div class="comment-title"><strong>{esc(f.title)}</strong> {cites}</div>'
            f'<div class="comment-content">{esc(f.content)}</div>'
            f"{reason_banner}"
            f"{diff_wrap}"
            f"</div>"
        )

    obs_rows = "".join(
        f"<tr><td><code>[[{esc(o.obs_id)}]]</code></td><td>{esc(o.tool_name)}</td>"
        f"<td><code>{esc(o.target)}</code></td><td>{esc(o.summary)}</td></tr>"
        for o in run.observations
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>VeriPR Session Export — {esc(short_id)}</title>
<style>{css}</style>
</head>
<body class="session-page report-page">
<nav class="breadcrumb">
  <span class="nav-brand"><span class="brand-icon">{logo_svg}</span>VeriPR Viewer</span>
  <span class="sep">/</span><span class="crumb">{esc(repo_name)}</span>
  <span class="sep">/</span><span class="current">{esc(short_id)}</span>
</nav>
<main>
  <header class="session-header">
    <div class="page-heading"><h2>Session {esc(run.run_id)}</h2></div>
    <div class="meta">
      <span><strong>CWD</strong> <code>{esc(run.repo_path)}</code></span>
      <span><strong>Target</strong> <code>{esc(run.target_label)}</code></span>
      <span><strong>Model</strong> <code>{esc(run.model)}</code></span>
      <span><strong>Eval Engine</strong> <code>{esc(run.eval_engine)}</code></span>
      <span><strong>Trace</strong> <code>{esc(run.trace_id or "-")}</code></span>
      <span><strong>Created</strong> {esc(run.created_at)}</span>
    </div>
  </header>
  <section class="token-summary">
    <h3>Coverage &amp; Anti-Hallucination Gate</h3>
    <div class="token-stats">
      <div class="token-item"><div class="token-label">Files Changed</div><div class="token-value">{m.files_changed}</div></div>
      <div class="token-item"><div class="token-label">Verified Findings</div><div class="token-value">{m.verified_count}</div></div>
      <div class="token-item"><div class="token-label">Hallucinations Caught</div><div class="token-value token-value-error">{caught}</div></div>
      <div class="token-item"><div class="token-label">Avg Faithfulness</div><div class="token-value">{m.avg_faithfulness:.2f}</div></div>
      <div class="token-item"><div class="token-label">Total Tokens</div><div class="token-value">{m.total_tokens}</div></div>
      <div class="token-item"><div class="token-label">Duration</div><div class="token-value">{m.duration_ms:.0f} ms</div></div>
    </div>
  </section>
  <section class="comments-section">
    <h3>Review Comments <span class="findings-count">({len(run.findings)} total candidates)</span></h3>
    <div class="comment-groups">{"".join(cards_html) or '<p class="empty-state-text">No findings recorded.</p>'}</div>
  </section>
  <section class="comments-section">
    <h3>Evidence &amp; Observation Ledger</h3>
    <div class="table-scroll">
      <table class="table">
        <thead><tr><th>Observation</th><th>Tool</th><th>Target</th><th>Summary</th></tr></thead>
        <tbody>{obs_rows or '<tr><td colspan="4">No observations recorded.</td></tr>'}</tbody>
      </table>
    </div>
  </section>
</main>
</body>
</html>"""
