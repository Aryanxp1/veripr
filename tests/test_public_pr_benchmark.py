from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from veripr.benchmark import _finding_matches_public_pr, load_public_pr_results, run_public_pr_benchmark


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
    total_tokens: int = 100


@dataclass
class _Resp:
    choices: list[_Choice]
    usage: _Usage = field(default_factory=_Usage)


def test_real_public_prs_dataset_schema_and_files_present() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    ds_path = repo_root / "benchmarks" / "real_public_prs.json"
    assert ds_path.is_file()
    cases = json.loads(ds_path.read_text(encoding="utf-8"))
    assert len(cases) >= 20
    for c in cases:
        assert c["bug_pr_url"].startswith("https://github.com/")
        assert c["fix_pr_url"].startswith("https://github.com/")
        assert c["bug_pr_url"] != c["fix_pr_url"]
        assert c["target_paths"]
        assert c["bug_keywords"]
        assert (repo_root / c["diff_file"]).is_file()
        assert c.get("ground_truth_validated") is True
        assert c.get("fix_changed_files")
        assert c.get("fix_changed_functions")
        assert (repo_root / c["fix_diff_file"]).is_file()


def test_fair_symmetric_matcher_uses_fix_diff_ground_truth() -> None:
    case = {
        "target_paths": ["pkg/util.py"],
        "fix_changed_files": ["pkg/util.py"],
        "fix_changed_functions": ["parse_version"],
        "fix_changed_line_ranges": {"pkg/util.py": [[30, 34]]},
        "bug_keywords": ["parse_version", "suffixes", "numeric"],
    }
    # Function + near line range -> match
    assert _finding_matches_public_pr("pkg/util.py", "Crash in parse_version", "Raises ValueError", case, line=32) is True
    # >=2 keywords on target file -> match
    assert _finding_matches_public_pr("pkg/util.py", "Version parsing error", "Fails on non-numeric suffixes", case, line=0) is True
    # Unrelated finding on same file -> non-match
    assert _finding_matches_public_pr("pkg/util.py", "Style nit", "Use single quotes", case, line=120) is False
    # Wrong file -> non-match
    assert _finding_matches_public_pr("pkg/other.py", "Crash in parse_version", "Non-numeric suffixes", case, line=32) is False


