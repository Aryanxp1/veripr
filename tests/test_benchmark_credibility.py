from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from veripr.agent import _build_llm_messages_window, _normalize_citation_ids
from veripr.benchmark import (
    _build_equivalent_pr_context,
    _extract_fix_test_functions,
    _finding_matches_adjudicated,
    load_public_pr_results,
    run_benchmark,
)
from veripr.diff_parser import parse_unified_diff
from veripr.evaluation import evaluate_finding
from veripr.models import AnchorResult, Finding
from veripr.server import create_app


def test_load_public_pr_results_overlays_latest_original_tests_audit(tmp_path: Path) -> None:
    stale_report = tmp_path / "public_pr_results.json"
    stale_report.write_text(
        json.dumps(
            {
                "benchmark_type": "real_public_prs_head_to_head",
                "original_tests_summary": {"skipped_missing_deps": 17, "skipped_no_tests": 6, "failed": 1},
            }
        ),
        encoding="utf-8",
    )
    fresh_audit = tmp_path / "original_tests_results.json"
    fresh_audit.write_text(
        json.dumps(
            {
                "execution_mode": "paired_buggy_vs_fixed",
                "network_mode": "none",
                "cases_total": 24,
                "transition_counts": {"fail->pass": 2, "pass->pass": 1, "unsupported": 10},
                "results": [],
            }
        ),
        encoding="utf-8",
    )
    loaded = load_public_pr_results(stale_report, fresh_audit)
    assert loaded["available"] is True
    assert loaded["original_tests_source"] == "benchmarks/original_tests_results.json"
    assert loaded["original_tests_summary"] == {"fail->pass": 2, "pass->pass": 1, "unsupported": 10}
    assert loaded["original_tests_audit"]["execution_mode"] == "paired_buggy_vs_fixed"


def test_api_public_prs_returns_fresh_original_tests_audit(monkeypatch) -> None:
    monkeypatch.setenv("VERIPR_PUBLIC_DEPLOY", "0")
    monkeypatch.delenv("VERIPR_API_KEYS", raising=False)
    monkeypatch.delenv("VERIPR_ACCESS_TOKEN", raising=False)
    app = create_app()
    client = TestClient(app)
    resp = client.get("/api/benchmark/public-prs")
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is True
    assert body["original_tests_source"] == "benchmarks/original_tests_results.json"
    assert "original_tests_audit" in body
    assert body["original_tests_summary"] != {"skipped_missing_deps": 17, "skipped_no_tests": 6, "failed": 1}


def test_all_24_prs_adjudicated_with_locked_12_12_split_and_separate_auto_metadata() -> None:
    root = Path(__file__).resolve().parent.parent
    ds = json.loads((root / "benchmarks" / "real_public_prs.json").read_text(encoding="utf-8"))
    adj = json.loads((root / "benchmarks" / "adjudications.json").read_text(encoding="utf-8"))
    cases = adj["cases"]
    assert len(ds) == 24
    assert len(cases) == 24
    dev_ids = [cid for cid, entry in cases.items() if entry["split"] == "dev"]
    held_ids = [cid for cid, entry in cases.items() if entry["split"] == "held_out"]
    assert len(dev_ids) == 12
    assert len(held_ids) == 12
    assert set(dev_ids).isdisjoint(held_ids)
    for row in ds:
        cid = row["id"]
        assert "auto_extracted_fix_metadata" in row
        assert row["adjudication_status"] == "unadjudicated"
        entry = cases[cid]
        assert entry["adjudication_status"] == "adjudicated"
        assert entry["split"] in ("dev", "held_out")
        assert entry["detectable_from_pr_diff"] in ("yes", "partial", "requires_cross_file_or_runtime_context")
        assert entry["adjudicated_bug_label"]
        assert entry["bug_commit_target_paths"]
        assert entry["bug_commit_target_symbols"]
        assert entry["bug_commit_line_ranges"]
        assert entry["adjudicated_keywords"]


def test_normalize_citation_ids_splits_combined_strings_and_preserves_invalid_ids() -> None:
    assert _normalize_citation_ids(["[[obs-000003]], [[obs-000004]], [[obs-000005]]"]) == [
        "obs-000003",
        "obs-000004",
        "obs-000005",
    ]
    assert _normalize_citation_ids(["obs-000001", "[[obs-000001]]", "obs-000002"]) == ["obs-000001", "obs-000002"]
    assert _normalize_citation_ids(["obs-999999"]) == ["obs-999999"]
    assert _normalize_citation_ids(["not-a-real-id"]) == ["not-a-real-id"]


