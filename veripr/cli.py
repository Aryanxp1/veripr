from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from dotenv import load_dotenv

from . import __version__
from .agent import OpenAIChatBackend, VeriPRAgent
from .approval_auth import load_attestation_crls, load_trusted_attestation_roots
from .diff_parser import load_git_diff
from .evaluation import _run_fi_metric
from .github_bridge import (
    apply_approved_patch,
    fetch_github_pr_diff,
    post_github_pr_comment,
    resolve_target_input,
)
from .memory import VeriPRMemoryStore
from .models import ReviewRun
from .reporting import (
    build_compare_payload,
    render_export_html,
    render_export_sarif,
    render_github_step_summary,
    should_fail_ci,
)
from .paths import candidate_db_paths
from .rules import scaffold_repo_rules
from .sandbox import docker_daemon_available, verify_patch_in_sandbox
from .security import is_public_deployment
from .telemetry import flush_telemetry, init_telemetry
from .trajectory import VeriPRTrajectLayer, run_counterfactual_demo, trajectdb_binary_path

_PROVIDER_PRESETS = {
    "openrouter": {
        "VERIPR_BASE_URL": "https://openrouter.ai/api/v1",
        "VERIPR_MODEL": "nvidia/nemotron-3.5-lightning:free",
        "note": "OpenRouter OpenAI-compatible API (also supports openrouter/free)",
    },
    "gemini": {
        "VERIPR_BASE_URL": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "VERIPR_MODEL": "gemini-3.5-flash-lite",
        "note": "Google Gemini OpenAI-compatible endpoint (fast tool-calling default)",
    },
    "groq": {
        "VERIPR_BASE_URL": "https://api.groq.com/openai/v1",
        "VERIPR_MODEL": "llama-3.3-70b-versatile",
        "note": "Groq Cloud free-tier fast inference",
    },
    "openai": {
        "VERIPR_BASE_URL": "https://api.openai.com/v1",
        "VERIPR_MODEL": "gpt-4o-mini",
        "note": "Official OpenAI endpoint",
    },
    "ollama": {
        "VERIPR_BASE_URL": "http://127.0.0.1:11434/v1",
        "VERIPR_MODEL": "qwen2.5-coder:7b",
        "note": "Local Ollama (set VERIPR_API_KEY=ollama)",
    },
}


def _mask_secret(val: str | None) -> str:
    if not val:
        return "(unset)"
    if len(val) <= 10:
        return "*" * len(val)
    return f"{val[:6]}...{val[-4:]}"


def _print_run_report(run: ReviewRun) -> None:
    m = run.metrics
    caught = max(0, m.total_candidates - m.verified_count)
    print(f"Run ID: {run.run_id} | Repo: {run.repo_path} | Target: {run.target_label} | Trace ID: {run.trace_id}")
    print(
        f"Files: {m.files_changed} | Verified: {m.verified_count} | "
        f"Quarantined={caught} (ungrounded={m.quarantined_ungrounded}, citation={m.quarantined_citation}, "
        f"eval={m.quarantined_eval}, fact_check={m.quarantined_fact_check}, memory={m.suppressed_memory})"
    )
    print(
        f"Avg Faithfulness: {m.avg_faithfulness:.2f} | Avg Groundedness: {m.avg_groundedness:.2f} | "
        f"LLM Calls: {m.llm_calls} | Tokens: {m.total_tokens} | Duration: {m.duration_ms:.0f}ms\n"
    )
    if not run.findings:
        print("No findings emitted.")
    for f in run.findings:
        loc = f"{f.anchor.resolved_path}:{f.anchor.start_line}-{f.anchor.end_line}" if f.anchor.anchored else f.path
        cites = ", ".join(f"[[{c}]]" for c in f.citations)
        print(f"[{f.status.upper()}] {f.id} ({f.severity}/{f.category}) {f.title} @ {loc}")
        print(
            f"  Rule: {f.rule_matched} | Check: {f.eval_verdict.check_label} | "
            f"Faithfulness: {f.eval_verdict.faithfulness_score:.2f} | "
            f"HITL: {f.human_decision} | Citations: {cites or 'none'}"
        )
        if f.filter_reason:
            print(f"  Filter reason: {f.filter_reason}")
        print(f"  {f.content}\n")
    if run.warnings:
        print("Warnings:")
        for w in run.warnings:
            print(f"  - {w}")


