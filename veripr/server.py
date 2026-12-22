from __future__ import annotations

import json
import os
import queue
import re
import threading
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import VeriPRAgent
from .anchor import compute_line_diff
from .benchmark import run_benchmark
from .diff_parser import load_git_diff
from .github_bridge import apply_approved_patch, fetch_github_pr_diff, post_github_pr_comment, resolve_target_input
from .memory import VeriPRMemoryStore
from .models import ReviewRun
from .reporting import build_compare_payload, render_export_html
from .sandbox import verify_patch_in_sandbox

_WEB_DIR = Path(__file__).resolve().parent / "web"
_ASSETS_DIR = _WEB_DIR / "assets"
_STATIC_DIR = _WEB_DIR / "static"


class ReviewRequest(BaseModel):
    repo_path: str = Field(..., min_length=1)
    mode: Literal["auto", "workspace", "staged", "range", "commit", "scan"] = "auto"
    base_ref: str | None = None
    head_ref: str | None = None
    commit: str | None = None
    pr_ref: str | None = None
    model: str | None = None
    include_paths: list[str] | None = None
    exclude_globs: list[str] | None = None
    max_files: int = Field(default=12, ge=1, le=50)


class DecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    reason: str = ""


class PostPRRequest(BaseModel):
    pr_ref: str = Field(..., min_length=3)


def _allowed_hosts() -> set[str]:
    raw = os.getenv("VERIPR_ALLOWED_HOSTS", "127.0.0.1,localhost,testserver")
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def create_app(db_path: str | Path | None = None) -> FastAPI:
    app = FastAPI(title="VeriPR Studio", version="0.1.0", docs_url="/api/docs", redoc_url="/api/redoc")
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
        try:
            return build_compare_payload(memory, before, after, scope=scope)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/export", response_class=HTMLResponse)
    def export_run(run_id: str) -> HTMLResponse:
        run = memory.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", run_id)
        return HTMLResponse(
            content=render_export_html(run, _STATIC_DIR),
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

    @app.post("/api/review/preview")
    def preview_review(req: ReviewRequest) -> dict[str, object]:
        try:
            resolved_dir, resolved_pr, is_remote = resolve_target_input(req.repo_path, pr_ref=req.pr_ref)
            if resolved_pr:
                files, label = fetch_github_pr_diff(resolved_pr)
            else:
                eff_mode = "auto" if (is_remote and req.mode in ("workspace", "staged")) else req.mode
                files, label = load_git_diff(
                    resolved_dir,
                    mode=eff_mode,  # type: ignore[arg-type]
                    base_ref=req.base_ref,
                    head_ref=req.head_ref,
                    commit=req.commit,
                    include_paths=req.include_paths,
                    exclude_globs=req.exclude_globs,
                    max_files=req.max_files,
                )
            return {
                "repo_path": str(resolved_dir),
                "target_label": label,
                "files_count": len(files),
                "files": [
                    {
                        "path": df.display_path,
                        "status": df.status,
                        "hunks": len(df.hunks),
                    }
                    for df in files
                ],
            }
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/review")
    def start_review(req: ReviewRequest) -> ReviewRun:
        try:
            agent = VeriPRAgent(model=req.model, memory=memory)
            return agent.review_repository(
                req.repo_path,
                mode=req.mode,
                base_ref=req.base_ref,
                head_ref=req.head_ref,
                commit=req.commit,
                pr_ref=req.pr_ref,
                include_paths=req.include_paths,
                exclude_globs=req.exclude_globs,
                max_files=req.max_files,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/review/stream")
    def stream_review(req: ReviewRequest) -> StreamingResponse:
        q: queue.Queue[tuple[str, Any]] = queue.Queue()

        def _worker() -> None:
            try:
                agent = VeriPRAgent(model=req.model, memory=memory)
                run = agent.review_repository(
                    req.repo_path,
                    mode=req.mode,
                    base_ref=req.base_ref,
                    head_ref=req.head_ref,
                    commit=req.commit,
                    pr_ref=req.pr_ref,
                    include_paths=req.include_paths,
                    exclude_globs=req.exclude_globs,
                    max_files=req.max_files,
                    on_event=lambda ev: q.put(("step", ev)),
                )
                q.put(("complete", json.loads(run.model_dump_json())))
            except Exception as exc:
                q.put(("error", {"detail": str(exc)}))
            finally:
                q.put(("end", None))

        threading.Thread(target=_worker, daemon=True).start()

        def _iter_sse():
            while True:
                kind, payload = q.get()
                if kind == "end":
                    break
                yield f"event: {kind}\ndata: {json.dumps(payload)}\n\n"

        return StreamingResponse(_iter_sse(), media_type="text/event-stream")

    @app.post("/api/runs/{run_id}/findings/{finding_id}/verify-sandbox")
    def verify_sandbox(run_id: str, finding_id: str) -> dict[str, object]:
        run = memory.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        finding = next((f for f in run.findings if f.id == finding_id), None)
        if finding is None:
            raise HTTPException(status_code=404, detail="Finding not found")
        result = verify_patch_in_sandbox(run.repo_path, finding)
        finding.sandbox_verification = result
        memory.save_run(run)
        return {"ok": result.ok, "result": result.model_dump(), "run": run.model_dump()}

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
