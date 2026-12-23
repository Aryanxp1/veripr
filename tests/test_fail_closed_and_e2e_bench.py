from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from veripr.agent import VeriPRAgent
from veripr.anchor import build_unified_patch
from veripr.benchmark import load_last_e2e_report, run_e2e_benchmark
from veripr.diff_parser import load_git_diff
from veripr.evaluation import evaluate_finding
from veripr.github_bridge import apply_approved_patch
from veripr.memory import VeriPRMemoryStore
from veripr.models import AnchorResult, DiffFile, EvalVerdict, Finding, SandboxVerificationResult
from veripr.sandbox import verify_patch_in_sandbox


@dataclass
class _Fn:
    name: str
    arguments: str


@dataclass
class _TC:
    id: str
    function: _Fn


@dataclass
class _Msg:
    content: str | None
    tool_calls: list[_TC] | None = None


@dataclass
class _Choice:
    message: _Msg


@dataclass
class _Usage:
    total_tokens: int = 80


@dataclass
class _Resp:
    choices: list[_Choice]
    usage: _Usage = field(default_factory=_Usage)


def test_eval_crashes_fail_closed_and_keywords_allowed(monkeypatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)

    df = DiffFile(
        old_path="api/billing.py",
        new_path="api/billing.py",
        raw_diff="+def fetch(db_path):\n+    conn = sqlite3.connect(db_path)\n",
        new_content="import sqlite3\ndef fetch(db_path):\n    conn = sqlite3.connect(db_path)\n    return conn\n",
    )
    anchor = AnchorResult(anchored=True, anchor_side="new_hunk", resolved_path="api/billing.py", start_line=3, end_line=3)
    finding = Finding(
        id="f-kw-1",
        path="api/billing.py",
        title="Unclosed sqlite3 connection",
        content="`fetch` opens `sqlite3.connect(db_path)` without a `with` block or `try`/`finally`.",
        existing_code="    conn = sqlite3.connect(db_path)",
        citations=["obs-000001"],
        anchor=anchor,
    )

    # 1. Language keywords (`with`, `try`, `finally`) must not trigger false missing-symbol drops
    ok_verdict = evaluate_finding(finding, df, "[obs-000001] conn = sqlite3.connect(db_path)", anchor, citation_valid=True)
    assert ok_verdict.passed is True
    assert ok_verdict.verification_status == "partially_verified"  # local mode without Turing keys
    assert ok_verdict.turing_used is False

    # 2. If ai-evaluation raises an exception, gate MUST fail closed (`passed=False`, `unavailable`)
    def _boom(*_args, **_kwargs):
        raise RuntimeError("synthetic evaluator crash")

    monkeypatch.setattr("fi.evals.evaluate", _boom)
    fail_verdict = evaluate_finding(finding, df, "[obs-000001] conn = sqlite3.connect(db_path)", anchor, citation_valid=True)
    assert fail_verdict.passed is False
    assert fail_verdict.verification_status == "unavailable"
    assert any("fail-closed" in r for r in fail_verdict.reasons)


