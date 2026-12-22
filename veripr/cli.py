from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from .agent import VeriPRAgent
from .github_bridge import apply_approved_patch, fetch_github_pr_diff
from .memory import VeriPRMemoryStore
from .telemetry import flush_telemetry, init_telemetry


def _cmd_doctor(_args: argparse.Namespace) -> int:
    tel = init_telemetry()
    info = {
        "python": sys.version.split()[0],
        "llm_api_key_set": bool(os.getenv("VERIPR_API_KEY") or os.getenv("OPENAI_API_KEY")),
        "llm_base_url": os.getenv("VERIPR_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1",
        "llm_model": os.getenv("VERIPR_MODEL") or "gpt-4o-mini",
        "future_agi_keys_set": bool(os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY")),
        "telemetry": tel,
    }
    print(json.dumps(info, indent=2))
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    memory = VeriPRMemoryStore(args.db)
    agent = VeriPRAgent(model=args.model, memory=memory, min_faithfulness=args.min_faithfulness)
    if args.pr:
        files, label = fetch_github_pr_diff(args.pr)
        run = agent.review_diff_files(args.repo, files, target_label=label)
    else:
        run = agent.review_repository(
            args.repo,
            mode=args.mode,
            base_ref=args.base,
            head_ref=args.head,
            commit=args.commit,
        )

    if args.json:
        print(run.model_dump_json(indent=2))
        return 0

    m = run.metrics
    print(f"Run ID: {run.run_id} | Target: {run.target_label} | Trace ID: {run.trace_id}")
    print(
        f"Files: {m.files_changed} | Verified: {m.verified_count} | "
        f"Quarantined (ungrounded={m.quarantined_ungrounded}, citation={m.quarantined_citation}, "
        f"eval={m.quarantined_eval}, fact_check={m.quarantined_fact_check}, memory={m.suppressed_memory})"
    )
    print(f"Avg Faithfulness: {m.avg_faithfulness:.2f} | LLM Calls: {m.llm_calls} | Tokens: {m.total_tokens}\n")
    for f in run.findings:
        loc = f"{f.anchor.resolved_path}:{f.anchor.start_line}-{f.anchor.end_line}" if f.anchor.anchored else f.path
        cites = ", ".join(f"[[{c}]]" for c in f.citations)
        print(f"[{f.status.upper()}] {f.id} ({f.severity}/{f.category}) {f.title} @ {loc}")
        print(f"  Rule: {f.rule_matched} | Faithfulness: {f.eval_verdict.faithfulness_score:.2f} | Citations: {cites}")
        if f.filter_reason:
            print(f"  Filter reason: {f.filter_reason}")
        print(f"  {f.content}\n")
    return 0


def _cmd_apply(args: argparse.Namespace) -> int:
    memory = VeriPRMemoryStore(args.db)
    run = memory.get_run(args.run_id)
    if run is None:
        print(f"Run not found: {args.run_id}", file=sys.stderr)
        return 1
    finding = next((f for f in run.findings if f.id == args.finding_id), None)
    if finding is None:
        print(f"Finding not found: {args.finding_id}", file=sys.stderr)
        return 1
    if args.approve:
        finding.human_decision = "approved"
    ok, msg = apply_approved_patch(run.repo_path, finding)
    if ok:
        finding.human_decision = "applied"
        memory.save_run(run)
        print(msg)
        return 0
    print(msg, file=sys.stderr)
    return 1


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .server import create_app

    app = create_app(db_path=args.db)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _cmd_eval(_args: argparse.Namespace) -> int:
    from .benchmark import run_benchmark

    print(json.dumps(run_benchmark(), indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="veripr", description="VeriPR: Grounded PR Reviewer & Safe-Patch Agent")
    parser.add_argument("--db", default=None, help="Optional SQLite DB path for runs and memory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor", help="Check LLM, Future AGI tracing/evals, and environment status")
    p_doc.set_defaults(func=_cmd_doctor)

    p_rev = sub.add_parser("review", help="Run grounded PR/diff review on a git repository")
    p_rev.add_argument("--repo", default=".", help="Path to local git repository")
    p_rev.add_argument("--mode", choices=["workspace", "staged", "range", "commit"], default="workspace")
    p_rev.add_argument("--base", default=None, help="Base ref for --mode range")
    p_rev.add_argument("--head", default=None, help="Head ref for --mode range")
    p_rev.add_argument("--commit", default=None, help="Commit SHA for --mode commit")
    p_rev.add_argument("--pr", default=None, help="Optional GitHub PR ref (owner/repo#123 or URL)")
    p_rev.add_argument("--model", default=None, help="Override LLM model")
    p_rev.add_argument("--min-faithfulness", type=float, default=0.45)
    p_rev.add_argument("--json", action="store_true", help="Output complete ReviewRun JSON")
    p_rev.set_defaults(func=_cmd_review)

    p_app = sub.add_parser("apply-patch", help="Apply an approved finding patch via git apply")
    p_app.add_argument("run_id")
    p_app.add_argument("finding_id")
    p_app.add_argument("--approve", action="store_true", help="Explicitly mark human approval before applying")
    p_app.set_defaults(func=_cmd_apply)

    p_srv = sub.add_parser("serve", help="Start VeriPR Web Studio")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8787)
    p_srv.set_defaults(func=_cmd_serve)

    p_ev = sub.add_parser("eval", help="Run the built-in hallucination & faithfulness eval benchmark")
    p_ev.set_defaults(func=_cmd_eval)

    parsed = parser.parse_args(argv)
    return int(parsed.func(parsed))


if __name__ == "__main__":
    raise SystemExit(main())
