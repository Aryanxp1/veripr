from __future__ import annotations

from pathlib import Path

from veripr.models import DiffFile, ReviewMetrics, ReviewRun
from veripr.rules import TeamRuleEngine
from veripr.memory import VeriPRMemoryStore


def test_team_rule_engine_glob_and_security_sniffer() -> None:
    engine = TeamRuleEngine()
    py_df = DiffFile(old_path="pkg/helper.py", new_path="pkg/helper.py", raw_diff="+return 1")
    rname, _ = engine.resolve_for_file(py_df)
    assert rname == "python.md"

    sniffed_df = DiffFile(
        old_path="pkg/handler.py",
        new_path="pkg/handler.py",
        raw_diff='+@app.post("/users")\n+db.execute(f"SELECT * FROM users")',
    )
    rname2, text2 = engine.resolve_for_file(sniffed_df)
    assert rname2 == "python.md+security_api.md"
    assert "Authentication" in text2 or "authentication" in text2

    ts_df = DiffFile(old_path="web/app.tsx", new_path="web/app.tsx")
    rname3, _ = engine.resolve_for_file(ts_df)
    assert rname3 == "typescript.md"


def test_memory_store_persists_runs_and_dismissals(tmp_path: Path) -> None:
    store = VeriPRMemoryStore(tmp_path / "test.db")
    run = ReviewRun(
        run_id="run_test_001",
        repo_path=str(tmp_path),
        target_label="workspace",
        created_at="2026-12-22T00:00:00Z",
        model="test-model",
        metrics=ReviewMetrics(files_changed=1, verified_count=1),
    )
    store.save_run(run)
    loaded = store.get_run("run_test_001")
    assert loaded is not None
    assert loaded.run_id == "run_test_001"

    store.record_feedback(
        repo_path=str(tmp_path),
        path="app.py",
        title="Noisy lint",
        existing_code="x = 1",
        decision="rejected",
        rule_matched="default.md",
        reason="Intentional pattern",
    )
    fps = store.dismissed_fingerprints(str(tmp_path))
    assert store.fingerprint("app.py", "Noisy lint", "x = 1") in fps
    assert len(store.recent_feedback_notes(str(tmp_path))) == 1
