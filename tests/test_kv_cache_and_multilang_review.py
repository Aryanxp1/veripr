from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from veripr.agent import (
    VeriPRAgent,
    _build_llm_messages_window,
    _extract_cached_prompt_tokens,
    estimate_llm_cost_usd,
)
from veripr.calibration import fit_calibration_profile_from_reports, load_calibration_profile
from veripr.dependency_context import extract_changed_symbol_impact, trace_symbol_impact_detail
from veripr.diff_parser import parse_unified_diff
from veripr.memory import VeriPRMemoryStore
from veripr.models import AnchorResult, Finding
from veripr.regression_runner import _detect_regression_language, verify_finding_regression_in_docker
from veripr.sandbox import verify_patch_in_sandbox
from veripr.trajectory import VeriPRTrajectLayer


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
class _Resp:
    choices: list[_Choice]
    usage: Any = None


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True, capture_output=True)


def test_kv_cache_prefix_immutability_telemetry_and_trajectdb_spans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setattr("veripr.evaluation._select_eval_engine", lambda: ("local", None, False))

    assert _extract_cached_prompt_tokens(SimpleNamespace(prompt_tokens_details=SimpleNamespace(cached_tokens=250))) == 250
    assert _extract_cached_prompt_tokens(SimpleNamespace(prompt_tokens_details={"cached_tokens": 120})) == 120
    assert _extract_cached_prompt_tokens(SimpleNamespace(cache_read_input_tokens=90)) == 90
    assert _extract_cached_prompt_tokens(None) == 0

    full_cost = estimate_llm_cost_usd("gemini-3.5-flash-lite", 1_000_000, 0, cached_prompt_tokens=0)
    cached_cost = estimate_llm_cost_usd("gemini-3.5-flash-lite", 1_000_000, 0, cached_prompt_tokens=800_000)
    assert full_cost == pytest.approx(0.10, abs=1e-6)
    assert cached_cost == pytest.approx(0.04, abs=1e-6)

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    app = repo / "app.py"
    padding = "\n".join(f"# line {i} " + ("x" * 60) for i in range(1, 140))
    app.write_text(f"def compute(v):\n{padding}\n    return int(v)\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)
    app.write_text(f"def compute(v):\n{padding}\n    return int(v) + 1\n", encoding="utf-8")

    captured_calls: list[list[dict[str, Any]]] = []

    class _MultiRoundBackend:
        def __init__(self) -> None:
            self.turn = 0

        def create_completion(self, *, model: str, messages: list[dict[str, Any]], tools=None, temperature: float = 0.1):
            if "conservative diff-proof fact-checker" in messages[0]["content"]:
                return _Resp([_Choice(_Msg('{"drop": []}'))])
            captured_calls.append(json.loads(json.dumps(messages, default=str)))
            self.turn += 1
            if self.turn == 1:
                usage = SimpleNamespace(
                    prompt_tokens=1000,
                    completion_tokens=40,
                    total_tokens=1040,
                    prompt_tokens_details=SimpleNamespace(cached_tokens=0),
                )
                return _Resp(
                    [_Choice(_Msg(None, [_TC("c1", _Fn("read_repo_file", json.dumps({"path": "app.py", "start_line": 1, "end_line": 120})))]))],
                    usage=usage,
                )
            if self.turn == 2:
                usage = SimpleNamespace(
                    prompt_tokens=1800,
                    completion_tokens=50,
                    total_tokens=1850,
                    prompt_tokens_details=SimpleNamespace(cached_tokens=900),
                )
                return _Resp(
                    [_Choice(_Msg(None, [_TC("c2", _Fn("read_repo_file", json.dumps({"path": "app.py", "start_line": 121, "end_line": 145})))]))],
                    usage=usage,
                )
            usage = SimpleNamespace(
                prompt_tokens=2000,
                completion_tokens=30,
                total_tokens=2030,
                prompt_tokens_details=SimpleNamespace(cached_tokens=1500),
            )
            return _Resp(
                [_Choice(_Msg(None, [_TC("c3", _Fn("task_done", json.dumps({"summary_markdown": "Checked [[obs-000001]]."})))]))],
                usage=usage,
            )

    store = VeriPRMemoryStore(tmp_path / "cache.db")
    agent = VeriPRAgent(backend=_MultiRoundBackend(), model="gemini-3.5-flash-lite", memory=store)
    run = agent.review_repository(repo, mode="workspace")

    assert len(captured_calls) == 3
    for i in range(1, len(captured_calls)):
        prev = captured_calls[i - 1]
        curr = captured_calls[i]
        assert len(curr) >= len(prev)
        assert curr[: len(prev)] == prev, f"Round {i + 1} mutated earlier prompt prefix!"

    assert run.metrics.cache_prefix_breaks == 0
    assert run.metrics.prompt_tokens == 4800
    assert run.metrics.completion_tokens == 120
    assert run.metrics.cached_prompt_tokens == 2400
    assert run.metrics.prompt_cache_hit_ratio == pytest.approx(0.5, abs=1e-4)
    assert run.metrics.estimated_cost_usd == pytest.approx(
        estimate_llm_cost_usd("gemini-3.5-flash-lite", 4800, 120, cached_prompt_tokens=2400),
        abs=1e-6,
    )

    llm_cps = [cp for cp in run.checkpoints if cp.kind == "LLM"]
    assert len(llm_cps) == 3
    assert llm_cps[0].attributes["prefix_preserved"] is True
    assert llm_cps[1].attributes["cached_tokens"] == 900
    assert llm_cps[2].attributes["cached_tokens"] == 1500
    assert len(llm_cps[0].attributes["prefix_hash"]) == 16

    spans, _ = VeriPRTrajectLayer().build_run_spans_and_scores(run)
    root = spans[0]
    assert root["input_tokens"] == 4800
    assert root["output_tokens"] == 120
    assert root["attributes"]["cached_prompt_tokens"] == 2400
    assert root["attributes"]["cache_prefix_breaks"] == 0
    assert root["attributes"]["prompt_cache_hit_ratio"] == pytest.approx(0.5, abs=1e-4)
    llm_spans = [s for s in spans if s["kind"] == "LLM"]
    assert llm_spans[1]["input_tokens"] == 1800
    assert llm_spans[1]["output_tokens"] == 50
    assert llm_spans[1].get("input_text")
    assert llm_spans[1]["attributes"]["cached_tokens"] == 900


def test_overflow_compaction_keeps_system_and_seed_prefix_and_does_not_split_tool_pairs() -> None:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "SYSTEM_PREFIX"},
        {"role": "user", "content": "INITIAL_SEED_DIFF [[obs-000001]]"},
    ]
    for i in range(6):
        messages.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": f"t{i}", "type": "function", "function": {"name": "read_repo_file", "arguments": "{}"}}],
        })
        messages.append({
            "role": "tool",
            "tool_call_id": f"t{i}",
            "content": f"[[obs-{i + 2:06d}]] " + ("A" * 400),
        })

    # Within budget: exact same list, zero mutation
    uncompacted = _build_llm_messages_window(messages, max_total_chars=100_000, keep_recent_messages=4)
    assert uncompacted == messages

    # Exceeding budget: messages[0] and messages[1] stay byte-identical; middle folded into 1 bridge; tail starts cleanly on assistant
    compacted = _build_llm_messages_window(messages, max_total_chars=1200, keep_recent_messages=3)
    assert compacted[0] == messages[0]
    assert compacted[1] == messages[1]
    assert compacted[2]["role"] == "user"
    assert "Context overflow bridge" in compacted[2]["content"]
    assert "obs-000002" in compacted[2]["content"]
    assert compacted[3]["role"] == "assistant"
    assert len(compacted) < len(messages)