def test_public_pr_benchmark_head_to_head_scoring(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setenv("TRAJECTDB_URL", "http://127.0.0.1:59993")
    monkeypatch.setenv("TRAJECTDB_OTLP_ENABLED", "0")

    class _BothSystemsBackend:
        def create_completion(self, *, model: str, messages: list[dict[str, Any]], tools=None, temperature=0.1):
            sys_prompt = messages[0]["content"]
            # Plain single-prompt baseline (tools=None)
            if tools is None and "Respond ONLY with JSON" in sys_prompt:
                return _Resp(
                    [
                        _Choice(
                            _Msg(
                                json.dumps(
                                    {
                                        "findings": [
                                            {
                                                "path": "src/pkg/app.py",
                                                "line": 2,
                                                "title": "Broken make_response list handling",
                                                "explanation": "make_response rejects valid list responses.",
                                            },
                                            {
                                                "path": "src/pkg/app.py",
                                                "line": 2,
                                                "title": "Unrelated style nit",
                                                "explanation": "Use double quotes.",
                                            },
                                        ]
                                    }
                                )
                            )
                        )
                    ]
                )
            if "conservative diff-proof fact-checker" in sys_prompt:
                return _Resp([_Choice(_Message := _Msg(json.dumps({"drop": []})))])
            tool_count = sum(1 for m in messages if m.get("role") == "tool")
            if tool_count == 0:
                return _Resp([_Choice(_Msg(None, [_TC("t1", _Fn("inspect_diff_hunks", json.dumps({"path": "src/pkg/app.py"})))]))])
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
                                                "path": "src/pkg/app.py",
                                                "title": "Regression in make_response list check",
                                                "content": "`make_response` raises when given a list [[obs-000001]].",
                                                "category": "bug",
                                                "severity": "high",
                                                "existing_code": "+    if isinstance(rv, list): raise TypeError('bad')",
                                                "citations": ["obs-000001"],
                                            }
                                        ),
                                    ),
                                ),
                                _TC("t3", _Fn("task_done", json.dumps({"summary_markdown": "Found make_response bug [[obs-000001]]."}))),
                            ],
                        )
                    )
                ]
            )

    # Create a tiny temporary dataset pointing at a real diff inside the repo root via monkeypatched path
    repo_root = Path(__file__).resolve().parent.parent
    tmp_ds = tmp_path / "ds.json"
    out_report = tmp_path / "out.json"
    fake_diff = tmp_path / "mini.diff"
    fake_diff.write_text(
        "diff --git a/src/pkg/app.py b/src/pkg/app.py\n"
        "--- a/src/pkg/app.py\n"
        "+++ b/src/pkg/app.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def make_response(rv):\n"
        "+    if isinstance(rv, list): raise TypeError('bad')\n"
        "     return rv\n",
        encoding="utf-8",
    )
    rel_diff = fake_diff.relative_to(repo_root) if fake_diff.is_relative_to(repo_root) else None
    if rel_diff is None:
        # Use repo-relative path via temporary file under benchmarks/ then remove in finally
        scratch_diff = repo_root / "benchmarks" / "_tmp_unit_test_mini.diff"
        scratch_diff.write_text(fake_diff.read_text(encoding="utf-8"), encoding="utf-8")
        diff_ref = "benchmarks/_tmp_unit_test_mini.diff"
    else:
        scratch_diff = None
        diff_ref = rel_diff.as_posix()

    try:
        tmp_ds.write_text(
            json.dumps(
                [
                    {
                        "id": "unit_pr_1",
                        "repo": "example/pkg",
                        "bug_pr_number": 1,
                        "bug_pr_url": "https://github.com/example/pkg/pull/1",
                        "fix_pr_number": 2,
                        "fix_pr_url": "https://github.com/example/pkg/pull/2",
                        "bug_summary": "Fix make_response regression",
                        "primary_target_path": "src/pkg/app.py",
                        "target_paths": ["src/pkg/app.py"],
                        "diff_file": diff_ref,
                        "bug_keywords": ["make_response"],
                    }
                ]
            ),
            encoding="utf-8",
        )
        # Note: existing_code in tool call must match line text without leading '+' diff marker
        class _CleanBackend(_BothSystemsBackend):
            def create_completion(self, *, model, messages, tools=None, temperature=0.1):
                res = super().create_completion(model=model, messages=messages, tools=tools, temperature=temperature)
                if tools and res.choices[0].message.tool_calls:
                    for tc in res.choices[0].message.tool_calls:
                        if tc.function.name == "submit_finding":
                            args = json.loads(tc.function.arguments)
                            args["existing_code"] = "    if isinstance(rv, list): raise TypeError('bad')"
                            tc.function.arguments = json.dumps(args)
                return res

        report = run_public_pr_benchmark(
            dataset_path=tmp_ds,
            model="stub-model",
            backend=_CleanBackend(),
            save_path=out_report,
            runs=2,
        )
        assert report["cases_evaluated"] == 1
        assert report["runs_completed"] == 2
        assert report["veripr"]["bugs_found"] == 1
        assert report["veripr"]["bugs_missed"] == 0
        assert report["veripr"]["false_alarms"] == 0
        assert report["plain_baseline"]["bugs_found"] == 1
        assert report["plain_baseline"]["false_alarms"] == 1
        assert report["aggregate"]["veripr"]["pass_at_k"] == 1
        assert report["aggregate"]["veripr"]["consistent_bugs_found"] == 1
        assert "mean" in report["aggregate"]["veripr"]["recall_pct"]
        assert "std" in report["aggregate"]["veripr"]["recall_pct"]
        assert report["aggregate"]["veripr"]["total_tokens"] > 0
        assert "total_estimated_cost_usd" in report["aggregate"]["veripr"]
        loaded = load_public_pr_results(out_report)
        assert loaded["available"] is True
        assert loaded["model"] == "stub-model"
    finally:
        if scratch_diff and scratch_diff.exists():
            scratch_diff.unlink()