def test_local_contradiction_heuristic_advisory_does_not_drop_valid_code_findings(monkeypatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setattr("veripr.evaluation._select_eval_engine", lambda: ("local", None, False))
    monkeypatch.setattr("veripr.evaluation._local_nli_model_available", lambda: False)

    diff = (
        "diff --git a/src/hardonian_foundry/cli.py b/src/hardonian_foundry/cli.py\n"
        "--- a/src/hardonian_foundry/cli.py\n"
        "+++ b/src/hardonian_foundry/cli.py\n"
        "@@ -44,6 +44,10 @@\n"
        "+def _sanitize_for_json_output(value):\n"
        "+    sensitive_fields = {'trusted_keys', 'public_key_hex', 'signature_hex'}\n"
        "+    if value is not None:\n"
        "+        return '[REDACTED]'\n"
        "+    return value\n"
    )
    df = parse_unified_diff(diff)[0]
    df.new_content = "\n".join(ln.content for h in df.hunks for ln in h.lines)
    finding = Finding(
        id="f-001",
        path="src/hardonian_foundry/cli.py",
        title="Global JSON sanitization redacts public_key_hex and signature_hex",
        content=(
            "`_sanitize_for_json_output` puts `public_key_hex`, `signature_hex`, and `trusted_keys` "
            "in `sensitive_fields`, redacting public verification artifacts instead of secrets [[obs-000001]]."
        ),
        existing_code="    sensitive_fields = {'trusted_keys', 'public_key_hex', 'signature_hex'}",
        citations=["obs-000001"],
    )
    anchor = AnchorResult(anchored=True, resolved_path="src/hardonian_foundry/cli.py", start_line=45, end_line=45)
    verdict = evaluate_finding(finding, df, "[obs-000001] " + df.new_content, anchor, citation_valid=True)
    assert verdict.passed is True
    assert verdict.details["fi_contradiction"]["heuristic_advisory"] is True

    # Ensure all 12/12 traps in pr_eval_dataset.json remain caught!
    bench = run_benchmark()
    assert bench["veripr_true_positives_kept"] == 12
    assert bench["veripr_false_positives_leaked"] == 0
    assert bench["veripr_hallucinations_caught"] == 12


def test_equivalent_pr_context_and_message_window_compaction() -> None:
    diff = (
        "diff --git a/pkg/mod.py b/pkg/mod.py\n"
        "--- a/pkg/mod.py\n"
        "+++ b/pkg/mod.py\n"
        "@@ -2,2 +2,3 @@\n"
        " def f(x):\n"
        "+    return x + 1\n"
        "     return x\n"
    )
    dfs = parse_unified_diff(diff)
    dfs[0].new_content = "HEADER = 1\ndef f(x):\n    return x + 1\n    return x\nFOOTER = 2\n"
    bundle, sizes = _build_equivalent_pr_context(diff, dfs, context_window_lines=10)
    assert "```diff" in bundle
    assert "HEADER = 1" in bundle
    assert "FOOTER = 2" in bundle
    assert sizes["file_context_chars"] > 0

    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
        {"role": "tool", "tool_call_id": "1", "content": "[[obs-000001]]\n" + ("A" * 2000)},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "2"}]},
        {"role": "tool", "tool_call_id": "2", "content": "[[obs-000002]]\n" + ("B" * 2000)},
    ]
    win = _build_llm_messages_window(msgs, max_old_tool_chars=200)
    assert "compacted; full excerpt retained in ledger" in win[3]["content"]
    assert win[3]["content"].startswith("[[obs-000001]]")
    assert len(win[5]["content"]) > 1500
    assert len(msgs[3]["content"]) > 1500


def test_extract_fix_test_functions_and_adjudicated_matcher() -> None:
    fix_diff = (
        "+++ b/tests/test_debug.py\n"
        "@@ -370,0 +371,5 @@\n"
        "+def test_non_hashable_exception():\n"
        "+    pass\n"
        "+++ b/tests/data/fixture.py\n"
        "+def test_ignored_fixture():\n"
        "+    pass\n"
    )
    assert _extract_fix_test_functions(fix_diff, ["tests/test_debug.py"]) == ["test_non_hashable_exception"]

    adj = {
        "bug_commit_target_paths": ["src/marshmallow/schema.py"],
        "bug_commit_target_symbols": ["_has_processors", "lru_cache"],
        "bug_commit_line_ranges": {"src/marshmallow/schema.py": [[1030, 1036]]},
        "adjudicated_keywords": ["lru_cache", "memory", "leak", "self"],
    }
    assert _finding_matches_adjudicated(
        "src/marshmallow/schema.py", "Leaky lru_cache on instance method", "Retains self", adj, line=1033
    ) is True
    assert _finding_matches_adjudicated(
        "src/marshmallow/schema.py", "Style nit", "Rename variable", adj, line=1033
    ) is False