def test_multilanguage_dependency_context_and_risk_signals(tmp_path: Path) -> None:
    repo = tmp_path / "polyrepo"
    _init_git_repo(repo)
    (repo / "src").mkdir()
    (repo / "tests").mkdir()

    # Python with modified __init__ and deleted guard
    (repo / "src" / "service.py").write_text(
        "class Worker:\n"
        "    def __init__(self, cap):\n"
        "        if cap <= 0:\n"
        "            raise ValueError('bad')\n"
        "        self.cap = cap\n",
        encoding="utf-8",
    )
    (repo / "src" / "use_worker.py").write_text("from src.service import Worker\nw = Worker(2)\n", encoding="utf-8")

    # TypeScript
    (repo / "src" / "math.ts").write_text(
        "export function computeTotal(items: number[]) {\n"
        "  return formatSum(items);\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "consumer.ts").write_text("import { computeTotal } from './math';\ncomputeTotal([1]);\n", encoding="utf-8")
    (repo / "tests" / "math.test.ts").write_text("computeTotal([1, 2]);\n", encoding="utf-8")

    # Go
    (repo / "src" / "calc.go").write_text(
        "package src\nfunc AddFee(x int) int {\n    return normalizeFee(x)\n}\n",
        encoding="utf-8",
    )
    (repo / "src" / "api.go").write_text("package src\nfunc Run() int { return AddFee(1) }\n", encoding="utf-8")
    (repo / "src" / "calc_test.go").write_text("package src\nfunc TestAddFee() { _ = AddFee(1) }\n", encoding="utf-8")

    # Rust
    (repo / "src" / "lib.rs").write_text(
        "pub fn parse_rate(raw: &str) -> u32 {\n    trim_rate(raw)\n}\n",
        encoding="utf-8",
    )
    (repo / "src" / "caller.rs").write_text("pub fn run() -> u32 { crate::parse_rate(\"1\") }\n", encoding="utf-8")
    (repo / "tests" / "rate_test.rs").write_text("fn ok() { let _ = parse_rate(\"1\"); }\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    py_diff = (
        "--- a/src/service.py\n"
        "+++ b/src/service.py\n"
        "@@ -2,4 +2,2 @@\n"
        "     def __init__(self, cap):\n"
        "-        if cap <= 0:\n"
        "-            raise ValueError('bad')\n"
        "         self.cap = cap\n"
    )
    py_impact = extract_changed_symbol_impact(repo, parse_unified_diff(py_diff))
    assert "`__init__`" in py_impact
    assert "Behavioral risk signals:" in py_impact
    assert "deleted guard/handler" in py_impact

    ts_detail = trace_symbol_impact_detail(repo, "src/math.ts", "computeTotal")
    assert ts_detail["definition"] == "src/math.ts:1-3"
    assert "formatSum" in ts_detail["callees"]
    assert any("src/consumer.ts" in str(c) for c in ts_detail["callers"])
    assert "tests/math.test.ts" in ts_detail["related_tests"]

    go_detail = trace_symbol_impact_detail(repo, "src/calc.go", "AddFee")
    assert go_detail["definition"] == "src/calc.go:2-4"
    assert "normalizeFee" in go_detail["callees"]
    assert any("src/api.go" in str(c) for c in go_detail["callers"])
    assert "src/calc_test.go" in go_detail["related_tests"]

    rs_detail = trace_symbol_impact_detail(repo, "src/lib.rs", "parse_rate")
    assert rs_detail["definition"] == "src/lib.rs:1-3"
    assert "trim_rate" in rs_detail["callees"]
    assert any("src/caller.rs" in str(c) for c in rs_detail["callers"])
    assert "tests/rate_test.rs" in rs_detail["related_tests"]


def test_multilanguage_regression_runner_dispatch_security_and_statuses(tmp_path: Path) -> None:
    assert _detect_regression_language("a.py") == "python"
    assert _detect_regression_language("a.js") == "javascript"
    assert _detect_regression_language("a.mjs") == "javascript"
    assert _detect_regression_language("a.ts") == "typescript"
    assert _detect_regression_language("a.go") == "go"
    assert _detect_regression_language("a.rs") == "rust"
    assert _detect_regression_language("README.md") == "unsupported"

    repo = tmp_path / "poly"
    _init_git_repo(repo)
    (repo / "calc.go").write_text("package main\nfunc Add(a int) int { return a - 1 }\n", encoding="utf-8")
    (repo / "mod.ts").write_text("export function inc(x: number) { return x - 1; }\n", encoding="utf-8")
    (repo / "lib.rs").write_text("pub fn inc(x: i32) -> i32 { x - 1 }\n", encoding="utf-8")
    (repo / "app.mjs").write_text("export function inc(x) { return x - 1; }\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    # Unsupported extension returns unsupported before touching Docker
    f_md = Finding(id="f-md", path="README.md", title="t", content="c", regression_test_code="test")
    assert verify_finding_regression_in_docker(repo, f_md)["status"] == "unsupported"

    # Docker runtime missing image exit 125 -> unavailable
    f_go = Finding(
        id="f-go",
        path="calc.go",
        title="t",
        content="c",
        patch_diff="--- a/../escape.go\n+++ b/../escape.go\n@@ -1,1 +1,1 @@\n-a\n+b\n",
        regression_test_code="package main\nimport \"testing\"\nfunc TestAdd(t *testing.T) { t.Fatal(\"boom\") }\n",
        anchor=AnchorResult(anchored=True, resolved_path="calc.go"),
    )
    with (
        patch("veripr.regression_runner.is_sandbox_disabled_on_public_deploy", return_value=False),
        patch("veripr.regression_runner.docker_daemon_available", return_value=(True, "mock")),
        patch("veripr.regression_runner._run_docker_command", return_value=(125, "Unable to find image")),
    ):
        res_unavail = verify_finding_regression_in_docker(repo, f_go)
        assert res_unavail["status"] == "unavailable"

    # Traversal patch rejected for Go just like Python
    with (
        patch("veripr.regression_runner.is_sandbox_disabled_on_public_deploy", return_value=False),
        patch("veripr.regression_runner.docker_daemon_available", return_value=(True, "mock")),
        patch("veripr.regression_runner._run_docker_command", return_value=(1, "FAIL TestAdd")),
    ):
        res_rej = verify_finding_regression_in_docker(repo, f_go)
        assert res_rej["status"] == "rejected_unsafe_patch"

    # Go/TS/Rust/JS verify hardened --network=none and offline flags when building docker run cmd
    seen_cmds: list[list[str]] = []

    def _fake_subproc(cmd, **kwargs):
        if cmd and cmd[0] == "docker":
            seen_cmds.append(list(cmd))
            return SimpleNamespace(returncode=1, stdout="ERR_MODULE_NOT_FOUND", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    f_ts = Finding(
        id="f-ts",
        path="mod.ts",
        title="t",
        content="c",
        regression_test_code="import assert from 'node:assert'; assert.equal(1, 2);",
        anchor=AnchorResult(anchored=True, resolved_path="mod.ts"),
    )
    with (
        patch("veripr.regression_runner.is_sandbox_disabled_on_public_deploy", return_value=False),
        patch("veripr.regression_runner.docker_daemon_available", return_value=(True, "mock")),
        patch("veripr.regression_runner.subprocess.run", side_effect=_fake_subproc),
    ):
        res_ts = verify_finding_regression_in_docker(repo, f_ts)
        assert res_ts["status"] == "unsupported"
        assert seen_cmds and "--network=none" in seen_cmds[0]
        assert "--experimental-strip-types" in seen_cmds[0]

    # Go command carries GOPROXY=off and --network=none
    seen_cmds.clear()
    with (
        patch("veripr.regression_runner.is_sandbox_disabled_on_public_deploy", return_value=False),
        patch("veripr.regression_runner.docker_daemon_available", return_value=(True, "mock")),
        patch("veripr.regression_runner.subprocess.run", side_effect=_fake_subproc),
    ):
        res_go = verify_finding_regression_in_docker(repo, f_go)
        assert res_go["status"] == "rejected_unsafe_patch"
        assert seen_cmds and "--network=none" in seen_cmds[0]
        assert "GOPROXY=off" in seen_cmds[0]


def test_multilanguage_sandbox_commands_and_fail_closed_exit_125(tmp_path: Path) -> None:
    repo = tmp_path / "sb_repo"
    _init_git_repo(repo)
    (repo / "calc.go").write_text("package main\nfunc F() int { return 1 }\n", encoding="utf-8")
    (repo / "calc_test.go").write_text("package main\nimport \"testing\"\nfunc TestF(t *testing.T) {}\n", encoding="utf-8")
    (repo / "lib.rs").write_text("pub fn f() -> i32 { 1 }\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    go_patch = (
        "diff --git a/calc.go b/calc.go\n"
        "--- a/calc.go\n"
        "+++ b/calc.go\n"
        "@@ -1,2 +1,2 @@\n"
        " package main\n"
        "-func F() int { return 1 }\n"
        "+func F() int { return 2 }\n"
    )
    f_go = Finding(
        id="sb-go",
        path="calc.go",
        title="go change",
        content="change",
        patch_diff=go_patch,
        anchor=AnchorResult(anchored=True, resolved_path="calc.go"),
    )
    real_run = subprocess.run
    docker_cmds: list[list[str]] = []

    def _run_go_125(cmd, *args, **kwargs):
        if cmd and cmd[0] == "docker":
            docker_cmds.append(list(cmd))
            return SimpleNamespace(returncode=125, stdout="", stderr="image missing")
        return real_run(cmd, *args, **kwargs)

    with (
        patch("veripr.sandbox.is_sandbox_disabled_on_public_deploy", return_value=False),
        patch("veripr.sandbox.docker_daemon_available", return_value=(True, "mock")),
        patch("veripr.sandbox.subprocess.run", side_effect=_run_go_125),
    ):
        res_go = verify_patch_in_sandbox(repo, f_go)
        assert res_go.verification_status == "unverified"
        assert res_go.ok is False
        assert docker_cmds and "--network=none" in docker_cmds[0]
        assert "GOPROXY=off" in docker_cmds[0]
        assert "go" in docker_cmds[0] and "vet" in docker_cmds[0]

    rs_patch = (
        "diff --git a/lib.rs b/lib.rs\n"
        "--- a/lib.rs\n"
        "+++ b/lib.rs\n"
        "@@ -1 +1 @@\n"
        "-pub fn f() -> i32 { 1 }\n"
        "+pub fn f() -> i32 { 2 }\n"
    )
    f_rs = Finding(
        id="sb-rs",
        path="lib.rs",
        title="rs change",
        content="change",
        patch_diff=rs_patch,
        anchor=AnchorResult(anchored=True, resolved_path="lib.rs"),
    )
    docker_cmds.clear()

    def _run_rs_ok(cmd, *args, **kwargs):
        if cmd and cmd[0] == "docker":
            docker_cmds.append(list(cmd))
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return real_run(cmd, *args, **kwargs)

    with (
        patch("veripr.sandbox.is_sandbox_disabled_on_public_deploy", return_value=False),
        patch("veripr.sandbox.docker_daemon_available", return_value=(True, "mock")),
        patch("veripr.sandbox.subprocess.run", side_effect=_run_rs_ok),
    ):
        res_rs = verify_patch_in_sandbox(repo, f_rs)
        assert res_rs.ok is True
        assert res_rs.verification_status == "partially_verified"
        assert docker_cmds and "--network=none" in docker_cmds[0]
        assert "rustc" in docker_cmds[0]


def test_fit_calibration_profile_strictly_excludes_non_dev_splits(tmp_path: Path) -> None:
    rep = tmp_path / "sample_report.json"
    rep.write_text(
        json.dumps(
            {
                "case_results": [
                    {
                        "id": "dev_1",
                        "split": "dev",
                        "veripr": {
                            "emitted": [
                                {"id": "f1", "existing_code": "a", "confidence": 0.9, "evidence_tier": "confirmed_bug", "matched_adjudicated_bug": True},
                                {"id": "f2", "existing_code": "b", "faithfulness": 0.4, "evidence_tier": "plausible_risk", "matched_adjudicated_bug": False},
                            ]
                        },
                    },
                    {
                        "id": "held_1",
                        "split": "held_out",
                        "veripr": {"emitted": [{"id": "f3", "existing_code": "c", "confidence": 0.99, "matched_adjudicated_bug": True}]},
                    },
                    {
                        "id": "fresh_1",
                        "split": "fresh_eval",
                        "veripr": {"emitted": [{"id": "f4", "existing_code": "d", "confidence": 0.1, "matched_adjudicated_bug": False}]},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    prof = fit_calibration_profile_from_reports([rep], num_bins=4)
    assert prof["sample_count"] == 2
    assert prof["excluded_non_dev_cases"] == 2
    assert prof["real_confidence_count"] == 1
    assert prof["faithfulness_proxy_count"] == 1
    assert "dev_split_only" in prof["fit_source"]

    disk_prof = load_calibration_profile()
    assert disk_prof is not None
    assert disk_prof["sample_count"] == 20
    assert disk_prof["excluded_non_dev_cases"] > 0
    assert "dev_split_only" in disk_prof["fit_source"]