def _cmd_doctor(args: argparse.Namespace) -> int:
    tel = init_telemetry()
    docker_ok, docker_detail = docker_daemon_available(timeout=2.0)
    wa_roots_count = 0
    wa_crls_count = 0
    wa_error = ""
    try:
        wa_roots_count = len(load_trusted_attestation_roots())
    except Exception as exc:
        wa_error = str(exc)
    try:
        wa_crls_count = len(load_attestation_crls())
    except Exception as exc:
        wa_error = (wa_error + "; " if wa_error else "") + str(exc)

    info: dict[str, object] = {
        "version": __version__,
        "python": sys.version.split()[0],
        "llm_api_key_set": bool(os.getenv("VERIPR_API_KEY") or os.getenv("OPENAI_API_KEY")),
        "llm_base_url": os.getenv("VERIPR_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1",
        "llm_model": os.getenv("VERIPR_MODEL") or "gpt-4o-mini",
        "future_agi_keys_set": bool(os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY")),
        "docker": {
            "available": docker_ok,
            "detail": docker_detail,
        },
        "webauthn_attestation": {
            "require_hardware": os.getenv("VERIPR_WEBAUTHN_REQUIRE_HARDWARE_ATTESTATION") == "1",
            "trusted_roots_loaded": wa_roots_count,
            "crls_loaded": wa_crls_count,
            "supported_formats": ["none", "packed", "fido-u2f", "apple", "android-key"],
            "error": wa_error,
        },
        "storage": {
            "db_path": str(candidate_db_paths()[0]),
            "storage_mode": os.getenv("VERIPR_STORAGE_MODE") or "local",
            "auto_backup_interval_secs": os.getenv("VERIPR_AUTO_BACKUP_INTERVAL_SECS") or "0",
            "backup_keep": os.getenv("VERIPR_BACKUP_KEEP") or "7",
        },
        "telemetry": tel,
        "trajectdb": VeriPRTrajectLayer(timeout=1.0).status(),
    }
    if getattr(args, "probe", False):
        probe: dict[str, object] = {}
        try:
            backend = OpenAIChatBackend()
            resp = backend.create_completion(
                model=str(info["llm_model"]),
                messages=[{"role": "user", "content": "Reply with OK"}],
                tools=None,
            )
            probe["llm"] = {"ok": True, "reply": (resp.choices[0].message.content or "").strip()[:60]}
        except Exception as exc:
            probe["llm"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if info["future_agi_keys_set"]:
            try:
                s, passed, fb_reason, eng = _run_fi_metric(
                    "groundedness",
                    engine="turing",
                    model="turing_flash",
                    augment=False,
                    input="Probe",
                    output="SQL injection in f-string",
                    context="cur.execute(f'SELECT * FROM u WHERE id={uid}')",
                )
                is_rl = eng != "turing" and ("rate limit" in fb_reason.lower() or "429" in fb_reason)
                probe["future_agi_eval"] = {
                    "ok": eng == "turing",
                    "engine": eng,
                    "check_label": "turing" if eng == "turing" else "local fallback",
                    "rate_limited": is_rl,
                    "fallback_reason": fb_reason if eng != "turing" else "",
                    "score": s,
                    "passed": passed,
                }
            except Exception as exc:
                probe["future_agi_eval"] = {"ok": False, "error": str(exc)}
        layer = VeriPRTrajectLayer(timeout=1.5)
        tdb_st = layer.status()
        if tdb_st.get("reachable"):
            try:
                q_res = layer.query_sql("SELECT COUNT(*) AS spans FROM spans")
                probe["trajectdb"] = {"ok": True, "spans": (q_res.get("rows") or [{}])[0].get("spans", 0)}
            except Exception as exc:
                probe["trajectdb"] = {"ok": False, "error": str(exc)}
        else:
            probe["trajectdb"] = {"ok": False, "error": tdb_st.get("error") or "unreachable"}
        flush_telemetry()
        info["probe"] = probe

    print(json.dumps(info, indent=2))
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    action = getattr(args, "config_cmd", None) or "show"
    env_path = Path(args.env_file).resolve()

    if action == "providers":
        print(json.dumps(_PROVIDER_PRESETS, indent=2))
        return 0

    if action == "set":
        updates: dict[str, str] = {}
        if args.preset:
            if args.preset not in _PROVIDER_PRESETS:
                print(f"Unknown preset {args.preset!r}. Choices: {', '.join(_PROVIDER_PRESETS)}", file=sys.stderr)
                return 1
            for k, v in _PROVIDER_PRESETS[args.preset].items():
                if k != "note":
                    updates[k] = v
        for kv in args.pairs or []:
            if "=" not in kv:
                print(f"Expected KEY=VALUE, got {kv!r}", file=sys.stderr)
                return 1
            k, v = kv.split("=", 1)
            updates[k.strip()] = v.strip()
        if not updates:
            print("Provide --preset <name> and/or KEY=VALUE arguments.", file=sys.stderr)
            return 1

        existing = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
        remaining = dict(updates)
        new_lines: list[str] = []
        for line in existing:
            matched = False
            for k in list(remaining):
                if line.startswith(f"{k}="):
                    new_lines.append(f"{k}={remaining.pop(k)}")
                    matched = True
                    break
            if not matched:
                new_lines.append(line)
        for k, v in remaining.items():
            new_lines.append(f"{k}={v}")
        env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        print(f"Updated {env_path} ({', '.join(updates.keys())}).")
        return 0

    payload = {
        "env_file": str(env_path),
        "VERIPR_BASE_URL": os.getenv("VERIPR_BASE_URL") or "https://api.openai.com/v1",
        "VERIPR_MODEL": os.getenv("VERIPR_MODEL") or "gpt-4o-mini",
        "VERIPR_API_KEY": _mask_secret(os.getenv("VERIPR_API_KEY") or os.getenv("OPENAI_API_KEY")),
        "VERIPR_FALLBACK_BASE_URL": os.getenv("VERIPR_FALLBACK_BASE_URL") or "(unset)",
        "VERIPR_FALLBACK_MODEL": os.getenv("VERIPR_FALLBACK_MODEL") or "(unset)",
        "VERIPR_FALLBACK_API_KEY": _mask_secret(os.getenv("VERIPR_FALLBACK_API_KEY")),
        "FI_API_KEY": _mask_secret(os.getenv("FI_API_KEY")),
        "FI_SECRET_KEY": _mask_secret(os.getenv("FI_SECRET_KEY")),
        "FI_PROJECT_NAME": os.getenv("FI_PROJECT_NAME") or "veripr-hackathon",
        "VERIPR_ALLOWED_HOSTS": os.getenv("VERIPR_ALLOWED_HOSTS") or "127.0.0.1,localhost,testserver",
    }
    print(json.dumps(payload, indent=2))
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    include_paths = [p.strip() for p in args.path.split(",") if p.strip()] if getattr(args, "path", None) else None
    exclude_globs = [g.strip() for g in args.exclude.split(",") if g.strip()] if getattr(args, "exclude", None) else None

    if args.dry_run:
        resolved_dir, resolved_pr, is_remote = resolve_target_input(args.repo, pr_ref=args.pr)
        if resolved_pr:
            files, label = fetch_github_pr_diff(resolved_pr)
        else:
            eff_mode = "auto" if (is_remote and args.mode in ("workspace", "staged")) else args.mode
            files, label = load_git_diff(
                resolved_dir,
                mode=eff_mode,  # type: ignore[arg-type]
                base_ref=args.base,
                head_ref=args.head,
                commit=args.commit,
                include_paths=include_paths,
                exclude_globs=exclude_globs,
                max_files=args.max_files,
            )
        preview = {
            "repo_path": str(resolved_dir),
            "target_label": label,
            "files_count": len(files),
            "files": [{"path": df.display_path, "status": df.status, "hunks": len(df.hunks)} for df in files],
        }
        print(json.dumps(preview, indent=2))
        return 0

    memory = VeriPRMemoryStore(args.db)
    agent = VeriPRAgent(model=args.model, memory=memory, min_faithfulness=args.min_faithfulness)

    def _cli_progress(ev: dict[str, object]) -> None:
        if args.json:
            return
        st = ev.get("stage")
        if st == "round":
            print(f"  [agent round {ev.get('round')}]", file=sys.stderr, flush=True)
        elif st == "tool":
            print(f"    -> {ev.get('name')}({ev.get('target')})", file=sys.stderr, flush=True)
        elif st == "eval":
            print(
                f"  [eval {ev.get('finding_id')}] {ev.get('status')} (faith={ev.get('faithfulness')}, engine={ev.get('engine')})",
                file=sys.stderr,
                flush=True,
            )

    run = agent.review_repository(
        args.repo,
        mode=args.mode,
        base_ref=args.base,
        head_ref=args.head,
        commit=args.commit,
        pr_ref=args.pr,
        include_paths=include_paths,
        exclude_globs=exclude_globs,
        max_files=args.max_files,
        on_event=_cli_progress,
    )

    if getattr(args, "sarif", None):
        sarif_path = Path(args.sarif)
        sarif_path.parent.mkdir(parents=True, exist_ok=True)
        sarif_path.write_text(json.dumps(render_export_sarif(run), indent=2), encoding="utf-8")
        if not args.json:
            print(f"Wrote SARIF 2.1.0 report to {sarif_path.resolve()}", file=sys.stderr)

    step_summary_arg = getattr(args, "step_summary", None)
    if step_summary_arg is not None:
        target_str = os.getenv("GITHUB_STEP_SUMMARY", "") if step_summary_arg == "__env__" else str(step_summary_arg)
        if target_str.strip():
            summary_path = Path(target_str)
            summary_path.parent.mkdir(parents=True, exist_ok=True)
            with summary_path.open("a", encoding="utf-8") as sf:
                sf.write(render_github_step_summary(run) + "\n")
            if not args.json:
                print(f"Appended GitHub step summary to {summary_path}", file=sys.stderr)

    if args.json:
        print(run.model_dump_json(indent=2))
    else:
        _print_run_report(run)

    failed, triggered = should_fail_ci(run, getattr(args, "fail_on", None))
    if failed:
        if not args.json:
            print(
                f"CI gate failed (--fail-on {args.fail_on}): {len(triggered)} verified finding(s) exceeded threshold.",
                file=sys.stderr,
            )
        return 2
    return 0


_HOOK_START = "# VERIPR_PRE_COMMIT_HOOK_START"
_HOOK_END = "# VERIPR_PRE_COMMIT_HOOK_END"


def _resolve_hooks_dir(repo_dir: Path) -> Path | None:
    import subprocess

    proc = subprocess.run(
        ["git", "rev-parse", "--git-path", "hooks"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        raw = Path(proc.stdout.strip())
        return raw if raw.is_absolute() else (repo_dir / raw).resolve()
    git_dir = repo_dir / ".git"
    if git_dir.is_dir():
        return git_dir / "hooks"
    return None


def _cmd_install_hook(args: argparse.Namespace) -> int:
    repo_dir = Path(args.repo).resolve()
    hooks_dir = _resolve_hooks_dir(repo_dir)
    if hooks_dir is None:
        msg = f"Not a git repository (missing .git directory or worktree): {repo_dir}"
        if args.json:
            print(json.dumps({"ok": False, "error": msg}))
        else:
            print(msg, file=sys.stderr)
        return 1

    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "pre-commit"
    backup_path = hooks_dir / "pre-commit.veripr.bak"

    if args.uninstall:
        if backup_path.is_file():
            hook_path.write_bytes(backup_path.read_bytes())
            backup_path.unlink(missing_ok=True)
            try:
                hook_path.chmod(0o755)
            except OSError:
                pass
            result = {"ok": True, "action": "restored_backup", "hook_path": str(hook_path)}
        elif hook_path.is_file() and _HOOK_START.encode("utf-8") in hook_path.read_bytes():
            hook_path.unlink(missing_ok=True)
            result = {"ok": True, "action": "removed", "hook_path": str(hook_path)}
        else:
            result = {"ok": True, "action": "noop", "hook_path": str(hook_path)}
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(f"VeriPR pre-commit hook {result['action']}: {hook_path}")
        return 0

    existing_bytes = hook_path.read_bytes() if hook_path.is_file() else b""
    already_managed = _HOOK_START.encode("utf-8") in existing_bytes and _HOOK_END.encode("utf-8") in existing_bytes
    if existing_bytes and not already_managed and not backup_path.is_file():
        backup_path.write_bytes(existing_bytes)
        try:
            backup_path.chmod(0o755)
        except OSError:
            pass

    fail_on = str(args.fail_on or "high").strip().lower()
    chain_line = (
        f'HOOK_DIR="$(dirname "$0")"\n'
        f'if [ -f "$HOOK_DIR/{backup_path.name}" ]; then\n'
        f'  "$HOOK_DIR/{backup_path.name}" "$@" || exit $?\n'
        f"fi\n"
        if backup_path.is_file()
        else ""
    )
    hook_script = (
        "#!/bin/sh\n"
        f"{_HOOK_START}\n"
        f"{chain_line}"
        'if command -v veripr >/dev/null 2>&1; then\n'
        f'  veripr review --repo . --mode staged --fail-on "{fail_on}"\n'
        'elif [ -x ".venv/Scripts/python.exe" ]; then\n'
        f'  .venv/Scripts/python.exe -m veripr.cli review --repo . --mode staged --fail-on "{fail_on}"\n'
        'elif [ -x ".venv/bin/python" ]; then\n'
        f'  .venv/bin/python -m veripr.cli review --repo . --mode staged --fail-on "{fail_on}"\n'
        'elif command -v python3 >/dev/null 2>&1; then\n'
        f'  python3 -m veripr.cli review --repo . --mode staged --fail-on "{fail_on}"\n'
        'else\n'
        f'  python -m veripr.cli review --repo . --mode staged --fail-on "{fail_on}"\n'
        "fi\n"
        f"{_HOOK_END}\n"
    )
    hook_path.write_text(hook_script, encoding="utf-8", newline="\n")
    try:
        hook_path.chmod(0o755)
    except OSError:
        pass
    result = {
        "ok": True,
        "action": "updated" if already_managed else "installed",
        "hook_path": str(hook_path),
        "backup_path": str(backup_path) if backup_path.is_file() else "",
        "fail_on": fail_on,
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"VeriPR pre-commit hook {result['action']} at {hook_path} (fail-on={fail_on})")
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import generate_mcp_client_configs, run_stdio_server

    sub = getattr(args, "mcp_cmd", None)
    if sub == "config":
        configs = generate_mcp_client_configs(db_path=args.db)
        client = getattr(args, "client", "all") or "all"
        if client != "all":
            payload = {client: configs[client]}
        else:
            payload = configs
        print(json.dumps(payload, indent=2))
        return 0
    return run_stdio_server(db_path=args.db)


def _cmd_init(args: argparse.Namespace) -> int:
    try:
        res = scaffold_repo_rules(args.repo, force=bool(args.force))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"Initialized VeriPR team rules in {res['rules_dir']}")
        if res["created"]:
            print(f"  Created: {', '.join(res['created'])}")
        if res["skipped"]:
            print(f"  Preserved existing: {', '.join(res['skipped'])}")
    return 0


def _cmd_repos(args: argparse.Namespace) -> int:
    memory = VeriPRMemoryStore(args.db)
    repos = memory.list_repos()
    if args.json:
        print(json.dumps(repos, indent=2))
        return 0
    if not repos:
        print("No repositories reviewed yet.")
        return 0
    for r in repos:
        print(
            f"{r['repo_name']} ({r['repo_id']}) | sessions={r['session_count']} | "
            f"verified={r['verified_total']} | caught={r['quarantined_total']} | {r['repo_path']}"
        )
    return 0


def _cmd_sessions(args: argparse.Namespace) -> int:
    memory = VeriPRMemoryStore(args.db)
    sub = getattr(args, "sessions_cmd", None) or "list"

    if sub == "list":
        runs = memory.list_runs(limit=args.limit)
        if args.repo:
            rid = memory.repo_id_for_path(args.repo)
            runs = [r for r in runs if r["repo_id"] == rid or args.repo.lower() in str(r["repo_path"]).lower()]
        if args.json:
            print(json.dumps(runs, indent=2))
            return 0
        if not runs:
            print("No sessions recorded.")
            return 0
        for r in runs:
            m = r.get("metrics") or {}
            ver = int(m.get("verified_count", 0) or 0)
            tot = int(m.get("total_candidates", 0) or 0)
            print(
                f"{r['run_id']} | {r['repo_name']} | {r['mode']} | {r['model']} | "
                f"verified={ver}/{tot} | {r['target_label']} | {r['created_at']}"
            )
        return 0

    if sub == "show":
        run = memory.get_run(args.run_id)
        if run is None:
            print(f"Run not found: {args.run_id}", file=sys.stderr)
            return 1
        if args.json:
            print(run.model_dump_json(indent=2))
            return 0
        _print_run_report(run)
        if args.evidence:
            print("Observations:")
            for o in run.observations:
                print(f"  [[{o.obs_id}]] {o.tool_name}({o.target}) ok={o.ok} — {o.summary}")
        if args.spans:
            print("OTel Spans:")
            for s in run.spans:
                print(f"  {s.name} ({s.duration_ms:.2f}ms) [{s.status}] {s.attributes}")
        return 0

    if sub == "compare":
        try:
            payload = build_compare_payload(memory, args.before, args.after, scope=args.scope)
        except (KeyError, ValueError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(payload, indent=2))
            return 0
        print(f"Compare {payload['before']['run_id']} -> {payload['after']['run_id']} ({payload['repo_name']})")
        if payload["warning"]:
            print(f"Warning: {payload['warning']}")
        for bucket in payload["buckets"]:
            items = bucket["findings"]
            print(f"\n== {bucket['title']} ({len(items)}) ==")
            for f in items:
                print(f"  [{f['severity'].upper()}] {f['path']}: {f['title']}")
        return 0

    if sub == "export":
        run = memory.get_run(args.run_id)
        if run is None:
            print(f"Run not found: {args.run_id}", file=sys.stderr)
            return 1
        fmt = getattr(args, "format", "html") or "html"
        if fmt == "sarif":
            out_path = Path(args.out or f"veripr-{run.run_id}.sarif")
            out_path.write_text(json.dumps(render_export_sarif(run), indent=2), encoding="utf-8")
            print(f"Exported SARIF 2.1.0 report to {out_path.resolve()}")
            return 0
        static_dir = Path(__file__).resolve().parent / "web" / "static"
        html_doc = render_export_html(run, static_dir)
        out_path = Path(args.out or f"veripr-{run.run_id}.html")
        out_path.write_text(html_doc, encoding="utf-8")
        print(f"Exported standalone session report to {out_path.resolve()}")
        return 0

    return 1


def _cmd_decide(args: argparse.Namespace) -> int:
    if args.decision == "approved":
        print(
            "Refusing scripted CLI approval: automated or CLI `--decision approved` cannot manufacture human authorization. "
            "Confirm approval interactively inside an authenticated VeriPR Studio (/studio), Desktop, or Mobile UI session "
            "to obtain a short-lived, single-use patch-hash approval token.",
            file=sys.stderr,
        )
        return 2
    memory = VeriPRMemoryStore(args.db)
    run = memory.get_run(args.run_id)
    if run is None:
        print(f"Run not found: {args.run_id}", file=sys.stderr)
        return 1
    finding = next((f for f in run.findings if f.id == args.finding_id), None)
    if finding is None:
        print(f"Finding not found: {args.finding_id}", file=sys.stderr)
        return 1
    finding.human_decision = "rejected"
    finding.human_decision_source = "none"
    finding.human_decision_actor = "cli"
    from datetime import datetime, timezone
    finding.human_decision_at = datetime.now(timezone.utc).isoformat()
    finding.human_decision_reason = args.reason or ""
    finding.approved_patch_hash = ""
    memory.record_feedback(
        repo_path=run.repo_path,
        path=finding.path,
        title=finding.title,
        existing_code=finding.existing_code,
        decision="rejected",
        rule_matched=finding.rule_matched,
        reason=args.reason or "",
    )
    memory.save_run(run)
    VeriPRTrajectLayer(timeout=1.5).record_feedback_event(run, finding, "rejected", args.reason or "")
    print(f"Recorded dismissal ('rejected') for {finding.id} ({finding.title}).")
    return 0


def _cmd_verify_patch(args: argparse.Namespace) -> int:
    memory = VeriPRMemoryStore(args.db)
    run = memory.get_run(args.run_id)
    if run is None:
        print(f"Run not found: {args.run_id}", file=sys.stderr)
        return 1
    finding = next((f for f in run.findings if f.id == args.finding_id), None)
    if finding is None:
        print(f"Finding not found: {args.finding_id}", file=sys.stderr)
        return 1
    result = verify_patch_in_sandbox(run.repo_path, finding)
    finding.sandbox_verification = result
    memory.save_run(run)
    VeriPRTrajectLayer(timeout=1.5).record_sandbox_event(run, finding)
    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        print(f"Sandbox verify [{result.verification_status.upper()}]: {result.summary}")
        if result.checks_run:
            print(f"  Checks run:     {', '.join(result.checks_run)}")
        if result.checks_skipped:
            print(f"  Checks skipped: {', '.join(result.checks_skipped)}")
        if result.output:
            print(result.output)
    return 0 if result.ok else 1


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
        print(
            "Refusing `apply-patch --approve`: automated CLI approval is disabled. "
            "Confirm approval in an authenticated VeriPR Studio (/studio), Desktop, or Mobile UI session "
            "and pass the returned single-use `--approval-token`.",
            file=sys.stderr,
        )
        return 2
    ok, msg = apply_approved_patch(
        run.repo_path,
        finding,
        allow_unverified_override=bool(getattr(args, "override_unverified", False)),
        override_reason=str(getattr(args, "override_reason", "") or ""),
        override_actor="cli",
        approval_token=str(getattr(args, "approval_token", "") or ""),
        memory=memory,
        owner_id=run.owner_id or "local",
        run_id=run.run_id,
        require_authorization=True,
    )
    if ok:
        finding.human_decision = "applied"
        memory.record_feedback(
            repo_path=run.repo_path,
            path=finding.path,
            title=finding.title,
            existing_code=finding.existing_code,
            decision="applied",
            rule_matched=finding.rule_matched,
            reason=msg,
            owner_id=run.owner_id or "local",
        )
        memory.save_run(run)
        VeriPRTrajectLayer(timeout=1.5).record_feedback_event(run, finding, "applied", msg)
        print(msg)
        return 0
    print(msg, file=sys.stderr)
    return 1


def _cmd_post_github(args: argparse.Namespace) -> int:
    memory = VeriPRMemoryStore(args.db)
    run = memory.get_run(args.run_id)
    if run is None:
        print(f"Run not found: {args.run_id}", file=sys.stderr)
        return 1
    ci_verified = bool(getattr(args, "ci_verified", False))
    if ci_verified and not any(f.status == "verified" for f in run.findings):
        print("No verified findings to post on GitHub PR.")
        return 0
    ok, msg = post_github_pr_comment(
        args.pr,
        run.findings,
        include_verified_pending=ci_verified,
    )
    if ok:
        print(msg)
        return 0
    print(msg, file=sys.stderr)
    return 1


def _probe_veripr_health(host: str, port: int, timeout: float = 0.6) -> bool:
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    url = f"http://{probe_host}:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return isinstance(data, dict)
    except Exception:
        return False


def _is_port_free(host: str, port: int) -> bool:
    bind_host = host or "127.0.0.1"
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((bind_host, port))
            return True
        except OSError:
            return False


def _open_browser_when_ready(url: str, health_url: str, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=0.5) as resp:
                if resp.status == 200:
                    webbrowser.open(url)
                    return
        except Exception:
            pass
        time.sleep(0.25)


def _maybe_autostart_trajectdb(args: argparse.Namespace) -> dict[str, object] | None:
    if getattr(args, "no_trajectdb", False):
        return None
    if is_public_deployment():
        return None
    env_flag = os.getenv("VERIPR_AUTO_START_TRAJECTDB", "1").strip().lower()
    if env_flag in ("0", "false", "no"):
        return None
    if "PYTEST_CURRENT_TEST" in os.environ and env_flag != "force":
        return None
    if trajectdb_binary_path() is None:
        return None
    try:
        layer = VeriPRTrajectLayer()
        return layer.start_server()
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .server import create_app

    host = str(args.host)
    port = int(args.port)
    should_open = bool(getattr(args, "open", False)) and not bool(getattr(args, "no_open", False))
    browser_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    studio_url = f"http://{browser_host}:{port}/studio"
    health_url = f"http://{browser_host}:{port}/api/health"

    if _probe_veripr_health(browser_host, port):
        print(f"VeriPR Studio is already running at {studio_url}")
        if should_open:
            webbrowser.open(studio_url)
        return 0

    if not _is_port_free(host, port):
        selected: int | None = None
        for candidate in range(port + 1, port + 21):
            if _is_port_free(host, candidate):
                selected = candidate
                break
        if selected is not None:
            print(f"Port {port} is busy; switching to port {selected}.")
            port = selected
            studio_url = f"http://{browser_host}:{port}/studio"
            health_url = f"http://{browser_host}:{port}/api/health"
        else:
            print(f"Port {port} (and {port + 1}-{port + 20}) are busy.", file=sys.stderr)
            return 1

    from .web_bundle import ensure_frontend_bundle

    try:
        ensure_frontend_bundle()
    except Exception as exc:
        print(f"Could not prepare the Studio web bundle: {exc}", file=sys.stderr)
        return 1

    app = create_app(db_path=args.db)
    tdb_res = _maybe_autostart_trajectdb(args)
    print(f"VeriPR Studio:       {studio_url}")
    print(f"TrajectDB Explorer:  http://{browser_host}:{port}/observatory")
    print(f"Health Check:        {health_url}")
    if tdb_res is not None:
        if tdb_res.get("ok"):
            state_note = "already running" if tdb_res.get("already_running") else "auto-started"
            print(f"TrajectDB Engine:    http://127.0.0.1:4318 ({state_note})")
        else:
            print(f"TrajectDB auto-start skipped: {tdb_res.get('error', 'unknown error')}", file=sys.stderr)
    unlock_code = getattr(app.state, "local_ui_unlock_code", "")
    open_url = studio_url
    if unlock_code:
        print(f"Local UI approval unlock code: {unlock_code}", file=sys.stderr, flush=True)
        mem = VeriPRMemoryStore(args.db)
        if not mem.list_approval_credentials("local", kind="webauthn"):
            print(
                "No WebAuthn passkey enrolled yet for 'local'. "
                "Run 'veripr auth issue-enrollment-token --owner local' in an interactive terminal "
                "to start an owner-controlled enrollment ceremony.",
                file=sys.stderr,
                flush=True,
            )
        open_url = f"{studio_url}#unlock={unlock_code}"
    print("Press Ctrl+C to stop.")

    if should_open:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(open_url, health_url),
            daemon=True,
        ).start()

    uvicorn.run(app, host=host, port=port)
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    from .benchmark import (
        _DEFAULT_E2E_REPORT,
        _DEFAULT_PUBLIC_PRS_REPORT,
        run_benchmark,
        run_e2e_benchmark,
        run_public_pr_benchmark,
    )

    if getattr(args, "public_prs", False):
        save_target = getattr(args, "save_report", None)
        if save_target == "__default__":
            save_target = str(_DEFAULT_PUBLIC_PRS_REPORT)
        case_ids = [c.strip() for c in args.cases.split(",") if c.strip()] if getattr(args, "cases", None) else None
        report = run_public_pr_benchmark(
            dataset_path=getattr(args, "dataset", None),
            adjudications_path=getattr(args, "adjudications", None),
            model=getattr(args, "model", None),
            save_path=save_target,
            limit=getattr(args, "limit", None),
            case_ids=case_ids,
            runs=max(1, int(getattr(args, "runs", 1) or 1)),
            checkout_repos=bool(getattr(args, "checkout_repos", False)),
            run_original_tests=bool(getattr(args, "run_original_tests", False)),
            workers=max(1, int(getattr(args, "workers", 1) or 1)),
            progress=not bool(getattr(args, "json", False)),
        )
        print(json.dumps(report, indent=2))
        if getattr(args, "require_turing", False) and int(report["veripr"].get("turing_eval_count", 0) or 0) == 0:
            print("ERROR: --require-turing set, but zero findings were scored by Future AGI Turing.", file=sys.stderr)
            return 2
        return 0

    if getattr(args, "e2e", False):
        save_target = getattr(args, "save_report", None)
        if save_target == "__default__":
            save_target = str(_DEFAULT_E2E_REPORT)
        case_ids = [c.strip() for c in args.cases.split(",") if c.strip()] if getattr(args, "cases", None) else None
        report = run_e2e_benchmark(
            model=getattr(args, "model", None),
            save_path=save_target,
            case_ids=case_ids,
        )
        print(json.dumps(report, indent=2))
        if getattr(args, "require_turing", False) and int(report.get("turing_eval_count", 0) or 0) == 0:
            print("ERROR: --require-turing set, but zero findings were scored by Future AGI Turing.", file=sys.stderr)
            return 2
        return 0

    report = run_benchmark()
    print(json.dumps(report, indent=2))
    if getattr(args, "require_turing", False) and int(report.get("turing_scored_count", 0) or 0) == 0:
        print("ERROR: --require-turing set, but zero candidates were scored by Future AGI Turing.", file=sys.stderr)
        return 2
    return 0


def _cmd_trajectdb(args: argparse.Namespace) -> int:
    sub = getattr(args, "tdb_cmd", None) or "status"
    layer = VeriPRTrajectLayer(timeout=3.0)
    memory = VeriPRMemoryStore(args.db)

    if sub == "status":
        st = layer.status()
        print(json.dumps(st, indent=2))
        return 0 if st.get("reachable") else 1

    if sub == "start":
        res = layer.start_server(bind=args.bind)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1

    if sub == "stop":
        res = layer.stop_server()
        print(json.dumps(res, indent=2))
        return 0

    if sub == "sync":
        res = layer.sync_all_runs(memory)
        print(json.dumps(res, indent=2))
        return 0 if res.get("failed", 0) == 0 else 1

    if sub == "query":
        try:
            res = layer.query_sql(args.sql)
            print(json.dumps(res, indent=2))
            return 0
        except Exception as exc:
            print(f"Query failed: {exc}", file=sys.stderr)
            return 1

    if sub == "timeline":
        run = memory.get_run(args.run_id)
        if run is None:
            print(f"Run not found: {args.run_id}", file=sys.stderr)
            return 1
        tl = layer.get_timeline(run, memory)
        print(json.dumps(tl, indent=2))
        return 0

    if sub == "branch":
        parent = memory.get_run(args.run_id)
        if parent is None:
            print(f"Run not found: {args.run_id}", file=sys.stderr)
            return 1
        agent = VeriPRAgent(model=args.model or parent.model, memory=memory, traject_layer=layer)
        branched = agent.branch_review(
            parent,
            from_step=args.from_step,
            branch_name=args.name,
            model=args.model,
            rule_preset=args.rule,
            prompt_override=args.prompt,
        )
        diff = layer.diff_trajectories(parent, branched)
        if args.json:
            print(json.dumps({"run": json.loads(branched.model_dump_json()), "diff": diff}, indent=2))
        else:
            _print_run_report(branched)
            print(f"\nCounterfactual Diff vs {parent.run_id}: verified_delta={diff['deltas']['verified_delta']:+d}, faithfulness_delta={diff['deltas']['faithfulness_delta']:+.4f}")
        return 0

    if sub == "diff":
        base_run = memory.get_run(args.base_run_id)
        br_run = memory.get_run(args.branch_run_id)
        if base_run is None or br_run is None:
            print("One or both run IDs not found.", file=sys.stderr)
            return 1
        print(json.dumps(layer.diff_trajectories(base_run, br_run), indent=2))
        return 0

    if sub == "demo":
        res = run_counterfactual_demo(
            memory,
            run_id=args.run_id,
            alt_model=args.model,
            rule_preset=args.rule,
            traject_layer=layer,
        )
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            d = res["diff"]
            print(f"Question: {res['question']}")
            print(f"Baseline:       {d['base']['run_id']} ({d['base']['model']}, verified={d['base']['verified_count']}/{d['base']['findings_count']}, faith={d['base']['avg_faithfulness']:.2f})")
            print(f"Counterfactual: {d['branch']['run_id']} ({d['branch']['model']}, verified={d['branch']['verified_count']}/{d['branch']['findings_count']}, faith={d['branch']['avg_faithfulness']:.2f})")
            print(f"New findings discovered on counterfactual branch: {len(d['only_branch'])}")
            for f in d["only_branch"]:
                print(f"  + [{f['severity']}/{f['status']}] {f['title']} @ {f['path']}:{f['anchor'].get('start_line', 0)}")
        return 0

    return 1


def _cmd_auth(args: argparse.Namespace) -> int:
    from .control_plane import ControlPlaneStore

    action = getattr(args, "auth_cmd", None)
    if action == "issue-enrollment-token":
        owner = str(args.owner).strip()
        ttl = max(30, min(300, int(args.ttl)))
        target = str(getattr(args, "scope", "local"))
        non_interactive_ack = bool(getattr(args, "non_interactive_ack_owner", False))
        if not non_interactive_ack:
            if not (sys.stdin.isatty() and sys.stderr.isatty()):
                print(
                    "Refused: issuing a WebAuthn enrollment token requires an interactive owner terminal "
                    "(or explicit --non-interactive-ack-owner for automated admin provisioning).",
                    file=sys.stderr,
                )
                return 2
            expected_phrase = f"ENROLL {owner}"
            print(
                f"=== VeriPR Owner-Controlled WebAuthn Enrollment Ceremony ===\n"
                f"Owner: {owner} | Scope: {target} | TTL: {ttl}s (single-use; supersedes prior unused tokens)\n"
                f"Note: fmt='none' and self-attested packed passkeys prove UV=1 key possession, not hardware attestation.\n"
                f"Type exactly '{expected_phrase}' to authorize token issuance:",
                file=sys.stderr,
                flush=True,
            )
            try:
                answer = input().strip()
            except EOFError:
                answer = ""
            if answer != expected_phrase:
                print("Enrollment cancelled: confirmation phrase did not match.", file=sys.stderr)
                return 2
        mem = VeriPRMemoryStore(args.db)
        if target == "cloud":
            cp = ControlPlaneStore(mem.db_path)
            issued = cp.issue_enrollment_token(owner, label=args.label, ttl_seconds=ttl)
        else:
            issued = mem.issue_enrollment_token(owner, label=args.label, ttl_seconds=ttl)
        if args.json:
            print(json.dumps(issued, indent=2))
        else:
            print(
                f"One-time WebAuthn enrollment token ({target}, owner={owner}, expires {issued['expires_at']}):\n"
                f"{issued['enrollment_token']}",
                file=sys.stderr,
                flush=True,
            )
        return 0
    return 1


def _cmd_db(args: argparse.Namespace) -> int:
    from .paths import candidate_db_paths

    action = getattr(args, "db_cmd", None)
    if action == "backup":
        mem = VeriPRMemoryStore(args.db)
        dest = mem.backup_to(
            args.dest,
            write_sha256=True,
            keep_last=args.keep,
        )
        sha_path = dest.with_name(dest.name + ".sha256")
        sha_val = sha_path.read_text(encoding="utf-8").split()[0] if sha_path.is_file() else ""
        payload = {
            "ok": True,
            "db_path": str(mem.db_path),
            "backup_path": str(dest),
            "sha256_file": str(sha_path),
            "sha256": sha_val,
            "keep_last": args.keep,
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"Backup verified and written to {dest} (sha256={sha_val})")
        return 0
    if action == "restore":
        target_db = Path(args.db) if args.db else candidate_db_paths()[0]
        try:
            res = VeriPRMemoryStore.restore_db_file(
                target_db,
                args.source,
                verify_only=bool(args.verify_only),
                expected_sha256=str(args.sha256 or ""),
            )
        except Exception as exc:
            print(f"Restore failed: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            mode = "verified" if res.get("verify_only") else "restored"
            print(f"Database backup {mode}: {res.get('backup_path')} (integrity={res.get('integrity')})")
        return 0
    return 1


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="veripr", description="VeriPR: Grounded PR Reviewer & Safe-Patch Agent")
    parser.add_argument("--db", default=None, help="Optional SQLite DB path for runs and memory")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_auth = sub.add_parser("auth", help="Manage out-of-band one-time WebAuthn enrollment tokens")
    auth_sub = p_auth.add_subparsers(dest="auth_cmd", required=True)
    p_enr = auth_sub.add_parser("issue-enrollment-token", help="Mint a one-time expiring WebAuthn enrollment token")
    p_enr.add_argument("--owner", default="local", help="Owner user_id the token is bound to")
    p_enr.add_argument("--scope", choices=["local", "cloud"], default="local")
    p_enr.add_argument("--label", default="CLI enrollment token")
    p_enr.add_argument("--ttl", type=int, default=180, help="Lifetime in seconds (30-300)")
    p_enr.add_argument(
        "--non-interactive-ack-owner",
        action="store_true",
        help="Explicitly bypass interactive TTY owner confirmation for automated admin provisioning",
    )
    p_enr.add_argument("--json", action="store_true")
    p_auth.set_defaults(func=_cmd_auth)

    p_db = sub.add_parser("db", help="Online SQLite WAL backup, verification, and restore operations")
    db_sub = p_db.add_subparsers(dest="db_cmd", required=True)
    p_db_bak = db_sub.add_parser("backup", help="Create a verified WAL-safe online backup with SHA-256 sidecar")
    p_db_bak.add_argument("--dest", required=True, help="Destination backup .db file path")
    p_db_bak.add_argument("--keep", type=int, default=None, help="Retain only the newest N .db backups in destination directory")
    p_db_bak.add_argument("--json", action="store_true")
    p_db_res = db_sub.add_parser("restore", help="Verify or restore a SQLite backup over the active DB")
    p_db_res.add_argument("--from", dest="source", required=True, help="Source backup .db file path")
    p_db_res.add_argument("--verify-only", action="store_true", help="Only verify checksum and PRAGMA integrity_check")
    p_db_res.add_argument("--sha256", default="", help="Optional expected SHA-256 digest (defaults to .sha256 sidecar)")
    p_db_res.add_argument("--json", action="store_true")
    p_db.set_defaults(func=_cmd_db)

    p_doc = sub.add_parser("doctor", help="Check LLM, Future AGI tracing/evals, and environment status")
    p_doc.add_argument("--probe", action="store_true", help="Run live LLM completion + Future AGI Turing connectivity probe")
    p_doc.set_defaults(func=_cmd_doctor)

    p_cfg = sub.add_parser("config", help="Inspect or update .env provider configuration")
    p_cfg.add_argument("--env-file", default=".env", help="Path to .env file")
    cfg_sub = p_cfg.add_subparsers(dest="config_cmd")
    cfg_sub.add_parser("show", help="Show masked current configuration")
    cfg_sub.add_parser("providers", help="Show built-in provider presets (openrouter, gemini, groq, openai, ollama)")
    p_cfg_set = cfg_sub.add_parser("set", help="Write provider preset or KEY=VALUE entries to .env")
    p_cfg_set.add_argument("--preset", choices=list(_PROVIDER_PRESETS.keys()), default=None)
    p_cfg_set.add_argument("pairs", nargs="*", help="KEY=VALUE pairs")
    p_cfg.set_defaults(func=_cmd_config)

    p_init = sub.add_parser("init", help="Scaffold .veripr/ team rules in a repository (additive & safe)")
    p_init.add_argument("--repo", default=".", help="Target repository directory")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing rule files")
    p_init.add_argument("--json", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    p_rev = sub.add_parser("review", help="Run grounded PR/diff review on a local repo, GitHub repo URL, or PR")
    p_rev.add_argument("--repo", default=".", help="Local path, GitHub URL (https://github.com/owner/repo), or PR URL")
    p_rev.add_argument("--mode", choices=["auto", "workspace", "staged", "range", "commit", "scan"], default="auto")
    p_rev.add_argument("--base", default=None, help="Base ref for --mode range")
    p_rev.add_argument("--head", default=None, help="Head ref for --mode range")
    p_rev.add_argument("--commit", default=None, help="Commit SHA for --mode commit")
    p_rev.add_argument("--pr", default=None, help="GitHub PR ref (owner/repo#123 or URL)")
    p_rev.add_argument("--path", default=None, help="Comma-separated repo paths for scan mode")
    p_rev.add_argument("--exclude", default=None, help="Comma-separated exclude globs")
    p_rev.add_argument("--max-files", type=int, default=12, help="Max files in scan mode")
    p_rev.add_argument("--model", default=None, help="Override LLM model")
    p_rev.add_argument("--min-faithfulness", type=float, default=0.45)
    p_rev.add_argument("--sarif", default=None, help="Write verified findings to a SARIF 2.1.0 file")
    p_rev.add_argument(
        "--step-summary",
        nargs="?",
        const="__env__",
        default=None,
        help="Append Markdown summary to a file or $GITHUB_STEP_SUMMARY",
    )
    p_rev.add_argument("--fail-on", choices=["critical", "high", "medium", "low"], default=None, help="Exit 2 if verified findings meet/exceed severity")
    p_rev.add_argument("--dry-run", action="store_true", help="Preview files to inspect with zero LLM calls")
    p_rev.add_argument("--json", action="store_true", help="Output complete ReviewRun JSON")
    p_rev.set_defaults(func=_cmd_review)

    p_scan = sub.add_parser("scan", help="Full-file repository security/quality scan (alias for review --mode scan)")
    p_scan.add_argument("--repo", default=".", help="Local path or GitHub repo URL")
    p_scan.add_argument("--path", default=None, help="Comma-separated subpaths to scan")
    p_scan.add_argument("--exclude", default=None, help="Comma-separated exclude globs")
    p_scan.add_argument("--max-files", type=int, default=12)
    p_scan.add_argument("--model", default=None)
    p_scan.add_argument("--min-faithfulness", type=float, default=0.45)
    p_scan.add_argument("--sarif", default=None, help="Write verified findings to a SARIF 2.1.0 file")
    p_scan.add_argument(
        "--step-summary",
        nargs="?",
        const="__env__",
        default=None,
        help="Append Markdown summary to a file or $GITHUB_STEP_SUMMARY",
    )
    p_scan.add_argument("--fail-on", choices=["critical", "high", "medium", "low"], default=None)
    p_scan.add_argument("--dry-run", action="store_true")
    p_scan.add_argument("--json", action="store_true")
    p_scan.set_defaults(
        func=lambda a: _cmd_review(
            argparse.Namespace(
                db=a.db,
                repo=a.repo,
                mode="scan",
                base=None,
                head=None,
                commit=None,
                pr=None,
                path=a.path,
                exclude=a.exclude,
                max_files=a.max_files,
                model=a.model,
                min_faithfulness=a.min_faithfulness,
                sarif=a.sarif,
                step_summary=a.step_summary,
                fail_on=a.fail_on,
                dry_run=a.dry_run,
                json=a.json,
            )
        )
    )

    p_hook = sub.add_parser("install-hook", help="Install or uninstall the VeriPR git pre-commit hook")
    p_hook.add_argument("--repo", default=".", help="Target git repository directory")
    p_hook.add_argument("--fail-on", choices=["critical", "high", "medium", "low"], default="high")
    p_hook.add_argument("--uninstall", action="store_true", help="Remove hook and restore backup if present")
    p_hook.add_argument("--json", action="store_true")
    p_hook.set_defaults(func=_cmd_install_hook)

    p_mcp = sub.add_parser("mcp", help="Run VeriPR as a local stdio MCP server or print client configs")
    mcp_sub = p_mcp.add_subparsers(dest="mcp_cmd")
    p_mcp_cfg = mcp_sub.add_parser("config", help="Print ready-to-paste MCP configs for coding agents")
    p_mcp_cfg.add_argument(
        "--client",
        choices=["all", "claude", "cursor", "vscode", "codex", "antigravity"],
        default="all",
    )
    p_mcp_cfg.add_argument("--json", action="store_true")
    p_mcp.set_defaults(func=_cmd_mcp)

    p_repos = sub.add_parser("repos", help="List reviewed repositories in SQLite store")
    p_repos.add_argument("--json", action="store_true")
    p_repos.set_defaults(func=_cmd_repos)

    p_sess = sub.add_parser("sessions", help="List, inspect, compare, or export review sessions")
    sess_sub = p_sess.add_subparsers(dest="sessions_cmd")
    p_s_list = sess_sub.add_parser("list", help="List saved review runs")
    p_s_list.add_argument("--repo", default=None)
    p_s_list.add_argument("--limit", type=int, default=30)
    p_s_list.add_argument("--json", action="store_true")
    p_s_show = sess_sub.add_parser("show", help="Show run findings, evidence, and traces")
    p_s_show.add_argument("run_id")
    p_s_show.add_argument("--evidence", action="store_true")
    p_s_show.add_argument("--spans", action="store_true")
    p_s_show.add_argument("--json", action="store_true")
    p_s_cmp = sess_sub.add_parser("compare", help="Compare two runs on the same repository")
    p_s_cmp.add_argument("before")
    p_s_cmp.add_argument("after")
    p_s_cmp.add_argument("--scope", choices=["verified", "all"], default="verified")
    p_s_cmp.add_argument("--json", action="store_true")
    p_s_exp = sess_sub.add_parser("export", help="Export standalone HTML or SARIF 2.1.0 session report")
    p_s_exp.add_argument("run_id")
    p_s_exp.add_argument("--format", choices=["html", "sarif"], default="html")
    p_s_exp.add_argument("--out", default=None)
    p_sess.set_defaults(func=_cmd_sessions, repo=None, limit=30, json=False)

    p_dec = sub.add_parser("decide", help="Approve or reject (record to memory) a finding")
    p_dec.add_argument("run_id")
    p_dec.add_argument("finding_id")
    p_dec.add_argument("--decision", choices=["approved", "rejected"], required=True)
    p_dec.add_argument("--reason", default="")
    p_dec.set_defaults(func=_cmd_decide)

    p_app = sub.add_parser("apply-patch", help="Apply an approved, Docker-verified finding patch via git apply")
    p_app.add_argument("run_id")
    p_app.add_argument("finding_id")
    p_app.add_argument("--approve", action="store_true", help="Deprecated & refused: use interactive UI confirmation instead")
    p_app.add_argument(
        "--approval-token",
        default="",
        help="Short-lived single-use approval token obtained from an authenticated VeriPR UI confirmation",
    )
    p_app.add_argument(
        "--override-unverified",
        action="store_true",
        help="Explicitly override missing Docker verification (audited; never overrides failed checks)",
    )
    p_app.add_argument(
        "--override-reason",
        default="",
        help="Required audit reason (>=12 chars) when using --override-unverified",
    )
    p_app.set_defaults(func=_cmd_apply)

    p_vp = sub.add_parser("verify-patch", help="Test finding patch inside an isolated git worktree sandbox")
    p_vp.add_argument("run_id")
    p_vp.add_argument("finding_id")
    p_vp.add_argument("--json", action="store_true")
    p_vp.set_defaults(func=_cmd_verify_patch)

    p_gh = sub.add_parser("post-github", help="Post verified findings to a GitHub PR")
    p_gh.add_argument("run_id")
    p_gh.add_argument("--pr", required=True, help="owner/repo#123 or PR URL")
    p_gh.add_argument(
        "--ci-verified",
        action="store_true",
        help="Include verified findings even before human approval (for automated CI PR comments)",
    )
    p_gh.set_defaults(func=_cmd_post_github)

    p_srv = sub.add_parser("serve", help="Start VeriPR Web Portal & Studio")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8787)
    p_srv.add_argument("--open", action="store_true", help="Open VeriPR Studio in your default browser once ready")
    p_srv.add_argument("--no-open", action="store_true", help="Do not open a browser window")
    p_srv.add_argument("--no-trajectdb", action="store_true", help="Do not auto-start the local TrajectDB engine alongside Studio")
    p_srv.set_defaults(func=_cmd_serve)

    p_vw = sub.add_parser("viewer", help="Alias for serve")
    p_vw.add_argument("--host", default="127.0.0.1")
    p_vw.add_argument("--port", type=int, default=8787)
    p_vw.add_argument("--open", action="store_true", help="Open VeriPR Studio in your default browser once ready")
    p_vw.add_argument("--no-open", action="store_true", help="Do not open a browser window")
    p_vw.add_argument("--no-trajectdb", action="store_true", help="Do not auto-start the local TrajectDB engine alongside Studio")
    p_vw.set_defaults(func=_cmd_serve)

    p_ev = sub.add_parser("eval", help="Run the 24-candidate gate suite, --e2e synthetic PRs, or --public-prs 20+ real OSS PR benchmark")
    p_ev.add_argument("--json", action="store_true")
    p_ev.add_argument("--e2e", action="store_true", help="Run real end-to-end VeriPRAgent reviews on 6 labelled git PRs")
    p_ev.add_argument("--public-prs", action="store_true", help="Run head-to-head VeriPR vs plain single-prompt baseline across 20+ real public GitHub PRs")
    p_ev.add_argument("--dataset", default=None, help="Optional custom PR dataset JSON path for --public-prs")
    p_ev.add_argument("--adjudications", default=None, help="Optional custom adjudications JSON path for --public-prs")
    p_ev.add_argument("--limit", type=int, default=None, help="Optional cap on number of PRs for --public-prs")
    p_ev.add_argument("--runs", type=int, default=1, help="Number of repeated runs for --public-prs mean/std/variance/pass@k")
    p_ev.add_argument("--workers", type=int, default=1, help="Bounded case-level concurrency inside each repetition (1-8)")
    p_ev.add_argument("--checkout-repos", action="store_true", help="Checkout full repos at exact bug_commit_sha via cached bare clones")
    p_ev.add_argument("--run-original-tests", action="store_true", help="Run original fix test files inside --network=none Docker where practical")
    p_ev.add_argument("--model", default=None, help="Override LLM model for --e2e / --public-prs run")
    p_ev.add_argument("--cases", default=None, help="Comma-separated case IDs subset")
    p_ev.add_argument("--save-report", nargs="?", const="__default__", default=None, help="Save JSON report to disk")
    p_ev.add_argument("--require-turing", action="store_true", help="Exit 2 if Future AGI Turing cloud evaluation did not score any items")
    p_ev.set_defaults(func=_cmd_eval)

    p_tdb = sub.add_parser("trajectdb", help="Inspect, query, start, backfill, and branch TrajectDB trajectories")
    tdb_sub = p_tdb.add_subparsers(dest="tdb_cmd")
    tdb_sub.add_parser("status", help="Show TrajectDB SDK, binary, OTLP, and server health")
    p_t_start = tdb_sub.add_parser("start", help="Start managed local TrajectDB server")
    p_t_start.add_argument("--bind", default="127.0.0.1:4318")
    tdb_sub.add_parser("stop", help="Stop managed local TrajectDB server")
    tdb_sub.add_parser("sync", help="Backfill existing SQLite review runs into TrajectDB")
    p_t_q = tdb_sub.add_parser("query", help="Run read-only SQL/ATQL query against TrajectDB")
    p_t_q.add_argument("sql")
    p_t_tl = tdb_sub.add_parser("timeline", help="Inspect trajectory steps and TrajectDB timeline for a run")
    p_t_tl.add_argument("run_id")
    p_t_br = tdb_sub.add_parser("branch", help="Fork and genuinely re-run VeriPR from a checkpoint step")
    p_t_br.add_argument("run_id")
    p_t_br.add_argument("--from-step", type=int, default=0)
    p_t_br.add_argument("--name", default=None)
    p_t_br.add_argument("--model", default=None)
    p_t_br.add_argument("--rule", default=None, help="Rule preset e.g. security_api.md, python.md, default.md")
    p_t_br.add_argument("--prompt", default=None)
    p_t_br.add_argument("--json", action="store_true")
    p_t_diff = tdb_sub.add_parser("diff", help="Diff baseline and counterfactual branch runs")
    p_t_diff.add_argument("base_run_id")
    p_t_diff.add_argument("branch_run_id")
    p_t_demo = tdb_sub.add_parser("demo", help="Run the side-by-side counterfactual demo")
    p_t_demo.add_argument("--run-id", default=None)
    p_t_demo.add_argument("--model", default=None)
    p_t_demo.add_argument("--rule", default="security_api.md")
    p_t_demo.add_argument("--json", action="store_true")
    p_tdb.set_defaults(func=_cmd_trajectdb)

    parsed = parser.parse_args(argv)
    return int(parsed.func(parsed))


if __name__ == "__main__":
    raise SystemExit(main())
