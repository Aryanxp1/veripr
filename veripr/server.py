from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from .agent import VeriPRAgent
from .anchor import compute_line_diff
from .evaluation import evaluate_finding
from .github_bridge import apply_approved_patch, fetch_github_pr_diff, post_github_pr_comment
from .memory import VeriPRMemoryStore
from .models import ReviewRun

_WEB_DIR = Path(__file__).resolve().parent / "web"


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
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
        )
        return response

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (_WEB_DIR / "index.html").read_text(encoding="utf-8")

    @app.get("/api/health")
    def health() -> dict[str, object]:
        return {
            "ok": True,
            "has_llm_key": bool(os.getenv("VERIPR_API_KEY") or os.getenv("OPENAI_API_KEY")),
            "has_future_agi_keys": bool(os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY")),
            "model": os.getenv("VERIPR_MODEL") or "gpt-4o-mini",
        }

    @app.get("/api/runs")
    def list_runs() -> list[dict[str, object]]:
        return memory.list_runs(limit=30)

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

    return app
