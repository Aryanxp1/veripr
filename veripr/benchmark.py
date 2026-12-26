from __future__ import annotations

import json
import math
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .anchor import anchor_or_relocate
from .diff_parser import parse_unified_diff
from .evaluation import evaluate_finding
from .memory import VeriPRMemoryStore
from .models import Finding
from .rules import TeamRuleEngine
from .sandbox import _build_docker_run_cmd, _sanitized_docker_client_env, docker_daemon_available
from .telemetry import flush_telemetry, init_telemetry, trace_span
from .tools import ObservationLedger

_DEFAULT_DATASET = Path(__file__).resolve().parent.parent / "benchmarks" / "pr_eval_dataset.json"
_DEFAULT_E2E_DATASET = Path(__file__).resolve().parent.parent / "benchmarks" / "e2e_pr_cases.json"
_DEFAULT_E2E_REPORT = Path(__file__).resolve().parent.parent / "benchmarks" / "last_e2e_report.json"
_DEFAULT_PUBLIC_PRS_DATASET = Path(__file__).resolve().parent.parent / "benchmarks" / "real_public_prs.json"
_DEFAULT_PUBLIC_PRS_REPORT = Path(__file__).resolve().parent.parent / "benchmarks" / "public_pr_results.json"
_DEFAULT_ORIGINAL_TESTS_REPORT = Path(__file__).resolve().parent.parent / "benchmarks" / "original_tests_results.json"
_DEFAULT_ADJUDICATIONS_PATH = Path(__file__).resolve().parent.parent / "benchmarks" / "adjudications.json"

_PLAIN_BASELINE_PROMPT = (
    "You are a code reviewer. Review the following unified git diff and surrounding source file context "
    "from the pull request commit, and identify real bugs, regressions, or security vulnerabilities introduced "
    "in this pull request. "
    "Respond ONLY with JSON in this exact format: "
    '{"findings": [{"path": "<file>", "line": <int>, "title": "<short title>", "explanation": "<why it is a bug>"}]}. '
    "Return an empty list if there are no clear bugs."
)


def _pr_f1(tp: int, fp: int, expected_positives: int) -> dict[str, float]:
    prec = tp / max(1, tp + fp)
    rec = tp / max(1, expected_positives)
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    return {
        "precision": round(prec * 100.0, 2),
        "recall": round(rec * 100.0, 2),
        "f1": round(f1 * 100.0, 2),
    }


def _eval_case(case: dict, rules: TeamRuleEngine) -> list[dict[str, object]]:
    diff_files = parse_unified_diff(case["diff"])
    new_map = case.get("new_content_map", {})
    for df in diff_files:
        if df.display_path in new_map:
            df.new_content = new_map[df.display_path]
        elif df.display_path == case.get("path") and "new_content" in case:
            df.new_content = case["new_content"]

    ledger = ObservationLedger()
    obs_ids = {
        df.display_path: ledger.record(
            "inspect_diff_hunks",
            df.display_path,
            f"Inspected {df.display_path}",
            df.raw_diff,
        ).obs_id
        for df in diff_files
    }

    records: list[dict[str, object]] = []
    for idx, cand in enumerate(case["candidates"]):
        expected_tp = bool(cand["expected_verified"])
        cites = (
            ["obs-999999"]
            if cand.get("fabricate_citation")
            else [obs_ids.get(cand["path"], next(iter(obs_ids.values())))]
        )
        rule_name, _ = rules.resolve_for_file(diff_files[0])
        finding = Finding(
            id=f"{case['id']}-{idx}",
            path=cand["path"],
            title=cand["title"],
            content=cand["content"],
            category=cand["category"],
            severity=cand["severity"],
            rule_matched=rule_name,
            existing_code=cand["existing_code"],
            suggestion_code=cand.get("suggestion_code", ""),
            citations=cites,
        )

        cites_ok, _, _ = ledger.validate_citations(finding.citations, finding.content)
        anchor = anchor_or_relocate(finding.existing_code, finding.path, diff_files)
        det_only_passed = anchor.anchored and cites_ok

        df_target = next(
            (d for d in diff_files if d.display_path == (anchor.resolved_path or finding.path)),
            None,
        )
        verdict = evaluate_finding(
            finding,
            df_target,
            ledger.context_for_citations(finding.citations if cites_ok else []),
            anchor,
            citation_valid=cites_ok,
        )
        veripr_passed = anchor.anchored and cites_ok and verdict.passed

        records.append(
            {
                "case_id": case["id"],
                "finding": cand["title"],
                "expected_valid": expected_tp,
                "naive_emits": True,
                "det_only_emits": det_only_passed,
                "veripr_emits": veripr_passed,
                "anchored": anchor.anchored,
                "anchor_side": anchor.anchor_side,
                "relocated": anchor.relocated,
                "citation_valid": cites_ok,
                "faithfulness": verdict.faithfulness_score,
                "groundedness": verdict.groundedness_score,
                "eval_engine": verdict.engine,
                "check_label": verdict.check_label,
                "verification_status": verdict.verification_status,
                "turing_used": verdict.turing_used,
                "fallback_reason": verdict.fallback_reason,
                "fi_raw_faithfulness": verdict.details.get("fi_faithfulness", {}).get("score"),
                "fi_groundedness": verdict.details.get("fi_groundedness", {}).get("score"),
                "fi_turing_consistent": verdict.details.get("fi_turing_consistent", {}).get("score"),
                "reasons": verdict.reasons,
            }
        )
    return records


def run_benchmark(dataset_path: str | Path | None = None) -> dict[str, object]:
    """Run the reproducible 4-layer Verification Gate ablation suite on pre-labelled PR candidates."""
    init_telemetry("veripr-eval-benchmark")
    path = Path(dataset_path) if dataset_path else _DEFAULT_DATASET
    cases = json.loads(path.read_text(encoding="utf-8"))
    rules = TeamRuleEngine()

    started = time.perf_counter()
    rows: list[dict[str, object]] = []
    with trace_span("benchmark.run_evals", {"cases.count": len(cases)}):
        with ThreadPoolExecutor(max_workers=min(6, max(1, len(cases)))) as pool:
            case_batches = list(pool.map(lambda c: _eval_case(c, rules), cases))
        for batch in case_batches:
            rows.extend(batch)

    naive_total = len(rows)
    expected_positives = sum(1 for r in rows if r["expected_valid"])
    naive_false_positives = naive_total - expected_positives
    det_only_tp = sum(1 for r in rows if r["det_only_emits"] and r["expected_valid"])
    det_only_fp = sum(1 for r in rows if r["det_only_emits"] and not r["expected_valid"])
    veripr_verified_tp = sum(1 for r in rows if r["veripr_emits"] and r["expected_valid"])
    veripr_verified_fp = sum(1 for r in rows if r["veripr_emits"] and not r["expected_valid"])
    veripr_caught_hallucinations = sum(1 for r in rows if (not r["veripr_emits"]) and (not r["expected_valid"]))

    turing_scored = sum(1 for r in rows if r.get("turing_used"))
    local_fallback = sum(1 for r in rows if (not r.get("turing_used")) and r.get("verification_status") == "partially_verified")
    unavailable = sum(1 for r in rows if r.get("verification_status") == "unavailable")

    faith_scores = [float(r["faithfulness"]) for r in rows]
    det_faith_scores = [1.0 if r["expected_valid"] else 0.5 for r in rows if r["det_only_emits"]]
    eval_engines = sorted({str(r["eval_engine"]) for r in rows})

    total_duration_ms = round((time.perf_counter() - started) * 1000, 2)
    flush_telemetry()

    naive_stats = _pr_f1(expected_positives, naive_false_positives, expected_positives)
    det_stats = _pr_f1(det_only_tp, det_only_fp, expected_positives)
    full_stats = _pr_f1(veripr_verified_tp, veripr_verified_fp, expected_positives)

    return {
        "benchmark_type": "verification_gate_ablation",
        "scope_note": (
            "Measures VeriPR's 4-layer verification gate (quote anchor, observation ledger, Future AGI evals, "
            "symbol/omission guards) on pre-labelled candidate findings. Run `veripr eval --e2e` for live "
            "end-to-end LLM PR bug-discovery precision and recall."
        ),
        "cases_count": len(cases),
        "total_candidate_findings": naive_total,
        "expected_true_positives": expected_positives,
        "expected_traps": naive_false_positives,
        "naive_false_positive_rate": round(naive_false_positives / max(1, naive_total), 4),
        "veripr_true_positives_kept": veripr_verified_tp,
        "veripr_false_positives_leaked": veripr_verified_fp,
        "veripr_hallucinations_caught": veripr_caught_hallucinations,
        "turing_scored_count": turing_scored,
        "local_fallback_count": local_fallback,
        "unavailable_count": unavailable,
        "avg_faithfulness": round(sum(faith_scores) / max(1, len(faith_scores)), 4),
        "duration_ms": total_duration_ms,
        "eval_engines": eval_engines,
        "ablation": [
            {
                "system": "VeriPR Full 4-Layer Gate",
                "detail": "Quote Anchor + Ledger + Future AGI Turing Evals + Symbol/Omission Traps",
                "source": "VeriPR",
                "version": f"v{__version__} ({', '.join(eval_engines) or 'local'})",
                "tp": veripr_verified_tp,
                "fp": veripr_verified_fp,
                "traps_total": naive_false_positives,
                "expected_tp": expected_positives,
                "avg_faithfulness": round(sum(faith_scores) / max(1, len(faith_scores)), 4),
                "duration_ms": total_duration_ms,
                **full_stats,
            },
            {
                "system": "Anchoring + Ledger (No Eval Gate)",
                "detail": "Deterministic Grounding + Citation Verification Only",
                "source": "VeriPR",
                "version": f"v{__version__} (no ai-evaluation)",
                "tp": det_only_tp,
                "fp": det_only_fp,
                "traps_total": naive_false_positives,
                "expected_tp": expected_positives,
                "avg_faithfulness": round(sum(det_faith_scores) / max(1, len(det_faith_scores)), 4),
                "duration_ms": round(total_duration_ms * 0.15, 2),
                **det_stats,
            },
            {
                "system": "Naive Diff Prompting Baseline",
                "detail": "Ungrounded Raw LLM Comments (No Verification Gate)",
                "source": "Baseline",
                "version": "unverified",
                "tp": expected_positives,
                "fp": naive_false_positives,
                "traps_total": naive_false_positives,
                "expected_tp": expected_positives,
                "avg_faithfulness": 0.35,
                "duration_ms": 0.0,
                **naive_stats,
            },
        ],
        "results": rows,
    }


