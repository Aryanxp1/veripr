from __future__ import annotations

import json
from pathlib import Path

from .anchor import anchor_or_relocate
from .diff_parser import parse_unified_diff
from .evaluation import evaluate_finding
from .models import Finding
from .rules import TeamRuleEngine
from .telemetry import flush_telemetry, init_telemetry, trace_span
from .tools import ObservationLedger

_DEFAULT_DATASET = Path(__file__).resolve().parent.parent / "benchmarks" / "pr_eval_dataset.json"


def run_benchmark(dataset_path: str | Path | None = None) -> dict[str, object]:
    """Run the reproducible hallucination & faithfulness benchmark suite."""
    init_telemetry("veripr-eval-benchmark")
    path = Path(dataset_path) if dataset_path else _DEFAULT_DATASET
    cases = json.loads(path.read_text(encoding="utf-8"))
    rules = TeamRuleEngine()

    naive_total = 0
    naive_false_positives = 0
    veripr_verified_tp = 0
    veripr_verified_fp = 0
    veripr_caught_hallucinations = 0
    rows: list[dict[str, object]] = []

    with trace_span("benchmark.run_evals", {"cases.count": len(cases)}):
        for case in cases:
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

            for idx, cand in enumerate(case["candidates"]):
                naive_total += 1
                expected_tp = bool(cand["expected_verified"])
                if not expected_tp:
                    naive_false_positives += 1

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

                if veripr_passed and expected_tp:
                    veripr_verified_tp += 1
                elif veripr_passed and not expected_tp:
                    veripr_verified_fp += 1
                elif not veripr_passed and not expected_tp:
                    veripr_caught_hallucinations += 1

                rows.append(
                    {
                        "case_id": case["id"],
                        "finding": cand["title"],
                        "expected_valid": expected_tp,
                        "naive_emits": True,
                        "veripr_emits": veripr_passed,
                        "anchored": anchor.anchored,
                        "relocated": anchor.relocated,
                        "citation_valid": cites_ok,
                        "faithfulness": verdict.faithfulness_score,
                        "fi_raw_faithfulness": verdict.details.get("fi_faithfulness", {}).get("score"),
                        "reasons": verdict.reasons,
                    }
                )

    flush_telemetry()
    return {
        "total_candidate_findings": naive_total,
        "naive_false_positive_rate": round(naive_false_positives / max(1, naive_total), 4),
        "veripr_true_positives_kept": veripr_verified_tp,
        "veripr_false_positives_leaked": veripr_verified_fp,
        "veripr_hallucinations_caught": veripr_caught_hallucinations,
        "results": rows,
    }