def test_sandbox_four_states_and_apply_refuses_failed_sandbox(tmp_path: Path) -> None:
    # A. Non-git directory -> sandbox unavailable & apply_approved_patch refused
    nongit = tmp_path / "nongit"
    nongit.mkdir()
    (nongit / "mod.py").write_text("x = 1\n", encoding="utf-8")
    f_nongit = Finding(
        id="f-ng",
        path="mod.py",
        title="t",
        content="c",
        patch_diff="--- a/mod.py\n+++ b/mod.py\n@@ -1,1 +1,1 @@\n-x = 1\n+x = 2\n",
        anchor=AnchorResult(anchored=True, anchor_side="new_file", resolved_path="mod.py", start_line=1, end_line=1),
        status="verified",
        human_decision="approved",
    )
    sb_unavail = verify_patch_in_sandbox(nongit, f_nongit)
    assert sb_unavail.verification_status == "unavailable"
    assert sb_unavail.ok is False
    app_ok, app_msg = apply_approved_patch(nongit, f_nongit)
    assert app_ok is False
    assert "not a git repository" in app_msg.lower()

    # B. Git repo without tests -> sandbox returns `partially_verified` with explicit `checks_skipped`
    repo = tmp_path / "gitrepo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)
    mod = repo / "calc.py"
    mod.write_text("def double(n):\n    return n * 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    mod.write_text("def double(n):\n    return n * 3\n", encoding="utf-8")

    diffs, _ = load_git_diff(repo, mode="workspace")
    good_patch = build_unified_patch(diffs[0], 2, 2, "    return n * 2")
    bad_syntax_patch = build_unified_patch(diffs[0], 2, 2, "    return (n * 2")

    f_partial = Finding(
        id="f-p",
        path="calc.py",
        title="Wrong multiplier",
        content="Should multiply by 2.",
        patch_diff=good_patch,
        patch_valid=True,
        anchor=AnchorResult(anchored=True, anchor_side="new_hunk", resolved_path="calc.py", start_line=2, end_line=2),
        status="verified",
        human_decision="approved",
    )
    sb_partial = verify_patch_in_sandbox(repo, f_partial)
    assert sb_partial.ok is True
    assert sb_partial.verification_status == "partially_verified"
    assert any("py_compile" in c for c in sb_partial.checks_run)
    assert any("unit_tests" in c for c in sb_partial.checks_skipped)

    # C. Broken syntax patch -> sandbox returns `failed`, and apply_approved_patch MUST refuse it
    f_broken = f_partial.model_copy(update={"patch_diff": bad_syntax_patch})
    sb_fail = verify_patch_in_sandbox(repo, f_broken)
    assert sb_fail.ok is False
    assert sb_fail.verification_status == "failed"
    f_broken.sandbox_verification = sb_fail
    refuse_ok, refuse_msg = apply_approved_patch(repo, f_broken)
    assert refuse_ok is False
    assert "sandbox verification failed" in refuse_msg.lower()

    # D. Repo WITH matching pytest -> sandbox returns `verified`
    tests_dir = repo / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_calc.py").write_text("from calc import double\ndef test_double():\n    assert double(4) == 8\n", encoding="utf-8")
    subprocess.run(["git", "add", "tests/test_calc.py"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "add test"], cwd=str(repo), check=True, capture_output=True)

    sb_full = verify_patch_in_sandbox(repo, f_partial)
    assert sb_full.ok is True
    assert sb_full.verification_status == "verified"
    assert any("pytest" in c for c in sb_full.checks_run)
    assert sb_full.checks_skipped == []


def test_nongit_patch_never_marked_valid_and_fact_check_unavailable_visible(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    nongit = tmp_path / "plain_dir"
    nongit.mkdir()
    (nongit / "app.py").write_text("def run(x):\n    return eval(x)\n", encoding="utf-8")

    class _FactCheckCrashBackend:
        def __init__(self) -> None:
            self.turn = 0

        def create_completion(self, *, model: str, messages: list[dict[str, Any]], tools=None, temperature=0.1):
            if "conservative diff-proof fact-checker" in messages[0]["content"]:
                raise RuntimeError("fact-check upstream 503")
            self.turn += 1
            if self.turn == 1:
                return _Resp([_Choice(_Msg(None, [_TC("t1", _Fn("inspect_diff_hunks", json.dumps({"path": "app.py"})))]))])
            return _Resp(
                [
                    _Choice(
                        _Msg(
                            None,
                            [
                                _TC(
                                    "t2",
                                    _Fn(
                                        "submit_finding",
                                        json.dumps(
                                            {
                                                "path": "app.py",
                                                "title": "Unsafe eval call",
                                                "content": "`run` calls `eval(x)` on untrusted input [[obs-000001]].",
                                                "category": "security",
                                                "severity": "critical",
                                                "existing_code": "    return eval(x)",
                                                "suggestion_code": "    return int(x)",
                                                "citations": ["obs-000001"],
                                            }
                                        ),
                                    ),
                                ),
                                _TC("t3", _Fn("task_done", json.dumps({"summary_markdown": "Found eval [[obs-000001]]."}))),
                            ],
                        )
                    )
                ]
            )

    agent = VeriPRAgent(
        backend=_FactCheckCrashBackend(),
        model="test-model",
        memory=VeriPRMemoryStore(tmp_path / "ng.db"),
    )
    run = agent.review_repository(nongit, mode="scan")
    assert run.fact_check_status == "unavailable"
    assert any("fact_check_unavailable" in w for w in run.warnings)
    f = run.findings[0]
    assert f.patch_valid is None
    assert f.patch_verification_status == "unavailable"


def test_e2e_benchmark_harness_scoring_and_persistence(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setenv("TRAJECTDB_URL", "http://127.0.0.1:59994")
    monkeypatch.setenv("TRAJECTDB_OTLP_ENABLED", "0")

    class _E2EStubBackend:
        def create_completion(self, *, model: str, messages: list[dict[str, Any]], tools=None, temperature=0.1):
            if "conservative diff-proof fact-checker" in messages[0]["content"]:
                return _Resp([_Choice(_Msg(json.dumps({"drop": []})))])
            user_text = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "user")
            tool_count = sum(1 for m in messages if m.get("role") == "tool")
            if "api/items.py" in user_text:
                if tool_count == 0:
                    return _Resp([_Choice(_Msg(None, [_TC("c1", _Fn("inspect_diff_hunks", json.dumps({"path": "api/items.py"})))]))])
                return _Resp([_Choice(_Msg(None, [_TC("c2", _Fn("task_done", json.dumps({"summary_markdown": "Clean PR [[obs-000001]]."})))]))])

            if tool_count == 0:
                return _Resp([_Choice(_Msg(None, [_TC("s1", _Fn("inspect_diff_hunks", json.dumps({"path": "api/orders.py"})))]))])
            return _Resp(
                [
                    _Choice(
                        _Msg(
                            None,
                            [
                                _TC(
                                    "s2",
                                    _Fn(
                                        "submit_finding",
                                        json.dumps(
                                            {
                                                "path": "api/orders.py",
                                                "title": "SQL injection via f-string query",
                                                "content": "Interpolating `org_slug` directly into `query` enables SQL injection [[obs-000001]].",
                                                "category": "security",
                                                "severity": "critical",
                                                "existing_code": '    query = f"SELECT id, total_cents, card_last4 FROM orders WHERE org_slug = \'{org_slug}\'"',
                                                "citations": ["obs-000001"],
                                            }
                                        ),
                                    ),
                                ),
                                _TC("s3", _Fn("task_done", json.dumps({"summary_markdown": "Reported SQLi [[obs-000001]]."}))),
                            ],
                        )
                    )
                ]
            )

    out_report = tmp_path / "e2e_report.json"
    res = run_e2e_benchmark(
        backend=_E2EStubBackend(),
        model="e2e-stub",
        save_path=out_report,
        case_ids=["e2e-01-sqli-and-auth-bypass", "e2e-05-clean-parameterized-sql"],
    )
    assert res["cases_count"] == 2
    assert res["clean_control_cases"] == 1
    assert res["true_positives"] == 1
    assert res["false_negatives"] == 1
    assert res["false_positives"] == 0
    assert res["clean_pr_false_positives"] == 0
    assert res["precision"] == 100.0
    assert res["recall"] == 50.0

    loaded = load_last_e2e_report(out_report)
    assert loaded["available"] is True
    assert loaded["model"] == "e2e-stub"
