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
    win = _build_llm_messages_window(msgs, max_total_chars=100_000, keep_recent_messages=2)
    assert win == msgs
    assert win[3]["content"].startswith("[[obs-000001]]")
    assert len(win[3]["content"]) > 1500
    assert len(win[5]["content"]) > 1500

    overflow_win = _build_llm_messages_window(msgs, max_total_chars=800, keep_recent_messages=2)
    assert overflow_win[0] == msgs[0]
    assert overflow_win[1] == msgs[1]
    assert overflow_win[2]["role"] == "user"
    assert "Context overflow bridge" in overflow_win[2]["content"]
    assert "obs-000001" in overflow_win[2]["content"]
    assert overflow_win[3]["role"] == "assistant"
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


def test_full_symbol_corpus_and_prose_symbol_ratio_and_preseed_compaction(monkeypatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setattr("veripr.evaluation._select_eval_engine", lambda: ("local", None, False))
    monkeypatch.setattr("veripr.evaluation._local_nli_model_available", lambda: False)

    # Valid symbol beyond char 3000 in full file content must NOT be falsely quarantined
    filler = "# " + ("x" * 3400) + "\n"
    diff = (
        "diff --git a/cli.py b/cli.py\n"
        "--- a/cli.py\n"
        "+++ b/cli.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def _sanitize(v):\n"
        "+    return '[REDACTED]'\n"
        "     return v\n"
    )
    df = parse_unified_diff(diff)[0]
    df.new_content = "def _sanitize(v):\n    return '[REDACTED]'\n" + filler + "def keygen():\n    return True\n"
    finding_late_sym = Finding(
        id="f-late",
        path="cli.py",
        title="Redaction breaks keygen output",
        content="Calling `_sanitize` strips output produced by `keygen` [[obs-000001]].",
        existing_code="    return '[REDACTED]'",
        citations=["obs-000001"],
    )
    anc = AnchorResult(anchored=True, resolved_path="cli.py", start_line=2, end_line=2)
    v_ok = evaluate_finding(finding_late_sym, df, "[obs-000001] " + filler + "keygen", anc, citation_valid=True)
    assert v_ok.passed is True

    # Nonexistent fabricated symbol still fails closed
    finding_fake = Finding(
        id="f-fake",
        path="cli.py",
        title="Bypass in verify_jwt_token",
        content="Calling `verify_jwt_token` bypasses checks [[obs-000001]].",
        existing_code="    return '[REDACTED]'",
        citations=["obs-000001"],
    )
    v_bad = evaluate_finding(finding_fake, df, "[obs-000001] " + df.new_content, anc, citation_valid=True)
    assert v_bad.passed is False

    # Ordinary English prose explanation around a real bug must not drop below 0.45 on local fallback
    dt_diff = (
        "diff --git a/dateutil/parser.py b/dateutil/parser.py\n"
        "--- a/dateutil/parser.py\n"
        "+++ b/dateutil/parser.py\n"
        "@@ -505,1 +505,2 @@\n"
        "+default += datetime.timedelta(months=1)\n"
    )
    dt_df = parse_unified_diff(dt_diff)[0]
    dt_df.new_content = "default += datetime.timedelta(months=1)\n"
    dt_finding = Finding(
        id="f-dt",
        path="dateutil/parser.py",
        title="Invalid keyword argument 'months' passed to datetime.timedelta",
        content="Passing months to datetime.timedelta raises TypeError at runtime when parsing relative dates [[obs-000001]].",
        existing_code="default += datetime.timedelta(months=1)",
        citations=["obs-000001"],
    )
    dt_anc = AnchorResult(anchored=True, resolved_path="dateutil/parser.py", start_line=505, end_line=505)
    v_dt = evaluate_finding(dt_finding, dt_df, "[obs-000001] " + dt_df.new_content, dt_anc, citation_valid=True)
    assert v_dt.passed is True

    # _build_llm_messages_window preserves the pre-seeded diff prefix identically across rounds
    user_content = (
        "Repo\n\n### Pre-Seeded Diff Observations\n[[obs-000001]]\n"
        + ("+line\n" * 600)
        + "\n\nYou have 5 rounds."
    )
    r1_msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": user_content}]
    assert _build_llm_messages_window(r1_msgs) == r1_msgs
    r2_msgs = [
        *r1_msgs,
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
        {"role": "tool", "tool_call_id": "1", "content": "ok"},
    ]
    r2_win = _build_llm_messages_window(r2_msgs)
    assert r2_win == r2_msgs
    assert r2_win[1]["content"] == user_content
    assert "obs-000001" in r2_win[1]["content"]
    assert "You have 5 rounds." in r2_win[1]["content"]


def test_paired_original_tests_audit_has_genuine_fail_to_pass_evidence() -> None:
    root = Path(__file__).resolve().parent.parent
    audit = json.loads((root / "benchmarks" / "original_tests_results.json").read_text(encoding="utf-8"))
    assert audit["execution_mode"] == "paired_buggy_vs_fixed"
    assert audit["network_mode"] == "none"
    assert audit["cases_total"] == 24
    assert len(audit["results"]) == 24
    assert audit["transition_counts"].get("fail->pass", 0) >= 1
    for row in audit["results"]:
        if row["transition"] == "fail->pass":
            assert row["buggy_result"]["status"] == "failed"
            assert row["fixed_result"]["status"] == "passed"
            assert row["image"]
            assert row["command"]


def test_compute_rate_limit_cooldown_honors_future_reset_at() -> None:
    from datetime import datetime, timedelta, timezone
    from veripr.evaluation import _compute_rate_limit_cooldown_s

    future_iso = (datetime.now(timezone.utc) + timedelta(minutes=25)).isoformat()
    cd = _compute_rate_limit_cooldown_s(f'{{"reset_at": "{future_iso}"}}')
    assert 1400.0 <= cd <= 1600.0

    far_iso = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
    assert _compute_rate_limit_cooldown_s(f'{{"reset_at": "{far_iso}"}}') == 3600.0
    assert _compute_rate_limit_cooldown_s("plain 429 without timestamp") == 120.0


def test_retry_after_and_exponential_backoff_and_failed_case_accounting(monkeypatch, tmp_path: Path) -> None:
    from types import SimpleNamespace
    from openai import RateLimitError
    from veripr.agent import OpenAIChatBackend, _parse_retry_after_seconds
    from veripr.benchmark import run_public_pr_benchmark

    class _FakeResp:
        def __init__(self, headers):
            self.headers = headers
            self.status_code = 429
            self.request = None

    fake_exc = SimpleNamespace(response=_FakeResp({"Retry-After": "12"}))
    assert _parse_retry_after_seconds(fake_exc, cap=30.0) == 12.0  # type: ignore[arg-type]
    assert _parse_retry_after_seconds(SimpleNamespace(response=_FakeResp({"Retry-After": "999"})), cap=30.0) == 30.0  # type: ignore[arg-type]

    # Verify failed API calls are accounted separately and NEVER counted as successful evaluations
    class _Always429Backend:
        def __init__(self):
            self.calls = 0

        def create_completion(self, *, model, messages, tools=None, temperature=0.0):
            self.calls += 1
            raise RuntimeError("429 quota exceeded")

    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    out_file = tmp_path / "cov.json"
    rep = run_public_pr_benchmark(
        backend=_Always429Backend(),
        model="stub",
        limit=2,
        runs=1,
        checkout_repos=False,
        save_path=out_file,
    )
    run0 = rep["per_run_summaries"][0]  # type: ignore[index]
    assert run0["veripr"]["attempted_cases"] == 2
    assert run0["veripr"]["successful_cases"] == 0
    assert run0["veripr"]["failed_cases"] == 2
    assert run0["veripr"]["coverage_pct"] == 0.0
    assert run0["plain_baseline"]["attempted_cases"] == 2
    assert run0["plain_baseline"]["successful_cases"] == 0
    assert run0["plain_baseline"]["failed_cases"] == 2
    assert run0["plain_baseline"]["coverage_pct"] == 0.0
    assert rep["adjudicated_aggregate"]["veripr"]["failed_cases_total"] == 2  # type: ignore[index]
    assert rep["adjudicated_aggregate"]["veripr"]["successful_cases_total"] == 0  # type: ignore[index]
    assert rep["per_case_summary"][0]["veripr_failed_runs"] == 1  # type: ignore[index]
    assert rep["per_case_summary"][0]["veripr_successful_runs"] == 0  # type: ignore[index]
