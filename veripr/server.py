from __future__ import annotations

import html
import os
import re
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import VeriPRAgent
from .anchor import compute_line_diff
from .benchmark import run_benchmark
from .evaluation import evaluate_finding
from .github_bridge import apply_approved_patch, fetch_github_pr_diff, post_github_pr_comment
from .memory import VeriPRMemoryStore
from .models import Finding, ReviewRun

_WEB_DIR = Path(__file__).resolve().parent / "web"
_ASSETS_DIR = _WEB_DIR / "assets"
_STATIC_DIR = _WEB_DIR / "static"


def _finding_compare_key(f: Finding) -> tuple[str, str, str]:
    code = (f.existing_code or f.title or f.content).strip()
    return (f.path.strip(), f.category, code)


def _render_export_html(run: ReviewRun) -> str:
    css_path = _STATIC_DIR / "style.css"
    css = css_path.read_text(encoding="utf-8") if css_path.is_file() else ""
    logo_path = _STATIC_DIR / "icons" / "logo.svg"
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
        out = []
        for idx, line in enumerate(lines):
            out.append(
                f'<div class="code-line"><span class="line-no">{base + idx}</span>'
                f'<span class="line-text">{esc(line)}</span></div>'
            )
        return "".join(out)

    cards_html: list[str] = []
    for f in run.findings:
        a = f.anchor
        loc = f"{a.resolved_path}:{a.start_line}-{a.end_line}" if a.anchored else f.path
        cites = " ".join(f'<span class="evidence-citation">[{esc(c)}]</span>' for c in f.citations)
        existing_block = ""
        if f.existing_code:
            existing_block = (
                '<div class="code-panel code-existing"><div class="code-panel-label">Existing Code</div>'
                f'<pre class="code-numbered"><code>{_code_lines(f.existing_code, a.start_line)}</code></pre></div>'
            )
        suggestion_block = ""
        if f.suggestion_code:
            suggestion_block = (
                '<div class="code-panel code-suggestion"><div class="code-panel-label">Suggested Change</div>'
                f'<pre class="code-numbered code-gutter-offset"><code>{esc(f.suggestion_code)}</code></pre></div>'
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


class ReviewRequest(BaseModel):
    repo_path: str = Field(..., min_length=1)
    mode: Literal["workspace", "staged", "range", "commit"] = "workspace"
    base_ref: str | None = None
    head_ref: str | None = None
    commit: str | None = None
    pr_ref: str | None = None
    model: str | None = None


class DecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    reason: str = ""


class PostPRRequest(BaseModel):
    pr_ref: str = Field(..., min_length=3)


def _allowed_hosts() -> set[str]:
    raw = os.getenv("VERIPR_ALLOWED_HOSTS", "127.0.0.1,localhost,testserver")
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def create_app(db_path: str | Path | None = None) -> FastAPI:
    app = FastAPI(title="VeriPR Studio", version="0.1.0")
    memory = VeriPRMemoryStore(db_path)
    if _ASSETS_DIR.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_ASSETS_DIR)), name="assets")
    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.middleware("http")
    async def host_and_security_headers(request: Request, call_next):
        host_header = (request.headers.get("host") or "").split(":", 1)[0].strip().lower()
        if host_header and host_header not in _allowed_hosts():
            return JSONResponse({"detail": f"Forbidden Host header: {host_header}"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'"
        )
        return response

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (_WEB_DIR / "index.html").read_text(encoding="utf-8")

    @app.get("/favicon.svg")
    def favicon() -> FileResponse:
        path = _WEB_DIR / "favicon.svg"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Favicon not found")
        return FileResponse(path, media_type="image/svg+xml")

    @app.get("/provider-icons-NOTICE.txt")
    def provider_notice() -> FileResponse:
        path = _WEB_DIR / "provider-icons-NOTICE.txt"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Notice not found")
        return FileResponse(path, media_type="text/plain")

    @app.get("/api/health")
    def health() -> dict[str, object]:
        return {
            "ok": True,
            "has_llm_key": bool(os.getenv("VERIPR_API_KEY") or os.getenv("OPENAI_API_KEY")),
            "has_future_agi_keys": bool(os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY")),
            "model": os.getenv("VERIPR_MODEL") or "gpt-4o-mini",
        }

    @app.get("/api/benchmark")
    def benchmark_endpoint() -> dict[str, object]:
        return run_benchmark()

    @app.get("/api/runs")
    def list_runs() -> list[dict[str, object]]:
        return memory.list_runs(limit=100)

    @app.get("/api/repos")
    def list_repos() -> list[dict[str, object]]:
        return memory.list_repos(limit=500)

    @app.get("/api/repos/{repo_id}/sessions")
    def list_repo_sessions(repo_id: str) -> dict[str, object]:
        repo_meta, sessions = memory.list_repo_sessions(repo_id)
        if repo_meta is None:
            raise HTTPException(status_code=404, detail="Repository not found")
        return {"repo": repo_meta, "sessions": sessions}

    @app.get("/api/compare")
    def compare_runs(
        before: str = Query(..., min_length=1),
        after: str = Query(..., min_length=1),
        scope: Literal["verified", "all"] = "verified",
    ) -> dict[str, object]:
        before_run = memory.get_run(before)
        if before_run is None:
            raise HTTPException(status_code=404, detail=f"Before run not found: {before}")
        after_run = memory.get_run(after)
        if after_run is None:
            raise HTTPException(status_code=404, detail=f"After run not found: {after}")

        if memory.canonical_repo_path(before_run.repo_path) != memory.canonical_repo_path(after_run.repo_path):
            raise HTTPException(status_code=400, detail="Sessions belong to different repositories")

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

        before_keys = {_finding_compare_key(f) for f in before_findings}
        after_keys = {_finding_compare_key(f) for f in after_findings}
        reviewed_paths = {df.display_path for df in after_run.diff_files}

        new_items = [f.model_dump() for f in after_findings if _finding_compare_key(f) not in before_keys]
        persisting_items = [f.model_dump() for f in after_findings if _finding_compare_key(f) in before_keys]
        resolved_items: list[dict[str, object]] = []
        not_reviewed_items: list[dict[str, object]] = []
        for f in before_findings:
            if _finding_compare_key(f) in after_keys:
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

    @app.get("/api/runs/{run_id}/export", response_class=HTMLResponse)
    def export_run(run_id: str) -> HTMLResponse:
        run = memory.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", run_id)
        return HTMLResponse(
            content=_render_export_html(run),
            headers={"Content-Disposition": f'attachment; filename="veripr-{safe_name}.html"'},
        )

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> ReviewRun:
        run = memory.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return run

    @app.get("/api/runs/{run_id}/findings/{finding_id}/line-diff")
    def finding_line_diff(run_id: str, finding_id: str) -> list[dict[str, str]]:
        run = memory.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")
        return compute_line_diff(finding.existing_code, finding.suggestion_code)

    @app.post("/api/review")
    def start_review(req: ReviewRequest) -> ReviewRun:
        try:
            agent = VeriPRAgent(model=req.model, memory=memory)
            if req.pr_ref:
                diff_files, label = fetch_github_pr_diff(req.pr_ref)
                return agent.review_diff_files(req.repo_path, diff_files, target_label=label)
            return agent.review_repository(
                req.repo_path,
                mode=req.mode,
                base_ref=req.base_ref,
                head_ref=req.head_ref,
                commit=req.commit,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/runs/{run_id}/findings/{finding_id}/decision")
    def decide_finding(run_id: str, finding_id: str, req: DecisionRequest) -> ReviewRun:
        run = memory.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")
        finding.human_decision = req.decision
        memory.record_feedback(
            repo_path=run.repo_path,
            path=finding.path,
            title=finding.title,
            existing_code=finding.existing_code,
            decision=req.decision,
            rule_matched=finding.rule_matched,
            reason=req.reason,
        )
        memory.save_run(run)
        return run

    @app.post("/api/runs/{run_id}/findings/{finding_id}/apply")
    def apply_patch(run_id: str, finding_id: str) -> dict[str, object]:
        run = memory.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")
        ok, msg = apply_approved_patch(run.repo_path, finding)
        if not ok:
            raise HTTPException(status_code=409, detail=msg)
        finding.human_decision = "applied"
        memory.save_run(run)
        return {"ok": True, "message": msg, "run": run.model_dump()}

    @app.post("/api/runs/{run_id}/post-github")
    def post_pr(run_id: str, req: PostPRRequest) -> dict[str, object]:
        run = memory.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        ok, msg = post_github_pr_comment(req.pr_ref, run.findings)
        if not ok:
            raise HTTPException(status_code=409, detail=msg)
        return {"ok": True, "message": msg}

    @app.get("/{full_path:path}", response_class=HTMLResponse)
    def spa_fallback(full_path: str) -> str:
        if full_path.startswith(("api/", "assets/", "static/")) or full_path in {"api", "assets", "static"}:
            raise HTTPException(status_code=404, detail="Not found")
        return (_WEB_DIR / "index.html").read_text(encoding="utf-8")

    return app
