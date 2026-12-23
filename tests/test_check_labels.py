from __future__ import annotations

from pathlib import Path

from veripr import evaluation
from veripr.cli import _print_run_report
from veripr.models import AnchorResult, DiffFile, EvalVerdict, Finding, ReviewMetrics, ReviewRun
from veripr.reporting import render_export_html, render_export_sarif


def _sample_finding(fid: str = "f-001") -> Finding:
    return Finding(
        id=fid,
        path="app/service.py",
        title="Unparameterized SQL query",
        content="Query interpolates `user_id` directly into SQL string.",
        category="security",
        severity="high",
        rule_matched="security_api.md",
        existing_code="cur.execute(f'SELECT * FROM users WHERE id={user_id}')",
        suggestion_code="cur.execute('SELECT * FROM users WHERE id=%s', (user_id,))",
        citations=["obs-000001"],
        anchor=AnchorResult(
            anchored=True,
            anchor_side="new_hunk",
            resolved_path="app/service.py",
            start_line=10,
            end_line=10,
        ),
        status="verified",
    )


def _sample_diff() -> DiffFile:
    return DiffFile(
        old_path="app/service.py",
        new_path="app/service.py",
        raw_diff="+cur.execute(f'SELECT * FROM users WHERE id={user_id}')",
    )


def test_evaluate_finding_check_label_turing(monkeypatch) -> None:
    monkeypatch.setattr(evaluation, "_select_eval_engine", lambda: ("turing", "turing_flash", False))

    def _fake_metric(eval_name: str, *, engine: str, model, augment: bool, **kwargs):
        if eval_name == "contradiction_detection":
            return 1.0, True, "no contradiction", "local"
        if engine == "turing":
            return 0.92, True, "grounded via turing", "turing"
        return 0.88, True, "faithful local", "local"

    monkeypatch.setattr(evaluation, "_run_fi_metric", _fake_metric)
    verdict = evaluation.evaluate_finding(
        _sample_finding(),
        _sample_diff(),
        "cur.execute(f'SELECT * FROM users WHERE id={user_id}')",
        _sample_finding().anchor,
        citation_valid=True,
    )
    assert verdict.turing_used is True
    assert verdict.check_label == "turing"
    assert verdict.details["check_label"] == "turing"
    assert verdict.verification_status == "verified"


def test_evaluate_finding_check_label_local_fallback(monkeypatch) -> None:
    monkeypatch.setattr(evaluation, "_select_eval_engine", lambda: ("turing", "turing_flash", False))

    def _fake_metric_fallback(eval_name: str, *, engine: str, model, augment: bool, **kwargs):
        if eval_name == "contradiction_detection":
            return 1.0, True, "no contradiction", "local"
        if engine == "turing":
            return 0.80, True, "fallback(local) 429 rate limit", "local"
        return 0.82, True, "faithful local", "local"

    monkeypatch.setattr(evaluation, "_run_fi_metric", _fake_metric_fallback)
    verdict = evaluation.evaluate_finding(
        _sample_finding(),
        _sample_diff(),
        "cur.execute(f'SELECT * FROM users WHERE id={user_id}')",
        _sample_finding().anchor,
        citation_valid=True,
    )
    assert verdict.turing_used is False
    assert verdict.check_label == "local fallback"
    assert verdict.details["check_label"] == "local fallback"
    assert verdict.verification_status == "partially_verified"


def test_evaluate_finding_check_label_local_without_fi_keys(monkeypatch) -> None:
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setattr(evaluation, "_select_eval_engine", lambda: ("local", None, False))

    def _fake_local(eval_name: str, *, engine: str, model, augment: bool, **kwargs):
        return 0.85, True, "local ok", "local"

    monkeypatch.setattr(evaluation, "_run_fi_metric", _fake_local)
    verdict = evaluation.evaluate_finding(
        _sample_finding(),
        _sample_diff(),
        "cur.execute(f'SELECT * FROM users WHERE id={user_id}')",
        _sample_finding().anchor,
        citation_valid=True,
    )
    assert verdict.check_label == "local fallback"
    assert verdict.details["check_label"] == "local fallback"


def test_evaluate_finding_check_label_unverified_on_error(monkeypatch) -> None:
    monkeypatch.setattr(evaluation, "_select_eval_engine", lambda: ("turing", "turing_flash", False))

    def _boom(*args, **kwargs):
        raise RuntimeError("evaluator down")

    monkeypatch.setattr(evaluation, "_run_fi_metric", _boom)
    verdict = evaluation.evaluate_finding(
        _sample_finding(),
        _sample_diff(),
        "cur.execute(f'SELECT * FROM users WHERE id={user_id}')",
        _sample_finding().anchor,
        citation_valid=True,
    )
    assert verdict.passed is False
    assert verdict.verification_status == "unavailable"
    assert verdict.check_label == "unverified"
    assert verdict.details["check_label"] == "unverified"