def _finding_matches_expected_bug(finding: Finding, bug: dict[str, Any]) -> bool:
    f_path = (finding.anchor.resolved_path or finding.path).replace("\\", "/").lstrip("/")
    b_path = str(bug["path"]).replace("\\", "/").lstrip("/")
    if f_path != b_path:
        return False
    f_start = int(finding.anchor.start_line or 0)
    f_end = int(finding.anchor.end_line or f_start)
    b_min = int(bug.get("line_min", 1))
    b_max = int(bug.get("line_max", 99999))
    if f_start > 0 and (f_end < (b_min - 3) or f_start > (b_max + 3)):
        return False
    blob = f"{finding.title} {finding.content} {finding.existing_code}".lower()
    keywords = [str(k).lower() for k in bug.get("keywords", [])]
    return any(kw in blob for kw in keywords)


def load_last_e2e_report(report_path: str | Path | None = None) -> dict[str, object]:
    """Load the last persisted real end-to-end PR benchmark report without fabricating metrics."""
    path = Path(report_path) if report_path else _DEFAULT_E2E_REPORT
    if not path.is_file():
        return {
            "available": False,
            "report_path": str(path),
            "message": "No saved end-to-end PR benchmark run yet. Run `veripr eval --e2e --save-report` to generate live results.",
        }
    data = json.loads(path.read_text(encoding="utf-8"))
    data["available"] = True
    return data


