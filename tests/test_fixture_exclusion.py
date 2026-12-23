from __future__ import annotations

import json
from pathlib import Path

from veripr.benchmark import _run_original_repo_tests_in_docker
from veripr.sandbox import _find_targeted_tests


def test_find_targeted_tests_excludes_fixture_dirs(tmp_path: Path) -> None:
    (tmp_path / "tests" / "data" / "cases").mkdir(parents=True)
    (tmp_path / "tests" / "fixtures").mkdir(parents=True)
    (tmp_path / "tests" / "unit").mkdir(parents=True)

    (tmp_path / "tests" / "data" / "cases" / "test_orders.py").write_text("assert False\n", encoding="utf-8")
    (tmp_path / "tests" / "fixtures" / "test_orders.py").write_text("assert False\n", encoding="utf-8")
    (tmp_path / "tests" / "unit" / "test_orders.py").write_text("def test_ok(): pass\n", encoding="utf-8")

    found = _find_targeted_tests(tmp_path, "src/orders.py")
    assert found == ["tests/unit/test_orders.py"]


def test_original_repo_test_runner_excludes_fixtures_and_reports_unsupported(tmp_path: Path) -> None:
    (tmp_path / "tests" / "data" / "cases").mkdir(parents=True)
    (tmp_path / "tests" / "data" / "cases" / "preview_long_dict_values.py").write_text("x = 1\n", encoding="utf-8")

    res_fx = _run_original_repo_tests_in_docker(
        tmp_path,
        ["tests/data/cases/preview_long_dict_values.py"],
        repo_slug="psf/black",
    )
    assert res_fx["status"] == "skipped_no_tests"
    assert res_fx["tests"] == []

    res_gpu = _run_original_repo_tests_in_docker(
        tmp_path,
        ["tests/kernels/moe/test_moe_weight_loading_padded.py"],
        repo_slug="vllm-project/vllm",
    )
    assert res_gpu["status"] == "skipped_env_unsupported"
    assert "CUDA" in res_gpu["detail"]


def test_ground_truth_distinguishes_auto_metadata_and_adjudication() -> None:
    root = Path(__file__).resolve().parent.parent
    cases = json.loads((root / "benchmarks" / "real_public_prs.json").read_text(encoding="utf-8"))
    assert len(cases) == 24
    for c in cases:
        assert "auto_extracted_fix_metadata" in c
        assert c["auto_extracted_fix_metadata"]["method"] == "fix_pr_diff_hunk_extraction"
        assert c["adjudication_status"] in {"unadjudicated", "adjudicated"}
        for tf in c.get("fix_test_files", []):
            segs = {s.lower() for s in tf.replace("\\", "/").split("/")}
            assert not (segs & {"data", "fixtures", "cases", "testdata", "samples", "mocks", "snapshots"}), tf