def test_check_label_in_cli_sarif_and_html(capsys, tmp_path: Path) -> None:
    f_turing = _sample_finding("f-001")
    f_turing.eval_verdict = EvalVerdict(
        faithfulness_score=0.91,
        engine="turing",
        passed=True,
        verification_status="verified",
        check_label="turing",
        turing_used=True,
    )
    f_local = _sample_finding("f-002")
    f_local.eval_verdict = EvalVerdict(
        faithfulness_score=0.77,
        engine="local",
        passed=True,
        verification_status="partially_verified",
        check_label="local fallback",
        turing_used=False,
    )
    f_unv = _sample_finding("f-003")
    f_unv.status = "quarantined_eval"
    f_unv.eval_verdict = EvalVerdict(
        faithfulness_score=0.0,
        engine="turing",
        passed=False,
        verification_status="unavailable",
        check_label="unverified",
        turing_used=False,
    )
    run = ReviewRun(
        run_id="run_labels",
        repo_path=str(tmp_path),
        target_label="workspace",
        created_at="2026-12-23T00:00:00+00:00",
        model="gemini-3.5-flash-lite",
        findings=[f_turing, f_local, f_unv],
        metrics=ReviewMetrics(total_candidates=3, verified_count=2),
    )

    _print_run_report(run)
    stdout = capsys.readouterr().out
    assert "Check: turing" in stdout
    assert "Check: local fallback" in stdout
    assert "Check: unverified" in stdout

    sarif = render_export_sarif(run)
    results = sarif["runs"][0]["results"]  # type: ignore[index]
    assert [r["properties"]["check_label"] for r in results] == ["turing", "local fallback"]

    static_dir = Path(__file__).resolve().parent.parent / "veripr" / "web"
    html_out = render_export_html(run, static_dir)
    assert "check: turing" in html_out
    assert "check: local fallback" in html_out
    assert "check: unverified" in html_out


def test_turing_429_rate_limit_parses_reset_at_and_caches_cooldown(monkeypatch) -> None:
    evaluation._reset_turing_rate_limit_cache()
    monkeypatch.setattr(evaluation, "_select_eval_engine", lambda: ("turing", "turing_flash", False))

    cloud_calls = 0

    class _FakeRes:
        def __init__(self, status: str, score: float, reason: str, error: str | None = None):
            self.status = status
            self.score = score
            self.passed = score >= 0.5
            self.reason = reason
            self.error = error

    def _fake_fi_eval(eval_name=None, **kwargs):
        nonlocal cloud_calls
        if kwargs.get("engine") == "turing":
            cloud_calls += 1
            return _FakeRes(
                "failed",
                0.0,
                "",
                'Error in evaluation: 429, response: {"type":"rate_limit","reset_at":"2026-12-23T13:43:46.585613+00:00"}',
            )
        return _FakeRes("completed", 0.72, "local ok")

    monkeypatch.setattr("fi.evals.evaluate", _fake_fi_eval)
    try:
        v1 = evaluation.evaluate_finding(
            _sample_finding("f-rl-1"),
            _sample_diff(),
            "cur.execute(f'SELECT * FROM users WHERE id={user_id}')",
            _sample_finding().anchor,
            citation_valid=True,
        )
        first_count = cloud_calls
        v2 = evaluation.evaluate_finding(
            _sample_finding("f-rl-2"),
            _sample_diff(),
            "cur.execute(f'SELECT * FROM users WHERE id={user_id}')",
            _sample_finding().anchor,
            citation_valid=True,
        )
        assert v1.check_label == "local fallback"
        assert v1.details["turing_rate_limited"] is True
        assert "2026-12-23T13:43:46.585613+00:00" in v1.fallback_reason
        assert v2.check_label == "local fallback"
        assert cloud_calls == first_count
    finally:
        evaluation._reset_turing_rate_limit_cache()


def test_eval_finding_emits_fi_eval_span_attributes(monkeypatch) -> None:
    from veripr.telemetry import flush_telemetry, get_recorder

    monkeypatch.setattr(evaluation, "_select_eval_engine", lambda: ("turing", "turing_flash", False))
    monkeypatch.setattr(
        evaluation,
        "_run_fi_metric",
        lambda eval_name, *, engine, model, augment, **kwargs: (0.91, True, "ok", "turing" if engine == "turing" else "local"),
    )
    evaluation.evaluate_finding(
        _sample_finding("f-span-1"),
        _sample_diff(),
        "cur.execute(f'SELECT * FROM users WHERE id={user_id}')",
        _sample_finding().anchor,
        citation_valid=True,
    )
    flush_telemetry()
    matching = [s for s in get_recorder()._spans if s.name == "eval.finding" and s.attributes.get("finding.id") == "f-span-1"]
    assert matching
    attrs = matching[-1].attributes
    assert attrs["fi.eval.check_label"] == "turing"
    assert attrs["fi.eval.turing_used"] is True
    assert attrs["fi.eval.rate_limited"] is False
    assert "fi.eval.faithfulness" in attrs
    assert "fi.eval.groundedness" in attrs