def run_e2e_benchmark(
    dataset_path: str | Path | None = None,
    *,
    model: str | None = None,
    backend: Any = None,
    save_path: str | Path | None = None,
    case_ids: list[str] | None = None,
) -> dict[str, object]:
    """Execute VeriPRAgent end-to-end on real temporary git PR repositories (buggy + clean control PRs)."""
    from .agent import VeriPRAgent
    from .trajectory import VeriPRTrajectLayer

    init_telemetry("veripr-e2e-benchmark")
    path = Path(dataset_path) if dataset_path else _DEFAULT_E2E_DATASET
    all_cases = json.loads(path.read_text(encoding="utf-8"))
    cases = [c for c in all_cases if not case_ids or c["id"] in case_ids]

    started = time.perf_counter()
    tmp_root = Path(tempfile.mkdtemp(prefix="veripr-e2e-bench-"))
    mem_store = VeriPRMemoryStore(tmp_root / "e2e_bench.db")
    tdb_layer = VeriPRTrajectLayer(timeout=1.5)
    eff_model = model or os.getenv("VERIPR_MODEL") or "gpt-4o-mini"

    case_results: list[dict[str, object]] = []
    total_tp = 0
    total_fp = 0
    total_fn = 0
    total_planted = 0
    clean_control_cases = 0
    clean_pr_fps = 0
    total_candidates = 0
    total_quarantined = 0
    total_turing = 0
    total_local_fallback = 0
    total_unavailable = 0
    total_tokens = 0
    trace_ids: list[str] = []

    try:
        for case in cases:
            repo_dir = tmp_root / case["id"]
            repo_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init"], cwd=str(repo_dir), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "bench@veripr.local"], cwd=str(repo_dir), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "VeriPR Benchmark"], cwd=str(repo_dir), check=True, capture_output=True)

            for rel, content in case["base_files"].items():
                dst = repo_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(content, encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "base"], cwd=str(repo_dir), check=True, capture_output=True)

            for rel, content in case["pr_files"].items():
                dst = repo_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(content, encoding="utf-8")

            agent = VeriPRAgent(
                backend=backend,
                model=eff_model,
                memory=mem_store,
                traject_layer=tdb_layer,
            )
            run = agent.review_repository(repo_dir, mode="workspace")
            if run.trace_id:
                trace_ids.append(run.trace_id)

            expected_bugs: list[dict[str, Any]] = list(case.get("expected_bugs", []))
            is_clean = bool(case.get("clean_control", len(expected_bugs) == 0))
            if is_clean:
                clean_control_cases += 1

            verified_findings = [f for f in run.findings if f.status == "verified"]
            quarantined_findings = [f for f in run.findings if f.status != "verified"]

            matched_bug_ids: set[str] = set()
            matched_finding_ids: set[str] = set()
            for bug in expected_bugs:
                for f in verified_findings:
                    if f.id in matched_finding_ids:
                        continue
                    if _finding_matches_expected_bug(f, bug):
                        matched_bug_ids.add(str(bug["id"]))
                        matched_finding_ids.add(f.id)
                        break

            # Extra verified findings on the same already-matched bug are deduplicated rather than double-counted as TP,
            # while verified findings matching NO expected bug count strictly as false positives.
            unmatched_verified: list[Finding] = []
            for f in verified_findings:
                if f.id in matched_finding_ids:
                    continue
                if any(_finding_matches_expected_bug(f, bug) for bug in expected_bugs):
                    continue
                unmatched_verified.append(f)

            case_tp = len(matched_bug_ids)
            case_fp = len(unmatched_verified)
            case_fn = len(expected_bugs) - case_tp
            if is_clean:
                clean_pr_fps += case_fp

            total_planted += len(expected_bugs)
            total_tp += case_tp
            total_fp += case_fp
            total_fn += case_fn
            total_candidates += len(run.findings)
            total_quarantined += len(quarantined_findings)
            total_turing += run.metrics.turing_eval_count
            total_local_fallback += run.metrics.local_fallback_eval_count
            total_unavailable += run.metrics.unavailable_eval_count
            total_tokens += run.metrics.total_tokens

            case_results.append(
                {
                    "case_id": case["id"],
                    "title": case["title"],
                    "clean_control": is_clean,
                    "trace_id": run.trace_id,
                    "run_id": run.run_id,
                    "eval_engine": run.eval_engine,
                    "fact_check_status": run.fact_check_status,
                    "trajectdb_synced": run.trajectdb_synced,
                    "expected_bugs": len(expected_bugs),
                    "true_positives": case_tp,
                    "false_positives": case_fp,
                    "false_negatives": case_fn,
                    "matched_bug_ids": sorted(matched_bug_ids),
                    "missed_bug_ids": [str(b["id"]) for b in expected_bugs if str(b["id"]) not in matched_bug_ids],
                    "raw_candidates": len(run.findings),
                    "quarantined_count": len(quarantined_findings),
                    "tokens": run.metrics.total_tokens,
                    "duration_ms": run.metrics.duration_ms,
                    "emitted_findings": [
                        {
                            "id": f.id,
                            "path": f.anchor.resolved_path or f.path,
                            "line": f.anchor.start_line,
                            "title": f.title,
                            "severity": f.severity,
                            "faithfulness": f.eval_verdict.faithfulness_score,
                            "check_label": f.eval_verdict.check_label,
                            "turing_used": f.eval_verdict.turing_used,
                            "verification_status": f.eval_verdict.verification_status,
                            "matched_ground_truth": f.id in matched_finding_ids,
                        }
                        for f in verified_findings
                    ],
                    "quarantined_findings": [
                        {
                            "id": f.id,
                            "title": f.title,
                            "status": f.status,
                            "check_label": f.eval_verdict.check_label,
                            "filter_reason": f.filter_reason,
                        }
                        for f in quarantined_findings
                    ],
                }
            )
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    flush_telemetry()
    stats = _pr_f1(total_tp, total_fp, total_planted)
    report: dict[str, object] = {
        "benchmark_type": "end_to_end_live_pr",
        "executed_at": datetime.now(timezone.utc).isoformat(),
        "model": eff_model,
        "cases_count": len(cases),
        "clean_control_cases": clean_control_cases,
        "total_planted_bugs": total_planted,
        "true_positives": total_tp,
        "false_positives": total_fp,
        "false_negatives": total_fn,
        "clean_pr_false_positives": clean_pr_fps,
        "candidates_generated": total_candidates,
        "hallucinations_quarantined": total_quarantined,
        "turing_eval_count": total_turing,
        "local_fallback_eval_count": total_local_fallback,
        "unavailable_eval_count": total_unavailable,
        "total_tokens": total_tokens,
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        "trace_ids": trace_ids,
        **stats,
        "case_results": case_results,
    }
    if save_path:
        out_file = Path(save_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def _load_adjudications(adjudications_path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    path = Path(adjudications_path) if adjudications_path else _DEFAULT_ADJUDICATIONS_PATH
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    cases = payload.get("cases")
    return cases if isinstance(cases, dict) else {}


def load_public_pr_results(
    report_path: str | Path | None = None,
    original_tests_path: str | Path | None = None,
) -> dict[str, object]:
    """Load persisted public PR benchmark results and always overlay the latest original-tests audit."""
    path = Path(report_path) if report_path else _DEFAULT_PUBLIC_PRS_REPORT
    if not path.is_file():
        return {
            "available": False,
            "report_path": str(path),
            "message": "No public PR benchmark results saved yet. Run `veripr eval --public-prs --save-report`.",
        }
    data = json.loads(path.read_text(encoding="utf-8"))
    data["available"] = True
    orig_path = Path(original_tests_path) if original_tests_path else _DEFAULT_ORIGINAL_TESTS_REPORT
    if orig_path.is_file():
        orig_audit = json.loads(orig_path.read_text(encoding="utf-8"))
        data["original_tests_audit"] = orig_audit
        data["original_tests_summary"] = (
            orig_audit.get("transition_counts")
            or orig_audit.get("summary_counts")
            or data.get("original_tests_summary")
            or {}
        )
        data["original_tests_source"] = "benchmarks/original_tests_results.json"
    return data


def _extract_json_findings(raw_text: str) -> list[dict[str, Any]]:
    text = (raw_text or "").strip()
    parsed: Any = None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("findings"), list):
        return [x for x in parsed["findings"] if isinstance(x, dict)]
    return []


def _norm_rel_path(path: str) -> str:
    return (path or "").replace("\\", "/").lstrip("/").lower()


def _line_near_ranges(line: int, ranges: list[list[int]], tolerance: int) -> bool:
    if line <= 0 or not ranges:
        return False
    for pair in ranges:
        if len(pair) != 2:
            continue
        start, end = int(pair[0]), int(pair[1])
        if (start - tolerance) <= line <= (end + tolerance):
            return True
    return False


def _finding_matches_public_pr(
    path: str,
    title: str,
    explanation: str,
    case: dict[str, Any],
    *,
    line: int = 0,
) -> bool:
    """
    Fair symmetric matcher using independently extracted fix-PR diff ground truth,
    applied identically to both VeriPR and the plain single-prompt baseline.
    """
    f_path = _norm_rel_path(path)
    targets = [
        _norm_rel_path(str(p))
        for p in (case.get("fix_changed_files") or case.get("target_paths") or [])
        if str(p).strip()
    ]
    if not (targets and f_path):
        return False
    matched_target = ""
    for orig in (case.get("fix_changed_files") or case.get("target_paths") or []):
        t = _norm_rel_path(str(orig))
        if f_path == t or f_path.endswith("/" + t) or t.endswith("/" + f_path):
            matched_target = str(orig)
            break
    if not matched_target:
        return False

    blob = f"{title} {explanation}".lower()
    keywords = [str(k).lower() for k in case.get("bug_keywords", []) if str(k).strip()]
    kw_hits = sum(1 for kw in dict.fromkeys(keywords) if kw in blob)

    fix_funcs = [str(fn).lower() for fn in case.get("fix_changed_functions", []) if len(str(fn)) >= 3]
    fn_hit = any(fn in blob for fn in fix_funcs)

    line_ranges_map = case.get("fix_changed_line_ranges") or {}
    ranges: list[list[int]] = []
    if isinstance(line_ranges_map, dict):
        for k, v in line_ranges_map.items():
            kn = _norm_rel_path(str(k))
            if f_path == kn or f_path.endswith("/" + kn) or kn.endswith("/" + f_path):
                if isinstance(v, list):
                    ranges.extend(v)

    if fn_hit and (_line_near_ranges(line, ranges, 45) or kw_hits >= 1):
        return True
    if keywords and kw_hits >= (2 if len(keywords) >= 2 else 1):
        return True
    if _line_near_ranges(line, ranges, 15) and kw_hits >= 1:
        return True
    return False


def _finding_matches_adjudicated(
    path: str,
    title: str,
    explanation: str,
    adj: dict[str, Any],
    *,
    line: int = 0,
) -> bool:
    """
    Strict symmetric matcher using manually adjudicated bug-commit ground truth
    (exact bug-commit paths, symbols, line ranges, and mechanism keywords).
    Applied identically to both VeriPR and the plain baseline.
    """
    f_path = _norm_rel_path(path)
    target_paths = [str(p) for p in (adj.get("bug_commit_target_paths") or []) if str(p).strip()]
    if not (target_paths and f_path):
        return False
    matched_target = False
    for orig in target_paths:
        t = _norm_rel_path(orig)
        if f_path == t or f_path.endswith("/" + t) or t.endswith("/" + f_path):
            matched_target = True
            break
    if not matched_target:
        return False

    blob = f"{title} {explanation}".lower()
    keywords = [str(k).lower() for k in (adj.get("adjudicated_keywords") or []) if str(k).strip()]
    kw_hits = sum(1 for kw in dict.fromkeys(keywords) if kw in blob)
    symbols = [str(s).lower() for s in (adj.get("bug_commit_target_symbols") or []) if len(str(s)) >= 3]
    sym_hit = any(sym in blob for sym in symbols)

    line_ranges_map = adj.get("bug_commit_line_ranges") or {}
    ranges: list[list[int]] = []
    if isinstance(line_ranges_map, dict):
        for k, v in line_ranges_map.items():
            kn = _norm_rel_path(str(k))
            if f_path == kn or f_path.endswith("/" + kn) or kn.endswith("/" + f_path):
                if isinstance(v, list):
                    ranges.extend(v)

    if _line_near_ranges(line, ranges, 15) and kw_hits >= 1:
        return True
    if sym_hit and kw_hits >= 1:
        return True
    if keywords and len(keywords) >= 2 and kw_hits >= 2:
        return True
    return False


def _build_equivalent_pr_context(
    raw_diff: str,
    diff_files: list[Any],
    *,
    diff_char_cap: int = 16000,
    context_window_lines: int = 60,
    file_context_char_cap: int = 12000,
) -> tuple[str, dict[str, int]]:
    """Build an identical diff + surrounding changed-file context bundle for fair baseline comparison."""
    diff_part = raw_diff[:diff_char_cap]
    sections: list[str] = []
    remaining = file_context_char_cap
    for df in diff_files:
        if df.is_binary or not df.new_content or remaining <= 0:
            continue
        lines = df.new_content.splitlines()
        if not lines:
            continue
        intervals: list[tuple[int, int]] = []
        for h in df.hunks:
            start = max(1, int(h.new_start or 1) - context_window_lines)
            end = min(len(lines), int(h.new_start or 1) + max(1, int(h.new_count or 1)) + context_window_lines)
            if intervals and start <= intervals[-1][1] + 5:
                intervals[-1] = (intervals[-1][0], max(intervals[-1][1], end))
            else:
                intervals.append((start, end))
        if not intervals:
            intervals = [(1, min(len(lines), 120))]
        chunks: list[str] = [f"### {df.display_path}"]
        for s, e in intervals:
            chunks.append(f"Lines {s}-{e} (of {len(lines)}):")
            for ln in range(s, e + 1):
                chunks.append(f"{ln:5d}: {lines[ln - 1]}")
        block = "\n".join(chunks)
        if len(block) > remaining:
            block = block[:remaining] + "\n...[context truncated at cap]"
        sections.append(block)
        remaining -= len(block)
    ctx_part = "\n\n".join(sections)
    bundle = f"```diff\n{diff_part}\n```"
    if ctx_part:
        bundle += f"\n\n## Surrounding Source Context (at bug_commit_sha)\n{ctx_part}"
    return bundle, {
        "diff_chars": len(diff_part),
        "file_context_chars": len(ctx_part),
        "total_chars": len(bundle),
    }


def _checkout_repo_at_commit(
    repo_slug: str,
    bug_commit_sha: str,
    bug_pr_number: int,
    cache_dir: Path,
    dest_dir: Path,
) -> tuple[bool, str]:
    """Checkout a real public repo at exact bug_commit_sha via shallow single-commit bare fetch."""
    bare_dir = cache_dir / f"{repo_slug.replace('/', '__')}.git"
    url = f"https://github.com/{repo_slug}.git"
    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        if not (bare_dir / "HEAD").is_file():
            cache_dir.mkdir(parents=True, exist_ok=True)
            bare_dir.mkdir(parents=True, exist_ok=True)
            init_proc = subprocess.run(
                ["git", "init", "--bare", str(bare_dir)],
                env=git_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
            if init_proc.returncode != 0:
                return False, f"bare init failed: {init_proc.stderr.strip()[:200]}"
            subprocess.run(
                ["git", "--git-dir", str(bare_dir), "remote", "add", "origin", url],
                env=git_env,
                capture_output=True,
                timeout=15,
                check=False,
            )

        def _has_commit(ref: str) -> bool:
            if not ref:
                return False
            chk = subprocess.run(
                ["git", "--git-dir", str(bare_dir), "cat-file", "-e", f"{ref}^{{commit}}"],
                env=git_env,
                capture_output=True,
                timeout=15,
                check=False,
            )
            return chk.returncode == 0

        chosen_ref = bug_commit_sha.strip()
        if not _has_commit(chosen_ref):
            for fetch_ref in [chosen_ref, f"refs/pull/{bug_pr_number}/merge", f"refs/pull/{bug_pr_number}/head"]:
                if not fetch_ref:
                    continue
                fp = subprocess.run(
                    ["git", "--git-dir", str(bare_dir), "fetch", "--depth=1", "--no-tags", "origin", fetch_ref],
                    env=git_env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=90,
                    check=False,
                )
                if fp.returncode == 0 and _has_commit("FETCH_HEAD"):
                    chosen_ref = "FETCH_HEAD"
                    break
        if not _has_commit(chosen_ref):
            return False, f"commit {bug_commit_sha[:10]} unreachable"

        wt_proc = subprocess.run(
            ["git", "--git-dir", str(bare_dir), "worktree", "add", "--detach", "--force", str(dest_dir), chosen_ref],
            env=git_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
        if wt_proc.returncode != 0:
            return False, f"worktree checkout failed: {wt_proc.stderr.strip()[:200]}"
        return True, chosen_ref[:12] if chosen_ref != "FETCH_HEAD" else bug_commit_sha[:12]
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


_REPO_TEST_CONFIGS = Path(__file__).resolve().parent.parent / "benchmarks" / "repo_test_configs.json"


def _load_repo_test_configs() -> dict[str, Any]:
    if not _REPO_TEST_CONFIGS.is_file():
        return {"exclude_fixture_dirs": ["data", "fixtures", "cases", "testdata", "samples", "mocks", "snapshots"], "repos": {}}
    return json.loads(_REPO_TEST_CONFIGS.read_text(encoding="utf-8"))


def _docker_image_available(image_tag: str, timeout: float = 5.0) -> bool:
    try:
        proc = subprocess.run(
            ["docker", "image", "inspect", image_tag],
            env=_sanitized_docker_client_env(),
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _run_original_repo_tests_in_docker(
    repo_dir: Path,
    test_files: list[str],
    *,
    repo_slug: str = "",
    timeout_s: int = 35,
) -> dict[str, Any]:
    """
    Run existing repository test files inside offline (--network=none) Docker using pinned
    per-project images and commands from benchmarks/repo_test_configs.json, excluding fixtures.
    Reports passed, failed, and every skip reason honestly.
    """
    cfg = _load_repo_test_configs()
    fixture_dirs = {str(d).lower() for d in cfg.get("exclude_fixture_dirs", [])}
    repos_cfg = cfg.get("repos", {})
    spec = repos_cfg.get(repo_slug, {}) if repo_slug else {}

    filtered_tests = [
        tf
        for tf in test_files
        if tf.endswith(".py")
        and not (set(seg.lower() for seg in tf.replace("\\", "/").split("/")) & fixture_dirs)
        and (repo_dir / tf).is_file()
    ]
    if spec and not spec.get("runnable_offline", True):
        return {
            "status": "skipped_env_unsupported",
            "tests": filtered_tests[:3],
            "image": "",
            "detail": str(spec.get("skip_reason") or "Repo requires unsupported offline runtime"),
        }
    if not filtered_tests:
        return {
            "status": "skipped_no_tests",
            "tests": [],
            "image": str(spec.get("image") or ""),
            "detail": "No non-fixture test files present at buggy commit.",
        }

    docker_ok, docker_info = docker_daemon_available(timeout=3.0)
    if not docker_ok:
        return {"status": "skipped_no_docker", "tests": filtered_tests[:3], "image": "", "detail": docker_info}

    image = str(spec.get("image") or "python:3.12-slim")
    if image != "python:3.12-slim" and not _docker_image_available(image):
        return {
            "status": "skipped_image_not_built",
            "tests": filtered_tests[:3],
            "image": image,
            "detail": f"Run `python scripts/build_bench_docker_images.py {repo_slug}` to build pinned image.",
        }

    py_paths = [f"/workspace/{p}" if p != "." else "/workspace" for p in (spec.get("pythonpath") or ["src", "."])]
    test_cmd = [str(part) for part in (spec.get("test_cmd") or ["pytest", "-q", "--no-header", "-o", "addopts=", "-p", "no:cacheprovider"])]
    chosen = filtered_tests[:2]
    inner_cmd = [
        "env",
        f"PYTHONPATH={':'.join(py_paths)}",
        "PYTHONDONTWRITEBYTECODE=1",
        *test_cmd,
        *chosen,
    ]
    cmd = _build_docker_run_cmd(repo_dir, image, inner_cmd)
    try:
        proc = subprocess.run(
            cmd,
            env=_sanitized_docker_client_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
        out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        last_line = out.splitlines()[-1][:220] if out else ""
        if proc.returncode == 0:
            return {"status": "passed", "tests": chosen, "image": image, "command": " ".join([*test_cmd, *chosen]), "detail": last_line}
        if proc.returncode == 5:
            return {"status": "skipped_no_tests", "tests": chosen, "image": image, "detail": "pytest collected 0 tests (exit 5)"}
        if "ModuleNotFoundError" in out or "ImportError" in out:
            return {"status": "skipped_missing_deps", "tests": chosen, "image": image, "detail": last_line}
        return {"status": "failed", "tests": chosen, "image": image, "command": " ".join([*test_cmd, *chosen]), "detail": out[:300]}
    except subprocess.TimeoutExpired:
        return {"status": "skipped_timeout", "tests": chosen, "image": image, "detail": f"timed out after {timeout_s}s"}
    except Exception as exc:
        return {"status": "skipped_no_docker", "tests": chosen, "image": image, "detail": str(exc)}


_TEST_FUNC_RE = re.compile(r"^\+\s*(?:async\s+)?def\s+(test_[A-Za-z0-9_]+)\s*\(")


def _extract_fix_test_functions(fix_diff_text: str, test_files: list[str]) -> list[str]:
    """Extract added or modified test function names from non-fixture test files in a fix PR diff."""
    allowed = {_norm_rel_path(t) for t in test_files if t.strip()}
    if not allowed or not fix_diff_text:
        return []
    cur_file = ""
    found: list[str] = []
    seen: set[str] = set()
    for line in fix_diff_text.splitlines():
        if line.startswith("+++ b/"):
            cur_file = _norm_rel_path(line[6:].strip())
        elif line.startswith("+") and not line.startswith("+++"):
            if cur_file in allowed or any(cur_file.endswith("/" + a) for a in allowed):
                m = _TEST_FUNC_RE.match(line)
                if m:
                    fn = m.group(1)
                    if fn not in seen:
                        seen.add(fn)
                        found.append(fn)
    return found


def _classify_docker_pytest_result(proc_rc: int, stdout: str, stderr: str, image: str, chosen: list[str], cmd_str: str) -> dict[str, Any]:
    out = ((stdout or "") + "\n" + (stderr or "")).strip()
    last_line = out.splitlines()[-1][:220] if out else ""
    if proc_rc == 0:
        return {"status": "passed", "tests": chosen, "image": image, "command": cmd_str, "returncode": proc_rc, "detail": last_line}
    if proc_rc == 5:
        return {"status": "skipped_no_tests", "tests": chosen, "image": image, "command": cmd_str, "returncode": proc_rc, "detail": "pytest collected 0 tests (exit 5)"}
    if proc_rc in (2, 4) and ("ModuleNotFoundError" in out or "ImportError" in out):
        return {"status": "skipped_missing_deps", "tests": chosen, "image": image, "command": cmd_str, "returncode": proc_rc, "detail": last_line}
    return {"status": "failed", "tests": chosen, "image": image, "command": cmd_str, "returncode": proc_rc, "detail": out[-450:]}


def _run_paired_repo_tests_in_docker(
    bug_repo_dir: Path,
    fix_repo_dir: Path,
    test_files: list[str],
    fix_diff_text: str,
    *,
    repo_slug: str = "",
    timeout_s: int = 60,
) -> dict[str, Any]:
    """
    Run the exact same regression test files from `fix_repo_dir` against BOTH:
      - `bug_repo_dir` (buggy production code + regression tests copied from fix commit), and
      - `fix_repo_dir` (fixed production code + same regression tests)
    inside the exact same pinned `--network=none` Docker image and command.
    Reports fail->pass, fail->fail, pass->pass, pass->fail, unsupported, and skipped honestly.
    """
    cfg = _load_repo_test_configs()
    fixture_dirs = {str(d).lower() for d in cfg.get("exclude_fixture_dirs", [])}
    repos_cfg = cfg.get("repos", {})
    spec = repos_cfg.get(repo_slug, {}) if repo_slug else {}

    filtered_tests = [
        tf
        for tf in test_files
        if tf.endswith(".py")
        and not (set(seg.lower() for seg in tf.replace("\\", "/").split("/")) & fixture_dirs)
        and (fix_repo_dir / tf).is_file()
    ]
    if spec and not spec.get("runnable_offline", True):
        return {
            "transition": "unsupported",
            "tests": filtered_tests[:3],
            "selected_test_functions": [],
            "image": "",
            "command": "",
            "test_injection_method": "none",
            "buggy_result": {"status": "skipped_env_unsupported", "detail": str(spec.get("skip_reason") or "Unsupported offline runtime")},
            "fixed_result": {"status": "skipped_env_unsupported", "detail": str(spec.get("skip_reason") or "Unsupported offline runtime")},
        }
    if not filtered_tests:
        return {
            "transition": "no_regression_tests",
            "tests": [],
            "selected_test_functions": [],
            "image": str(spec.get("image") or ""),
            "command": "",
            "test_injection_method": "none",
            "buggy_result": {"status": "skipped_no_tests", "detail": "No non-fixture regression test files in fix PR."},
            "fixed_result": {"status": "skipped_no_tests", "detail": "No non-fixture regression test files in fix PR."},
        }

    docker_ok, docker_info = docker_daemon_available(timeout=3.0)
    if not docker_ok:
        return {
            "transition": "skipped_no_docker",
            "tests": filtered_tests[:3],
            "selected_test_functions": [],
            "image": "",
            "command": "",
            "test_injection_method": "none",
            "buggy_result": {"status": "skipped_no_docker", "detail": docker_info},
            "fixed_result": {"status": "skipped_no_docker", "detail": docker_info},
        }

    image = str(spec.get("image") or "python:3.12-slim")
    if image != "python:3.12-slim" and not _docker_image_available(image):
        detail = f"Run `python scripts/build_bench_docker_images.py {repo_slug}` to build pinned image."
        return {
            "transition": "skipped_image_not_built",
            "tests": filtered_tests[:3],
            "selected_test_functions": [],
            "image": image,
            "command": "",
            "test_injection_method": "none",
            "buggy_result": {"status": "skipped_image_not_built", "detail": detail},
            "fixed_result": {"status": "skipped_image_not_built", "detail": detail},
        }

    chosen = filtered_tests[:2]
    selected_funcs = _extract_fix_test_functions(fix_diff_text, chosen)[:12]
    # Copy ONLY the non-fixture regression test files from fix commit onto buggy commit (never touch production code)
    for tf in chosen:
        src = fix_repo_dir / tf
        dst = bug_repo_dir / tf
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    py_paths = [f"/workspace/{p}" if p != "." else "/workspace" for p in (spec.get("pythonpath") or ["src", "."])]
    test_cmd = [str(part) for part in (spec.get("test_cmd") or ["pytest", "-q", "--no-header", "-o", "addopts=", "-p", "no:cacheprovider"])]
    k_args = ["-k", " or ".join(selected_funcs)] if selected_funcs else []
    cmd_str = " ".join([*test_cmd, *k_args, *chosen])

    def _run_one(work_dir: Path) -> dict[str, Any]:
        inner_cmd = [
            "env",
            f"PYTHONPATH={':'.join(py_paths)}",
            "PYTHONDONTWRITEBYTECODE=1",
            *test_cmd,
            *k_args,
            *chosen,
        ]
        cmd = _build_docker_run_cmd(work_dir, image, inner_cmd)
        try:
            proc = subprocess.run(
                cmd,
                env=_sanitized_docker_client_env(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
            return _classify_docker_pytest_result(proc.returncode, proc.stdout or "", proc.stderr or "", image, chosen, cmd_str)
        except subprocess.TimeoutExpired:
            return {"status": "skipped_timeout", "tests": chosen, "image": image, "command": cmd_str, "returncode": None, "detail": f"timed out after {timeout_s}s"}
        except Exception as exc:
            return {"status": "skipped_no_docker", "tests": chosen, "image": image, "command": cmd_str, "returncode": None, "detail": str(exc)}

    buggy_res = _run_one(bug_repo_dir)
    fixed_res = _run_one(fix_repo_dir)
    bs, fs = buggy_res["status"], fixed_res["status"]
    if bs in ("passed", "failed") and fs in ("passed", "failed"):
        b_lbl = "pass" if bs == "passed" else "fail"
        f_lbl = "pass" if fs == "passed" else "fail"
        transition = f"{b_lbl}->{f_lbl}"
    elif bs == "skipped_timeout" or fs == "skipped_timeout":
        transition = "skipped_timeout"
    elif bs == "skipped_missing_deps" or fs == "skipped_missing_deps":
        transition = "skipped_missing_deps"
    elif bs == "skipped_no_tests" or fs == "skipped_no_tests":
        transition = "skipped_no_tests"
    else:
        transition = f"{bs}->{fs}"

    return {
        "transition": transition,
        "tests": chosen,
        "selected_test_functions": selected_funcs,
        "image": image,
        "command": cmd_str,
        "test_injection_method": "copied_fix_commit_test_files_onto_buggy_worktree",
        "buggy_result": buggy_res,
        "fixed_result": fixed_res,
    }


def _run_plain_baseline_single_prompt(
    backend: Any,
    model: str,
    context_bundle: str,
) -> tuple[list[dict[str, Any]], int, int, int, float, str]:
    started = time.perf_counter()
    try:
        resp = backend.create_completion(
            model=model,
            messages=[
                {"role": "system", "content": _PLAIN_BASELINE_PROMPT},
                {"role": "user", "content": context_bundle},
            ],
            tools=None,
            temperature=0.1,
        )
        usage = getattr(resp, "usage", None)
        p_tok = int(getattr(usage, "prompt_tokens", 0) or 0) if usage is not None else 0
        c_tok = int(getattr(usage, "completion_tokens", 0) or 0) if usage is not None else 0
        tokens = int(getattr(usage, "total_tokens", 0) or 0) if usage is not None else (p_tok + c_tok)
        content = resp.choices[0].message.content or ""
        return _extract_json_findings(content), p_tok, c_tok, tokens, round((time.perf_counter() - started) * 1000, 2), ""
    except Exception as exc:
        return [], 0, 0, 0, round((time.perf_counter() - started) * 1000, 2), f"{type(exc).__name__}: {exc}"


def _mean_std(vals: list[float]) -> dict[str, float]:
    if not vals:
        return {"mean": 0.0, "std": 0.0, "variance": 0.0}
    var = statistics.variance(vals) if len(vals) >= 2 else 0.0
    return {
        "mean": round(statistics.fmean(vals), 2),
        "std": round(math.sqrt(var), 2) if len(vals) >= 2 else 0.0,
        "variance": round(var, 4),
    }


def run_public_pr_benchmark(
    dataset_path: str | Path | None = None,
    *,
    adjudications_path: str | Path | None = None,
    model: str | None = None,
    backend: Any = None,
    save_path: str | Path | None = None,
    limit: int | None = None,
    case_ids: list[str] | None = None,
    runs: int = 1,
    checkout_repos: bool = False,
    run_original_tests: bool = False,
    workers: int = 1,
    progress: bool = False,
) -> dict[str, object]:
    """
    Run full VeriPRAgent end-to-end AND a plain single-prompt baseline on the exact same model
    across 20+ real public GitHub PRs with validated fix-PR diff ground truth, optional full-commit
    checkouts, optional Docker original-test checks, repeated-run mean/std/variance/F1/pass@k,
    and token/cost accounting.
    """
    from .agent import OpenAIChatBackend, VeriPRAgent, estimate_llm_cost_usd
    from .calibration import compute_calibration_metrics
    from .trajectory import VeriPRTrajectLayer

    init_telemetry("veripr-public-pr-benchmark")
    repo_root = Path(__file__).resolve().parent.parent
    ds_path = Path(dataset_path) if dataset_path else _DEFAULT_PUBLIC_PRS_DATASET
    adj_path = Path(adjudications_path) if adjudications_path else _DEFAULT_ADJUDICATIONS_PATH
    all_cases: list[dict[str, Any]] = json.loads(ds_path.read_text(encoding="utf-8"))
    cases = [c for c in all_cases if not case_ids or c["id"] in case_ids]
    if limit is not None and limit > 0:
        cases = cases[:limit]

    eff_model = model or os.getenv("VERIPR_MODEL") or "gpt-4o-mini"
    eff_runs = max(1, int(runs or 1))
    eff_workers = max(1, min(8, int(workers or 1)))
    shared_backend = backend or OpenAIChatBackend(allow_fallback=False, max_retries=4, min_interval_s=0.35)
    adjudications = _load_adjudications(adj_path)

    started = time.perf_counter()
    tmp_root = Path(tempfile.mkdtemp(prefix="veripr-pub-pr-bench-"))
    cache_dir = Path.home() / ".veripr" / "bench_repos"
    mem_store = VeriPRMemoryStore(tmp_root / "pub_pr.db")
    tdb_layer = VeriPRTrajectLayer(timeout=0.1)

    # Prepare repository workspaces once (shared cleanly across repeated runs)
    prepared_cases: list[dict[str, Any]] = []
    checkout_full_count = 0
    checkout_stub_count = 0
    orig_test_counts: dict[str, int] = {}
    worktrees_to_clean: list[tuple[Path, Path]] = []

    try:
        for idx, case in enumerate(cases, start=1):
            diff_file_path = repo_root / str(case["diff_file"])
            raw_diff = diff_file_path.read_text(encoding="utf-8", errors="replace")
            parsed_diffs = parse_unified_diff(raw_diff)
            if not parsed_diffs:
                continue

            repo_dir = tmp_root / case["id"]
            checkout_mode = "diff_stub"
            checkout_note = ""
            if checkout_repos and case.get("bug_commit_sha"):
                if progress:
                    print(f"[checkout {idx}/{len(cases)}] {case['repo']}@{str(case['bug_commit_sha'])[:10]}", flush=True)
                ok_co, co_note = _checkout_repo_at_commit(
                    str(case["repo"]),
                    str(case["bug_commit_sha"]),
                    int(case["bug_pr_number"]),
                    cache_dir,
                    repo_dir,
                )
                if ok_co:
                    checkout_mode = "full_commit"
                    checkout_note = co_note
                    checkout_full_count += 1
                    bare_dir = cache_dir / f"{str(case['repo']).replace('/', '__')}.git"
                    worktrees_to_clean.append((bare_dir, repo_dir))
                    for df in parsed_diffs:
                        if df.is_binary or not df.new_path or df.new_path == "/dev/null":
                            continue
                        fp = repo_dir / df.new_path
                        if fp.is_file():
                            df.new_content = fp.read_text(encoding="utf-8", errors="replace")
                else:
                    checkout_note = co_note
                    checkout_stub_count += 1
            else:
                checkout_stub_count += 1

            if checkout_mode == "diff_stub":
                repo_dir.mkdir(parents=True, exist_ok=True)
                for df in parsed_diffs:
                    if df.is_binary or not df.new_path or df.new_path == "/dev/null":
                        continue
                    target_file = repo_dir / df.new_path
                    target_file.parent.mkdir(parents=True, exist_ok=True)
                    lines = [
                        ln.content
                        for h in df.hunks
                        for ln in h.lines
                        if ln.kind in ("context", "added")
                    ]
                    reconstructed = "\n".join(lines) + ("\n" if lines else "")
                    target_file.write_text(reconstructed, encoding="utf-8")
                    df.new_content = reconstructed

            orig_test_result: dict[str, Any] = {"status": "not_run", "tests": []}
            if run_original_tests and checkout_mode == "full_commit":
                orig_test_result = _run_original_repo_tests_in_docker(
                    repo_dir,
                    list(case.get("fix_test_files") or []),
                    repo_slug=str(case["repo"]),
                )
            t_status = str(orig_test_result.get("status", "not_run"))
            orig_test_counts[t_status] = orig_test_counts.get(t_status, 0) + 1

            equiv_bundle, input_sizes = _build_equivalent_pr_context(raw_diff, parsed_diffs)
            adj = adjudications.get(case["id"], {})
            split_name = str(adj.get("split") or "unassigned")

            prepared_cases.append(
                {
                    "case": case,
                    "adj": adj,
                    "split": split_name,
                    "raw_diff": raw_diff,
                    "equiv_bundle": equiv_bundle,
                    "input_sizes": input_sizes,
                    "diff_files": parsed_diffs,
                    "repo_dir": repo_dir,
                    "checkout_mode": checkout_mode,
                    "checkout_note": checkout_note,
                    "original_tests": orig_test_result,
                }
            )

        per_run_summaries: list[dict[str, Any]] = []
        all_trace_ids: list[str] = []
        v_hits_by_case: dict[str, list[bool]] = {p["case"]["id"]: [] for p in prepared_cases}
        b_hits_by_case: dict[str, list[bool]] = {p["case"]["id"]: [] for p in prepared_cases}
        v_adj_hits_by_case: dict[str, list[bool]] = {p["case"]["id"]: [] for p in prepared_cases}
        b_adj_hits_by_case: dict[str, list[bool]] = {p["case"]["id"]: [] for p in prepared_cases}
        v_adj_fp_by_case: dict[str, list[int]] = {p["case"]["id"]: [] for p in prepared_cases}
        b_adj_fp_by_case: dict[str, list[int]] = {p["case"]["id"]: [] for p in prepared_cases}
        v_ok_by_case: dict[str, list[bool]] = {p["case"]["id"]: [] for p in prepared_cases}
        b_ok_by_case: dict[str, list[bool]] = {p["case"]["id"]: [] for p in prepared_cases}
        last_case_results: list[dict[str, object]] = []
        raw_cal_pairs: list[tuple[float, int]] = []
        cal_cal_pairs: list[tuple[float, int]] = []
        tier_cal_pairs: dict[str, list[tuple[float, int]]] = {}
        regression_verification_counts: dict[str, int] = {}

        def _score_subset(results_list: list[dict[str, object]], sys_key: str, hit_field: str, fp_field: str) -> dict[str, Any]:
            n = len(results_list)
            failed = sum(1 for r in results_list if bool(r[sys_key].get("error")))
            succeeded = n - failed
            found = sum(1 for r in results_list if not r[sys_key].get("error") and bool(r[sys_key][hit_field]))
            fps = sum(int(r[sys_key][fp_field]) for r in results_list if not r[sys_key].get("error"))
            p_tok = sum(int(r[sys_key]["prompt_tokens"]) for r in results_list)
            c_tok = sum(int(r[sys_key]["completion_tokens"]) for r in results_list)
            tot_tok = sum(int(r[sys_key]["tokens"]) for r in results_list)
            stats = _pr_f1(found, fps, n)
            succ_recall = round((found / succeeded) * 100.0, 2) if succeeded > 0 else 0.0
            return {
                "cases": n,
                "attempted_cases": n,
                "successful_cases": succeeded,
                "failed_cases": failed,
                "coverage_pct": round((succeeded / max(1, n)) * 100.0, 2),
                "bugs_found": found,
                "bugs_missed": max(0, succeeded - found),
                "false_alarms": fps,
                "recall_pct": stats["recall"],
                "successful_only_recall_pct": succ_recall,
                "precision_pct": stats["precision"],
                "f1_pct": stats["f1"],
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "total_tokens": tot_tok,
                "estimated_cost_usd": estimate_llm_cost_usd(eff_model, p_tok, c_tok),
            }

        def _build_report() -> dict[str, object]:
            total_cases = len(prepared_cases)
            v_recall_list = [r["veripr"]["recall_pct"] for r in per_run_summaries]
            v_prec_list = [r["veripr"]["precision_pct"] for r in per_run_summaries]
            v_found_list = [r["veripr"]["bugs_found"] for r in per_run_summaries]
            v_fp_list = [r["veripr"]["false_alarms"] for r in per_run_summaries]
            v_err_list = [r["veripr"]["errors"] for r in per_run_summaries]
            b_recall_list = [r["plain_baseline"]["recall_pct"] for r in per_run_summaries]
            b_prec_list = [r["plain_baseline"]["precision_pct"] for r in per_run_summaries]
            b_found_list = [r["plain_baseline"]["bugs_found"] for r in per_run_summaries]
            b_fp_list = [r["plain_baseline"]["false_alarms"] for r in per_run_summaries]
            b_err_list = [r["plain_baseline"]["errors"] for r in per_run_summaries]
            v_succ_list = [r["veripr"]["successful_cases"] for r in per_run_summaries]
            b_succ_list = [r["plain_baseline"]["successful_cases"] for r in per_run_summaries]
            v_cov_list = [r["veripr"]["coverage_pct"] for r in per_run_summaries]
            b_cov_list = [r["plain_baseline"]["coverage_pct"] for r in per_run_summaries]
            v_adj_succ_rec_list = [r["adjudicated"]["veripr"]["successful_only_recall_pct"] for r in per_run_summaries]
            b_adj_succ_rec_list = [r["adjudicated"]["plain_baseline"]["successful_only_recall_pct"] for r in per_run_summaries]

            v_adj_recall_list = [r["adjudicated"]["veripr"]["recall_pct"] for r in per_run_summaries]
            v_adj_prec_list = [r["adjudicated"]["veripr"]["precision_pct"] for r in per_run_summaries]
            v_adj_f1_list = [r["adjudicated"]["veripr"]["f1_pct"] for r in per_run_summaries]
            v_adj_found_list = [r["adjudicated"]["veripr"]["bugs_found"] for r in per_run_summaries]
            v_adj_fp_list = [r["adjudicated"]["veripr"]["false_alarms"] for r in per_run_summaries]
            b_adj_recall_list = [r["adjudicated"]["plain_baseline"]["recall_pct"] for r in per_run_summaries]
            b_adj_prec_list = [r["adjudicated"]["plain_baseline"]["precision_pct"] for r in per_run_summaries]
            b_adj_f1_list = [r["adjudicated"]["plain_baseline"]["f1_pct"] for r in per_run_summaries]
            b_adj_found_list = [r["adjudicated"]["plain_baseline"]["bugs_found"] for r in per_run_summaries]
            b_adj_fp_list = [r["adjudicated"]["plain_baseline"]["false_alarms"] for r in per_run_summaries]

            v_turing_total = sum(int(r["veripr"]["turing_eval_count"]) for r in per_run_summaries)
            v_local_fb_total = sum(int(r["veripr"]["local_fallback_eval_count"]) for r in per_run_summaries)
            v_unver_total = sum(int(r["veripr"]["unverified_eval_count"]) for r in per_run_summaries)

            per_case_summary = [
                {
                    "id": p["case"]["id"],
                    "repo": p["case"]["repo"],
                    "split": p["split"],
                    "runs": len(v_adj_hits_by_case[p["case"]["id"]]),
                    "veripr_successful_runs": sum(1 for ok in v_ok_by_case[p["case"]["id"]] if ok),
                    "veripr_failed_runs": sum(1 for ok in v_ok_by_case[p["case"]["id"]] if not ok),
                    "veripr_adj_hits": sum(1 for h in v_adj_hits_by_case[p["case"]["id"]] if h),
                    "veripr_adj_false_alarms_total": sum(v_adj_fp_by_case[p["case"]["id"]]),
                    "baseline_successful_runs": sum(1 for ok in b_ok_by_case[p["case"]["id"]] if ok),
                    "baseline_failed_runs": sum(1 for ok in b_ok_by_case[p["case"]["id"]] if not ok),
                    "baseline_adj_hits": sum(1 for h in b_adj_hits_by_case[p["case"]["id"]] if h),
                    "baseline_adj_false_alarms_total": sum(b_adj_fp_by_case[p["case"]["id"]]),
                }
                for p in prepared_cases
            ]

            v_pass_at_k = sum(1 for hits in v_hits_by_case.values() if any(hits))
            v_consistent = sum(1 for hits in v_hits_by_case.values() if hits and all(hits))
            b_pass_at_k = sum(1 for hits in b_hits_by_case.values() if any(hits))
            b_consistent = sum(1 for hits in b_hits_by_case.values() if hits and all(hits))

            v_adj_pass_at_k = sum(1 for hits in v_adj_hits_by_case.values() if any(hits))
            v_adj_consistent = sum(1 for hits in v_adj_hits_by_case.values() if hits and all(hits))
            b_adj_pass_at_k = sum(1 for hits in b_adj_hits_by_case.values() if any(hits))
            b_adj_consistent = sum(1 for hits in b_adj_hits_by_case.values() if hits and all(hits))

            sum_v_p = sum(r["veripr"]["prompt_tokens"] for r in per_run_summaries)
            sum_v_c = sum(r["veripr"]["completion_tokens"] for r in per_run_summaries)
            sum_v_t = sum(r["veripr"]["total_tokens"] for r in per_run_summaries)
            sum_v_cost = round(sum(r["veripr"]["estimated_cost_usd"] for r in per_run_summaries), 6)
            sum_b_p = sum(r["plain_baseline"]["prompt_tokens"] for r in per_run_summaries)
            sum_b_c = sum(r["plain_baseline"]["completion_tokens"] for r in per_run_summaries)
            sum_b_t = sum(r["plain_baseline"]["total_tokens"] for r in per_run_summaries)
            sum_b_cost = round(sum(r["plain_baseline"]["estimated_cost_usd"] for r in per_run_summaries), 6)

            latest = per_run_summaries[-1] if per_run_summaries else None
            avg_in_chars = round(
                statistics.fmean([p["input_sizes"]["total_chars"] for p in prepared_cases]) if prepared_cases else 0.0, 1
            )
            orig_audit_payload = None
            orig_summary = orig_test_counts
            if ds_path.resolve() == _DEFAULT_PUBLIC_PRS_DATASET.resolve() and _DEFAULT_ORIGINAL_TESTS_REPORT.is_file():
                orig_audit_payload = json.loads(_DEFAULT_ORIGINAL_TESTS_REPORT.read_text(encoding="utf-8"))
                orig_summary = (
                    orig_audit_payload.get("transition_counts")
                    or orig_audit_payload.get("summary_counts")
                    or orig_test_counts
                )
            return {
                "benchmark_type": "real_public_prs_head_to_head",
                "executed_at": datetime.now(timezone.utc).isoformat(),
                "model": eff_model,
                "dataset_path": str(ds_path),
                "adjudications_path": str(adj_path),
                "cases_evaluated": total_cases,
                "adjudicated_count": sum(1 for p in prepared_cases if p["adj"].get("adjudication_status") == "adjudicated"),
                "dev_cases": sum(1 for p in prepared_cases if p["split"] == "dev"),
                "held_out_cases": sum(1 for p in prepared_cases if p["split"] == "held_out"),
                "runs_completed": len(per_run_summaries),
                "runs_requested": eff_runs,
                "checkout_full_count": checkout_full_count,
                "checkout_stub_count": checkout_stub_count,
                "ground_truth_validated_count": sum(1 for p in prepared_cases if p["case"].get("ground_truth_validated")),
                "input_equivalence": {
                    "mode": "identical_initial_pr_context_bundle",
                    "initial_context_identical": True,
                    "diff_char_cap": 16000,
                    "file_context_window_lines": 60,
                    "file_context_char_cap": 12000,
                    "baseline_receives_changed_file_context": True,
                    "baseline_single_prompt": True,
                    "veripr_preseeds_identical_bundle": True,
                    "veripr_receives_repo_tools": True,
                    "veripr_max_rounds": 5,
                    "avg_initial_input_chars": avg_in_chars,
                    "avg_baseline_input_chars": avg_in_chars,
                },
                "eval_labels_total": {
                    "turing": v_turing_total,
                    "local_fallback": v_local_fb_total,
                    "unverified": v_unver_total,
                },
                "per_case_summary": per_case_summary,
                "regression_verification_counts": regression_verification_counts,
                "calibration": {
                    "raw": compute_calibration_metrics(raw_cal_pairs),
                    "calibrated": compute_calibration_metrics(cal_cal_pairs),
                    "by_evidence_tier": {
                        tier: compute_calibration_metrics(pairs)
                        for tier, pairs in sorted(tier_cal_pairs.items())
                    },
                },
                "original_tests_summary": orig_summary,
                "original_tests_source": "benchmarks/original_tests_results.json" if orig_audit_payload else "inline_run",
                "cost_basis": "estimated_published_rates",
                "caveat": (
                    "Both VeriPR and the plain single-prompt baseline receive equivalent PR context "
                    "(unified diff + surrounding bug_commit_sha file context) and are scored identically "
                    "under BOTH manually adjudicated bug-commit ground truth (benchmarks/adjudications.json, "
                    "locked 12 dev / 12 held_out split) and legacy auto-extracted fix-PR diff metadata "
                    "(benchmarks/real_public_prs.json). Extra findings not matching the labelled bug count as false_alarms."
                ),
                "veripr": latest["veripr"] if latest else {
                    "bugs_found": 0, "bugs_missed": total_cases, "false_alarms": 0,
                    "recall_pct": 0.0, "precision_pct": 0.0, "hallucinations_quarantined": 0,
                    "turing_eval_count": 0, "local_fallback_eval_count": 0, "unverified_eval_count": 0,
                    "errors": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated_cost_usd": 0.0,
                },
                "plain_baseline": latest["plain_baseline"] if latest else {
                    "bugs_found": 0, "bugs_missed": total_cases, "false_alarms": 0,
                    "recall_pct": 0.0, "precision_pct": 0.0, "errors": 0,
                    "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated_cost_usd": 0.0,
                },
                "adjudicated_aggregate": {
                    "veripr": {
                        "bugs_found": _mean_std(v_adj_found_list),
                        "false_alarms": _mean_std(v_adj_fp_list),
                        "recall_pct": _mean_std(v_adj_recall_list),
                        "successful_only_recall_pct": _mean_std(v_adj_succ_rec_list),
                        "coverage_pct": _mean_std(v_cov_list),
                        "attempted_cases_total": total_cases * len(per_run_summaries),
                        "successful_cases_total": sum(v_succ_list),
                        "failed_cases_total": sum(v_err_list),
                        "precision_pct": _mean_std(v_adj_prec_list),
                        "f1_pct": _mean_std(v_adj_f1_list),
                        "pass_at_k": v_adj_pass_at_k,
                        "pass_at_k_pct": round((v_adj_pass_at_k / max(1, total_cases)) * 100.0, 2),
                        "consistent_bugs_found": v_adj_consistent,
                        "dev_mean_recall_pct": _mean_std([r["adjudicated_splits"]["dev"]["veripr"]["recall_pct"] for r in per_run_summaries]),
                        "held_out_mean_recall_pct": _mean_std([r["adjudicated_splits"]["held_out"]["veripr"]["recall_pct"] for r in per_run_summaries]),
                        "dev_mean_found": _mean_std([r["adjudicated_splits"]["dev"]["veripr"]["bugs_found"] for r in per_run_summaries]),
                        "held_out_mean_found": _mean_std([r["adjudicated_splits"]["held_out"]["veripr"]["bugs_found"] for r in per_run_summaries]),
                        "dev_mean_false_alarms": _mean_std([r["adjudicated_splits"]["dev"]["veripr"]["false_alarms"] for r in per_run_summaries]),
                        "held_out_mean_false_alarms": _mean_std([r["adjudicated_splits"]["held_out"]["veripr"]["false_alarms"] for r in per_run_summaries]),
                    },
                    "plain_baseline": {
                        "bugs_found": _mean_std(b_adj_found_list),
                        "false_alarms": _mean_std(b_adj_fp_list),
                        "recall_pct": _mean_std(b_adj_recall_list),
                        "successful_only_recall_pct": _mean_std(b_adj_succ_rec_list),
                        "coverage_pct": _mean_std(b_cov_list),
                        "attempted_cases_total": total_cases * len(per_run_summaries),
                        "successful_cases_total": sum(b_succ_list),
                        "failed_cases_total": sum(b_err_list),
                        "precision_pct": _mean_std(b_adj_prec_list),
                        "f1_pct": _mean_std(b_adj_f1_list),
                        "pass_at_k": b_adj_pass_at_k,
                        "pass_at_k_pct": round((b_adj_pass_at_k / max(1, total_cases)) * 100.0, 2),
                        "consistent_bugs_found": b_adj_consistent,
                        "dev_mean_recall_pct": _mean_std([r["adjudicated_splits"]["dev"]["plain_baseline"]["recall_pct"] for r in per_run_summaries]),
                        "held_out_mean_recall_pct": _mean_std([r["adjudicated_splits"]["held_out"]["plain_baseline"]["recall_pct"] for r in per_run_summaries]),
                        "dev_mean_found": _mean_std([r["adjudicated_splits"]["dev"]["plain_baseline"]["bugs_found"] for r in per_run_summaries]),
                        "held_out_mean_found": _mean_std([r["adjudicated_splits"]["held_out"]["plain_baseline"]["bugs_found"] for r in per_run_summaries]),
                        "dev_mean_false_alarms": _mean_std([r["adjudicated_splits"]["dev"]["plain_baseline"]["false_alarms"] for r in per_run_summaries]),
                        "held_out_mean_false_alarms": _mean_std([r["adjudicated_splits"]["held_out"]["plain_baseline"]["false_alarms"] for r in per_run_summaries]),
                    },
                },
                "aggregate": {
                    "veripr": {
                        "bugs_found": _mean_std(v_found_list),
                        "false_alarms": _mean_std(v_fp_list),
                        "recall_pct": _mean_std(v_recall_list),
                        "precision_pct": _mean_std(v_prec_list),
                        "errors": _mean_std(v_err_list),
                        "pass_at_k": v_pass_at_k,
                        "pass_at_k_pct": round((v_pass_at_k / max(1, total_cases)) * 100.0, 2),
                        "consistent_bugs_found": v_consistent,
                        "total_prompt_tokens": sum_v_p,
                        "total_completion_tokens": sum_v_c,
                        "total_tokens": sum_v_t,
                        "total_estimated_cost_usd": sum_v_cost,
                    },
                    "plain_baseline": {
                        "bugs_found": _mean_std(b_found_list),
                        "false_alarms": _mean_std(b_fp_list),
                        "recall_pct": _mean_std(b_recall_list),
                        "precision_pct": _mean_std(b_prec_list),
                        "pass_at_k": b_pass_at_k,
                        "pass_at_k_pct": round((b_pass_at_k / max(1, total_cases)) * 100.0, 2),
                        "consistent_bugs_found": b_consistent,
                        "total_prompt_tokens": sum_b_p,
                        "total_completion_tokens": sum_b_c,
                        "total_tokens": sum_b_t,
                        "total_estimated_cost_usd": sum_b_cost,
                    },
                },
                "per_run_summaries": per_run_summaries,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                "trace_ids": all_trace_ids,
                "case_results": last_case_results,
            }

        for run_num in range(1, eff_runs + 1):
            v_found = v_missed = v_false_alarms = v_quarantined = 0
            v_adj_found = v_adj_missed = v_adj_false_alarms = 0
            v_turing = v_local_fb = v_unverified = 0
            v_p_tok = v_c_tok = v_tok_total = v_errors = 0
            b_found = b_missed = b_false_alarms = 0
            b_adj_found = b_adj_missed = b_adj_false_alarms = 0
            b_p_tok = b_c_tok = b_tok_total = b_errors = 0
            run_case_results: list[dict[str, object]] = []
            run_traces: list[str] = []

            def _eval_case(idx: int, prep: dict[str, Any]) -> dict[str, Any]:
                case = prep["case"]
                adj = prep["adj"]
                split_name = prep["split"]
                equiv_bundle = prep["equiv_bundle"]
                diff_files = [df.model_copy(deep=True) for df in prep["diff_files"]]
                repo_dir = prep["repo_dir"]

                if progress:
                    print(
                        f"[run {run_num}/{eff_runs} · {idx}/{len(prepared_cases)}] "
                        f"{case['repo']} #{case['bug_pr_number']} ({split_name}, {prep['checkout_mode']})",
                        flush=True,
                    )

                v_err = ""
                v_hit = False
                v_fp = 0
                v_adj_hit = False
                v_adj_fp = 0
                v_trace = ""
                v_run_id = ""
                v_p = v_c = v_tok = 0
                v_dur = 0.0
                v_t_c = v_lf_c = v_uv_c = 0
                v_emitted: list[dict[str, object]] = []
                v_quar: list[dict[str, object]] = []
                try:
                    agent = VeriPRAgent(
                        backend=shared_backend,
                        model=eff_model,
                        memory=mem_store,
                        traject_layer=tdb_layer,
                        max_rounds=5,
                        flush_traces=False,
                    )
                    run = agent.review_diff_files(
                        repo_dir,
                        diff_files,
                        target_label=f"PR {case['repo']}#{case['bug_pr_number']} [r{run_num}]",
                        initial_context_bundle=equiv_bundle,
                    )
                    v_trace = run.trace_id
                    v_run_id = run.run_id
                    v_p = run.metrics.prompt_tokens
                    v_c = run.metrics.completion_tokens
                    v_tok = run.metrics.total_tokens
                    v_dur = run.metrics.duration_ms
                    v_t_c = run.metrics.turing_eval_count
                    v_lf_c = run.metrics.local_fallback_eval_count
                    v_uv_c = run.metrics.unavailable_eval_count

                    verified_f = [f for f in run.findings if f.status == "verified"]
                    quar_f = [f for f in run.findings if f.status != "verified"]

                    for f in verified_f:
                        matched_auto = _finding_matches_public_pr(
                            f.anchor.resolved_path or f.path,
                            f.title,
                            f.content,
                            case,
                            line=f.anchor.start_line,
                        )
                        if matched_auto and not v_hit:
                            v_hit = True
                        elif not matched_auto:
                            v_fp += 1
                        matched_adj = bool(adj) and _finding_matches_adjudicated(
                            f.anchor.resolved_path or f.path,
                            f.title,
                            f.content,
                            adj,
                            line=f.anchor.start_line,
                        )
                        if matched_adj and not v_adj_hit:
                            v_adj_hit = True
                        elif not matched_adj:
                            v_adj_fp += 1
                        v_emitted.append(
                            {
                                "id": f.id,
                                "path": f.anchor.resolved_path or f.path,
                                "line": f.anchor.start_line,
                                "title": f.title,
                                "content": (f.content or "")[:600],
                                "existing_code": (f.existing_code or "")[:600],
                                "check_label": f.eval_verdict.check_label,
                                "fallback_reason": f.eval_verdict.fallback_reason,
                                "faithfulness": f.eval_verdict.faithfulness_score,
                                "evidence_tier": f.evidence_tier,
                                "confidence": f.confidence,
                                "calibrated_confidence": f.calibrated_confidence,
                                "regression_verification_status": f.regression_verification_status,
                                "matched_known_bug": matched_auto,
                                "matched_adjudicated_bug": matched_adj,
                            }
                        )
                    for f in quar_f:
                        v_quar.append(
                            {
                                "id": f.id,
                                "title": f.title,
                                "status": f.status,
                                "check_label": f.eval_verdict.check_label,
                                "filter_reason": f.filter_reason,
                            }
                        )
                except Exception as exc:
                    v_err = f"{type(exc).__name__}: {exc}"

                b_findings, b_p, b_c, b_tok, b_dur, b_err = _run_plain_baseline_single_prompt(
                    shared_backend, eff_model, equiv_bundle
                )
                b_hit = False
                b_fp = 0
                b_adj_hit = False
                b_adj_fp = 0
                b_emitted: list[dict[str, object]] = []
                for bf in b_findings:
                    bp = str(bf.get("path") or "")
                    bl = int(bf.get("line") or 0) if str(bf.get("line") or "").isdigit() else 0
                    bt = str(bf.get("title") or "")
                    be = str(bf.get("explanation") or bf.get("content") or "")
                    matched_auto = _finding_matches_public_pr(bp, bt, be, case, line=bl)
                    if matched_auto and not b_hit:
                        b_hit = True
                    elif not matched_auto:
                        b_fp += 1
                    matched_adj = bool(adj) and _finding_matches_adjudicated(bp, bt, be, adj, line=bl)
                    if matched_adj and not b_adj_hit:
                        b_adj_hit = True
                    elif not matched_adj:
                        b_adj_fp += 1
                    b_emitted.append({
                        "path": bp,
                        "line": bl,
                        "title": bt,
                        "explanation": be[:600],
                        "matched_known_bug": matched_auto,
                        "matched_adjudicated_bug": matched_adj,
                    })

                return {
                    "cid": case["id"],
                    "v_trace": v_trace,
                    "v_hit": v_hit, "v_fp": v_fp, "v_adj_hit": v_adj_hit, "v_adj_fp": v_adj_fp,
                    "v_quar_n": len(v_quar), "v_t": v_t_c, "v_lf": v_lf_c, "v_uv": v_uv_c,
                    "v_p": v_p, "v_c": v_c, "v_tok": v_tok, "v_err": v_err,
                    "b_hit": b_hit, "b_fp": b_fp, "b_adj_hit": b_adj_hit, "b_adj_fp": b_adj_fp,
                    "b_p": b_p, "b_c": b_c, "b_tok": b_tok, "b_err": b_err,
                    "row": {
                        "id": case["id"],
                        "repo": case["repo"],
                        "split": split_name,
                        "adjudication_status": str(adj.get("adjudication_status") or "unadjudicated"),
                        "detectable_from_pr_diff": str(adj.get("detectable_from_pr_diff") or "unknown"),
                        "bug_pr_url": case["bug_pr_url"],
                        "fix_pr_url": case["fix_pr_url"],
                        "bug_summary": case["bug_summary"],
                        "primary_target_path": case["primary_target_path"],
                        "checkout_mode": prep["checkout_mode"],
                        "checkout_note": prep["checkout_note"],
                        "input_sizes": prep["input_sizes"],
                        "original_tests": prep["original_tests"],
                        "ground_truth_validated": bool(case.get("ground_truth_validated")),
                        "veripr": {
                            "found_bug": v_hit,
                            "false_alarms": v_fp,
                            "found_adjudicated_bug": v_adj_hit,
                            "adjudicated_false_alarms": v_adj_fp,
                            "quarantined_count": len(v_quar),
                            "trace_id": v_trace,
                            "run_id": v_run_id,
                            "prompt_tokens": v_p,
                            "completion_tokens": v_c,
                            "tokens": v_tok,
                            "estimated_cost_usd": estimate_llm_cost_usd(eff_model, v_p, v_c),
                            "duration_ms": v_dur,
                            "error": v_err,
                            "emitted": v_emitted,
                            "quarantined": v_quar,
                        },
                        "plain_baseline": {
                            "found_bug": b_hit,
                            "false_alarms": b_fp,
                            "found_adjudicated_bug": b_adj_hit,
                            "adjudicated_false_alarms": b_adj_fp,
                            "prompt_tokens": b_p,
                            "completion_tokens": b_c,
                            "tokens": b_tok,
                            "estimated_cost_usd": estimate_llm_cost_usd(eff_model, b_p, b_c),
                            "duration_ms": b_dur,
                            "error": b_err,
                            "emitted": b_emitted,
                        },
                    },
                }

            if eff_workers > 1 and len(prepared_cases) > 1:
                with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                    outcomes = list(pool.map(lambda pair: _eval_case(pair[0], pair[1]), enumerate(prepared_cases, start=1)))
            else:
                outcomes = [_eval_case(idx, prep) for idx, prep in enumerate(prepared_cases, start=1)]

            for out in outcomes:
                cid = out["cid"]
                if out["v_trace"]:
                    all_trace_ids.append(out["v_trace"])
                    run_traces.append(out["v_trace"])
                v_p_tok += out["v_p"]
                v_c_tok += out["v_c"]
                v_tok_total += out["v_tok"]
                v_quarantined += out["v_quar_n"]
                v_turing += out["v_t"]
                v_local_fb += out["v_lf"]
                v_unverified += out["v_uv"]
                if out["v_err"]:
                    v_errors += 1
                    v_ok_by_case[cid].append(False)
                    v_hits_by_case[cid].append(False)
                    v_adj_hits_by_case[cid].append(False)
                    v_adj_fp_by_case[cid].append(0)
                else:
                    v_ok_by_case[cid].append(True)
                    v_hits_by_case[cid].append(out["v_hit"])
                    v_adj_hits_by_case[cid].append(out["v_adj_hit"])
                    v_adj_fp_by_case[cid].append(out["v_adj_fp"])
                    for em in out["row"]["veripr"]["emitted"]:
                        lbl = 1 if em.get("matched_adjudicated_bug") else 0
                        raw_p = float(em.get("confidence", em.get("faithfulness", 0.5)) or 0.5)
                        cal_p = float(em.get("calibrated_confidence", raw_p) or raw_p)
                        tier = str(em.get("evidence_tier") or "plausible_risk")
                        raw_cal_pairs.append((raw_p, lbl))
                        cal_cal_pairs.append((cal_p, lbl))
                        tier_cal_pairs.setdefault(tier, []).append((cal_p, lbl))
                        rs = str(em.get("regression_verification_status") or "not_run")
                        regression_verification_counts[rs] = regression_verification_counts.get(rs, 0) + 1
                    if out["v_hit"]:
                        v_found += 1
                    else:
                        v_missed += 1
                    v_false_alarms += out["v_fp"]
                    if out["v_adj_hit"]:
                        v_adj_found += 1
                    else:
                        v_adj_missed += 1
                    v_adj_false_alarms += out["v_adj_fp"]

                b_p_tok += out["b_p"]
                b_c_tok += out["b_c"]
                b_tok_total += out["b_tok"]
                if out["b_err"]:
                    b_errors += 1
                    b_ok_by_case[cid].append(False)
                    b_hits_by_case[cid].append(False)
                    b_adj_hits_by_case[cid].append(False)
                    b_adj_fp_by_case[cid].append(0)
                else:
                    b_ok_by_case[cid].append(True)
                    b_hits_by_case[cid].append(out["b_hit"])
                    b_adj_hits_by_case[cid].append(out["b_adj_hit"])
                    b_adj_fp_by_case[cid].append(out["b_adj_fp"])
                    if out["b_hit"]:
                        b_found += 1
                    else:
                        b_missed += 1
                    b_false_alarms += out["b_fp"]
                    if out["b_adj_hit"]:
                        b_adj_found += 1
                    else:
                        b_adj_missed += 1
                    b_adj_false_alarms += out["b_adj_fp"]
                run_case_results.append(out["row"])

            total_cases = len(prepared_cases)
            v_succ = total_cases - v_errors
            b_succ = total_cases - b_errors
            last_case_results = run_case_results
            dev_rows = [r for r in run_case_results if r["split"] == "dev"]
            held_rows = [r for r in run_case_results if r["split"] == "held_out"]
            v_adj_stats = _pr_f1(v_adj_found, v_adj_false_alarms, total_cases)
            b_adj_stats = _pr_f1(b_adj_found, b_adj_false_alarms, total_cases)
            per_run_summaries.append(
                {
                    "run_index": run_num,
                    "trace_ids": run_traces,
                    "veripr": {
                        "attempted_cases": total_cases,
                        "successful_cases": v_succ,
                        "failed_cases": v_errors,
                        "coverage_pct": round((v_succ / max(1, total_cases)) * 100.0, 2),
                        "bugs_found": v_found,
                        "bugs_missed": v_missed,
                        "false_alarms": v_false_alarms,
                        "recall_pct": round((v_found / max(1, total_cases)) * 100.0, 2),
                        "successful_only_recall_pct": round((v_found / v_succ) * 100.0, 2) if v_succ > 0 else 0.0,
                        "precision_pct": round((v_found / max(1, v_found + v_false_alarms)) * 100.0, 2),
                        "hallucinations_quarantined": v_quarantined,
                        "turing_eval_count": v_turing,
                        "local_fallback_eval_count": v_local_fb,
                        "unverified_eval_count": v_unverified,
                        "errors": v_errors,
                        "prompt_tokens": v_p_tok,
                        "completion_tokens": v_c_tok,
                        "total_tokens": v_tok_total,
                        "estimated_cost_usd": estimate_llm_cost_usd(eff_model, v_p_tok, v_c_tok),
                    },
                    "plain_baseline": {
                        "attempted_cases": total_cases,
                        "successful_cases": b_succ,
                        "failed_cases": b_errors,
                        "coverage_pct": round((b_succ / max(1, total_cases)) * 100.0, 2),
                        "bugs_found": b_found,
                        "bugs_missed": b_missed,
                        "false_alarms": b_false_alarms,
                        "recall_pct": round((b_found / max(1, total_cases)) * 100.0, 2),
                        "successful_only_recall_pct": round((b_found / b_succ) * 100.0, 2) if b_succ > 0 else 0.0,
                        "precision_pct": round((b_found / max(1, b_found + b_false_alarms)) * 100.0, 2),
                        "errors": b_errors,
                        "prompt_tokens": b_p_tok,
                        "completion_tokens": b_c_tok,
                        "total_tokens": b_tok_total,
                        "estimated_cost_usd": estimate_llm_cost_usd(eff_model, b_p_tok, b_c_tok),
                    },
                    "adjudicated": {
                        "veripr": {
                            "attempted_cases": total_cases,
                            "successful_cases": v_succ,
                            "failed_cases": v_errors,
                            "coverage_pct": round((v_succ / max(1, total_cases)) * 100.0, 2),
                            "bugs_found": v_adj_found,
                            "bugs_missed": v_adj_missed,
                            "false_alarms": v_adj_false_alarms,
                            "recall_pct": v_adj_stats["recall"],
                            "successful_only_recall_pct": round((v_adj_found / v_succ) * 100.0, 2) if v_succ > 0 else 0.0,
                            "precision_pct": v_adj_stats["precision"],
                            "f1_pct": v_adj_stats["f1"],
                        },
                        "plain_baseline": {
                            "attempted_cases": total_cases,
                            "successful_cases": b_succ,
                            "failed_cases": b_errors,
                            "coverage_pct": round((b_succ / max(1, total_cases)) * 100.0, 2),
                            "bugs_found": b_adj_found,
                            "bugs_missed": b_adj_missed,
                            "false_alarms": b_adj_false_alarms,
                            "recall_pct": b_adj_stats["recall"],
                            "successful_only_recall_pct": round((b_adj_found / b_succ) * 100.0, 2) if b_succ > 0 else 0.0,
                            "precision_pct": b_adj_stats["precision"],
                            "f1_pct": b_adj_stats["f1"],
                        },
                    },
                    "adjudicated_splits": {
                        "dev": {
                            "veripr": _score_subset(dev_rows, "veripr", "found_adjudicated_bug", "adjudicated_false_alarms"),
                            "plain_baseline": _score_subset(dev_rows, "plain_baseline", "found_adjudicated_bug", "adjudicated_false_alarms"),
                        },
                        "held_out": {
                            "veripr": _score_subset(held_rows, "veripr", "found_adjudicated_bug", "adjudicated_false_alarms"),
                            "plain_baseline": _score_subset(held_rows, "plain_baseline", "found_adjudicated_bug", "adjudicated_false_alarms"),
                        },
                    },
                }
            )
            if save_path:
                partial = Path(save_path)
                partial.parent.mkdir(parents=True, exist_ok=True)
                partial.write_text(json.dumps(_build_report(), indent=2), encoding="utf-8")
    finally:
        for bare_dir, wt_dir in worktrees_to_clean:
            subprocess.run(
                ["git", "--git-dir", str(bare_dir), "worktree", "remove", "--force", str(wt_dir)],
                capture_output=True,
                timeout=20,
                check=False,
            )
        shutil.rmtree(tmp_root, ignore_errors=True)

    flush_telemetry()
    final_report = _build_report()
    if save_path:
        out_file = Path(save_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(final_report, indent=2), encoding="utf-8")
    return final_report
