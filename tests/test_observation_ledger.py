from __future__ import annotations

from pathlib import Path

from veripr.models import DiffFile
from veripr.rules import TeamRuleEngine
from veripr.tools import ObservationLedger, RepoToolchain


def test_observation_ledger_rejects_fabricated_or_failed_citations() -> None:
    ledger = ObservationLedger()
    ok_rec = ledger.record("read_repo_file", "app.py:1-10", "Read 10 lines", "def foo(): pass")
    bad_rec = ledger.record("read_repo_file", "missing.py", "Not found", ok=False, error_class="not_found")

    valid, ids, _ = ledger.validate_citations([ok_rec.obs_id], f"Confirmed in [[{ok_rec.obs_id}]].")
    assert valid is True
    assert ids == [ok_rec.obs_id]

    fake_ok, _, reason_fake = ledger.validate_citations(["obs-000999"], "Claim")
    assert fake_ok is False
    assert "does not exist" in reason_fake

    fail_ok, _, reason_fail = ledger.validate_citations([bad_rec.obs_id], "Claim")
    assert fail_ok is False
    assert "failed" in reason_fail

    mal_ok, _, reason_mal = ledger.validate_citations([ok_rec.obs_id], "Bad [[obs-abc]] tag")
    assert mal_ok is False
    assert "malformed" in reason_mal


def test_repo_toolchain_blocks_path_traversal(tmp_path: Path) -> None:
    (tmp_path / "safe.py").write_text("x = 1\n", encoding="utf-8")
    ledger = ObservationLedger()
    rules = TeamRuleEngine()
    tc = RepoToolchain(tmp_path, [DiffFile(old_path="safe.py", new_path="safe.py")], rules, ledger)

    safe_out = tc.read_repo_file("safe.py", 1, 5)
    assert "x = 1" in safe_out

    escape_out = tc.read_repo_file("../../etc/passwd", 1, 5)
    assert "escapes repository root" in escape_out
    assert ledger.all_records()[-1].ok is False
