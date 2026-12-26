from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from veripr.benchmark import run_public_pr_benchmark
from veripr.calibration import (
    calibrate_confidence,
    compute_calibration_metrics,
    fit_dev_calibrator,
    load_calibration_profile,
)
from veripr.dependency_context import extract_changed_symbol_impact, trace_symbol_impact_detail
from veripr.diff_parser import parse_unified_diff
from veripr.models import Finding
from veripr.regression_runner import verify_finding_regression_in_docker
from veripr.rules import TeamRuleEngine
from veripr.tools import ObservationLedger, RepoToolchain


def _init_mini_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_dir), check=True, capture_output=True)
    (repo_dir / "pkg").mkdir()
    (repo_dir / "tests").mkdir()
    (repo_dir / "fixtures").mkdir()
    (repo_dir / "pkg" / "math_util.py").write_text(
        "def helper(x):\n    return x * 2\n\ndef compute_total(items):\n    return sum(helper(i) for i in items)\n",
        encoding="utf-8",
    )
    (repo_dir / "pkg" / "caller.py").write_text(
        "from pkg.math_util import compute_total\n\ndef invoice(items):\n    return compute_total(items)\n",
        encoding="utf-8",
    )
    (repo_dir / "tests" / "test_math_util.py").write_text(
        "from pkg.math_util import compute_total\n\ndef test_total():\n    assert compute_total([1, 2]) == 6\n",
        encoding="utf-8",
    )
    (repo_dir / "fixtures" / "sample_fixture.py").write_text(
        "def demo():\n    return compute_total([0])\n",
        encoding="utf-8",
    )
    (repo_dir / ".env").write_text("SECRET=compute_total\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo_dir), check=True, capture_output=True)


def test_dependency_context_traces_callers_callees_and_tests_excluding_fixtures(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_mini_repo(repo)
    detail = trace_symbol_impact_detail(repo, "pkg/math_util.py", "compute_total")
    assert detail["definition"] == "pkg/math_util.py:4-5"
    assert "helper" in detail["callees"]
    assert any("pkg/caller.py" in str(c) for c in detail["callers"])
    assert "tests/test_math_util.py" in detail["related_tests"]
    assert not any("fixtures/" in str(c) for c in detail["callers"])
    assert not any(".env" in str(c) for c in detail["callers"])

    diff = (
        "--- a/pkg/math_util.py\n"
        "+++ b/pkg/math_util.py\n"
        "@@ -4,2 +4,2 @@\n"
        "-def compute_total(items):\n"
        "-    return sum(helper(i) for i in items)\n"
        "+def compute_total(items):\n"
        "+    return sum(helper(i) for i in items) + 1\n"
    )
    dfs = parse_unified_diff(diff)
    impact_map = extract_changed_symbol_impact(repo, dfs)
    assert "compute_total" in impact_map
    assert "callees:" in impact_map
    assert "callers:" in impact_map
    assert "tests:" in impact_map

    ledger = ObservationLedger()
    tc = RepoToolchain(repo, dfs, TeamRuleEngine(), ledger)
    out = tc.trace_symbol_impact("pkg/math_util.py", "compute_total")
    assert out.startswith("[[obs-")
    assert "pkg/caller.py" in out
    assert len(ledger.all_records()) == 1
    assert ledger.all_records()[0].tool_name == "trace_symbol_impact"


def test_regression_runner_fails_closed_when_docker_unavailable_or_public(tmp_path: Path) -> None:
    finding_empty = Finding(
        id="f-001", path="a.py", title="t", content="c", existing_code="x = 1", regression_test_code=""
    )
    r_empty = verify_finding_regression_in_docker(tmp_path, finding_empty)
    assert r_empty["status"] == "not_run"

    finding = Finding(
        id="f-002",
        path="a.py",
        title="t",
        content="c",
        existing_code="x = 1",
        regression_test_code="def test_repro():\n    assert False\n",
    )
    with patch("veripr.regression_runner.is_sandbox_disabled_on_public_deploy", return_value=True):
        r_pub = verify_finding_regression_in_docker(tmp_path, finding)
        assert r_pub["status"] == "unavailable"

    with patch("veripr.regression_runner.is_sandbox_disabled_on_public_deploy", return_value=False):
        with patch("veripr.regression_runner.docker_daemon_available", return_value=(False, "daemon offline")):
            r_off = verify_finding_regression_in_docker(tmp_path, finding)
            assert r_off["status"] == "unavailable"
            assert "daemon offline" in r_off["detail"]


def test_calibration_metrics_and_dev_only_isotonic_profile() -> None:
    m = compute_calibration_metrics([(0.9, 1), (0.8, 1), (0.2, 0), (0.7, 0)], num_bins=2)
    assert m["count"] == 4
    expected_brier = round(((0.1**2) + (0.2**2) + (0.2**2) + (0.7**2)) / 4, 4)
    assert m["brier_score"] == expected_brier
    assert m["precision"] == pytest.approx(2 / 3, abs=1e-3)
    assert m["recall"] == 1.0
    assert m["fpr"] == 0.5
    assert 0.0 <= m["ece"] <= 1.0

    dev_rows = [
        {"confidence": 0.9, "evidence_tier": "confirmed_bug", "label": 1},
        {"confidence": 0.85, "evidence_tier": "confirmed_bug", "label": 1},
        {"confidence": 0.8, "evidence_tier": "confirmed_bug", "label": 0},
        {"confidence": 0.4, "evidence_tier": "plausible_risk", "label": 1},
        {"confidence": 0.3, "evidence_tier": "speculative", "label": 0},
        {"confidence": 0.2, "evidence_tier": "speculative", "label": 0},
    ]
    prof = fit_dev_calibrator(dev_rows, num_bins=4)
    probs = [b["calibrated_prob"] for b in prof["isotonic_bins"]]
    assert probs == sorted(probs)
    assert calibrate_confidence(0.5, "reproduced_regression", prof) >= 0.9
    assert calibrate_confidence(0.6, "plausible_risk", None) == 0.6

    disk_prof = load_calibration_profile()
    assert disk_prof is not None
    assert "dev_split" in str(disk_prof.get("fit_source", ""))
    assert disk_prof["sample_count"] >= 3


def test_benchmark_emits_calibration_and_evidence_tiers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setenv("TRAJECTDB_OTLP_ENABLED", "0")
    diff_path = tmp_path / "mini.diff"
    diff_text = (
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,2 +1,3 @@\n"
        " def parse(x):\n"
        "+    return int(x)\n"
        "     pass\n"
    )
    diff_path.write_text(diff_text, encoding="utf-8")
    ds_path = tmp_path / "ds.json"
    adj_path = tmp_path / "adj.json"
    case = {
        "id": "mini_case_1",
        "repo": "org/repo",
        "bug_pr_number": 1,
        "bug_pr_url": "https://example.com/1",
        "fix_pr_number": 2,
        "fix_pr_url": "https://example.com/2",
        "bug_summary": "int(x) raises ValueError on non-numeric input",
        "primary_target_path": "app.py",
        "fix_changed_files": ["app.py"],
        "fix_changed_functions": ["parse"],
        "fix_changed_line_ranges": {"app.py": [[1, 3]]},
        "bug_keywords": ["int", "valueerror"],
        "diff_file": str(diff_path),
        "ground_truth_validated": True,
    }
    ds_path.write_text(json.dumps([case]), encoding="utf-8")
    adj_path.write_text(
        json.dumps(
            {
                "cases": {
                    "mini_case_1": {
                        "adjudication_status": "adjudicated",
                        "split": "held_out",
                        "detectable_from_pr_diff": "yes",
                        "bug_commit_target_paths": ["app.py"],
                        "bug_commit_target_symbols": ["parse"],
                        "bug_commit_line_ranges": {"app.py": [[1, 3]]},
                        "adjudicated_keywords": ["int", "valueerror"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    class FakeBackend:
        def __init__(self) -> None:
            self.calls = 0

        def create_completion(self, *, model, messages, tools=None, temperature=0.0):
            self.calls += 1
            if tools is None:
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content='{"findings": []}', tool_calls=[]))],
                    usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                )
            if self.calls == 1:
                tc = SimpleNamespace(
                    id="tc1",
                    function=SimpleNamespace(
                        name="submit_finding",
                        arguments=json.dumps(
                            {
                                "path": "app.py",
                                "title": "int(x) raises ValueError on non-numeric input",
                                "content": "Calling `int(x)` without validation raises ValueError.",
                                "existing_code": "    return int(x)",
                                "citations": ["obs-000001"],
                                "evidence_tier": "confirmed_bug",
                                "confidence": 0.85,
                                "behavioral_contract": "parse must handle non-numeric input safely",
                            }
                        ),
                    ),
                )
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))],
                    usage=SimpleNamespace(prompt_tokens=20, completion_tokens=15, total_tokens=35),
                )
            tc = SimpleNamespace(
                id="tc2",
                function=SimpleNamespace(name="task_done", arguments='{"summary_markdown": "done [[obs-000001]]"}'),
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

    with patch("veripr.agent.VeriPRAgent._fact_check_findings", return_value=({}, 0, 0, 0, True, "")):
        report = run_public_pr_benchmark(
            dataset_path=ds_path,
            adjudications_path=adj_path,
            backend=FakeBackend(),
            model="fake-model",
        )
    assert report["calibration"]["raw"]["count"] == 1
    assert report["calibration"]["calibrated"]["count"] == 1
    assert report["calibration"]["raw"]["brier_score"] is not None
    assert "confirmed_bug" in report["calibration"]["by_evidence_tier"]
    assert report["regression_verification_counts"].get("not_run", 0) == 1
    emitted = report["case_results"][0]["veripr"]["emitted"][0]
    assert emitted["evidence_tier"] == "confirmed_bug"
    assert emitted["confidence"] == 0.85
    assert 0.0 <= emitted["calibrated_confidence"] <= 1.0
