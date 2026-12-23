from __future__ import annotations

import json
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from veripr.cli import main as cli_main
from veripr.memory import VeriPRMemoryStore
from veripr.models import AnchorResult, EvalVerdict, Finding, ReviewMetrics, ReviewRun
from veripr.reporting import render_export_sarif, should_fail_ci
from veripr.rules import TeamRuleEngine, scaffold_repo_rules
from veripr.server import create_app


def _sample_run(repo_path: str) -> ReviewRun:
    return ReviewRun(
        run_id="run_sarif_1",
        repo_path=repo_path,
        target_label="workspace vs HEAD",
        created_at="2026-12-23T06:00:00Z",
        model="gemini-3.5-flash-lite",
        trace_id="0123456789abcdef0123456789abcdef",
        findings=[
            Finding(
                id="f-real-high",
                path="api/orders.py",
                title="SQL injection via f-string query",
                content="Interpolated org_slug allows SQL injection [[obs-000001]].",
                category="security",
                severity="high",
                rule_matched="security_api.md",
                existing_code='query = f"SELECT * FROM orders WHERE org = \'{org_slug}\'"',
                suggestion_code='query = "SELECT * FROM orders WHERE org = ?"',
                citations=["obs-000001"],
                anchor=AnchorResult(
                    anchored=True,
                    anchor_side="new_hunk",
                    resolved_path="api/orders.py",
                    start_line=14,
                    end_line=14,
                ),
                eval_verdict=EvalVerdict(
                    faithfulness_score=0.94,
                    groundedness_score=0.98,
                    citation_valid=True,
                    passed=True,
                    engine="turing",
                ),
                status="verified",
            ),
            Finding(
                id="f-hallucinated-critical",
                path="api/orders.py",
                title="Fake critical RCE in nonexistent helper",
                content="Hallucinated claim.",
                category="security",
                severity="critical",
                status="quarantined_ungrounded",
                filter_reason="quoted snippet not found",
            ),
        ],
        metrics=ReviewMetrics(
            files_changed=1,
            total_candidates=2,
            verified_count=1,
            quarantined_ungrounded=1,
            avg_faithfulness=0.94,
        ),
    )


def test_sarif_export_excludes_quarantined_and_ci_gate_works(tmp_path: Path) -> None:
    run = _sample_run(str(tmp_path))

    # SARIF 2.1.0 contains ONLY verified findings (hallucinations never pollute GitHub Code Scanning)
    sarif = render_export_sarif(run)
    assert sarif["version"] == "2.1.0"
    sarif_run = sarif["runs"][0]  # type: ignore[index]
    assert sarif_run["tool"]["driver"]["name"] == "VeriPR"
    results = sarif_run["results"]
    assert len(results) == 1
    assert results[0]["ruleId"] == "veripr/security/security_api.md"
    assert results[0]["level"] == "error"
    loc = results[0]["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"] == "api/orders.py"
    assert loc["region"]["startLine"] == 14
    assert results[0]["properties"]["trace_id"] == "0123456789abcdef0123456789abcdef"

    # CI gate strictly evaluates verified findings:
    # Even though a quarantined finding has severity="critical", --fail-on critical MUST NOT trip!
    fail_crit, trig_crit = should_fail_ci(run, "critical")
    assert fail_crit is False
    assert trig_crit == []

    # Verified high finding DOES trip --fail-on high and --fail-on medium
    fail_high, trig_high = should_fail_ci(run, "high")
    assert fail_high is True
    assert [f.id for f in trig_high] == ["f-real-high"]


def test_veripr_init_rules_api_memory_api_and_sarif_endpoint(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "team_repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)

    # 1. veripr init scaffolds .veripr/ additively and idempotently
    rc1 = cli_main(["init", "--repo", str(repo), "--json"])
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert ".veripr/rules.json" in out1["created"]
    assert any(p.endswith("security_api.md") for p in out1["created"])

    custom_rule = repo / ".veripr" / "rules" / "security_api.md"
    custom_rule.write_text("# Custom Team Rule\nNever disable CSRF.\n", encoding="utf-8")

    # Second run without --force preserves customized files
    rc2 = cli_main(["init", "--repo", str(repo), "--json"])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert ".veripr/rules/security_api.md" in out2["skipped"]
    assert "Never disable CSRF." in custom_rule.read_text(encoding="utf-8")

    # 2. TeamRuleEngine.describe_rules loads custom repo rules
    desc = TeamRuleEngine(repo).describe_rules()
    assert desc["is_repo_custom"] is True
    sec_doc = next(d for d in desc["rules"] if d["name"] == "security_api.md")  # type: ignore[union-attr]
    assert "Never disable CSRF." in sec_doc["content"]

    # 3. Server APIs: /api/rules, /api/memory/feedback, /api/runs/{id}/export.sarif, /api/health
    db_path = tmp_path / "enterprise.db"
    store = VeriPRMemoryStore(db_path)
    run = _sample_run(str(repo))
    store.save_run(run)
    store.record_feedback(
        repo_path=str(repo),
        path="api/orders.py",
        title="Noisy style nit",
        existing_code="x = 1",
        decision="rejected",
        rule_matched="default.md",
        reason="Intentional pattern for legacy clients",
    )

    client = TestClient(create_app(db_path=db_path))

    health = client.get("/api/health").json()
    assert "cloud_restricted" in health
    assert "has_github_token" in health

    repo_id = store.repo_id_for_path(str(repo))
    rules_res = client.get(f"/api/rules?repo_id={repo_id}")
    assert rules_res.status_code == 200
    assert rules_res.json()["is_repo_custom"] is True

    fb_res = client.get(f"/api/memory/feedback?repo_id={repo_id}&decision=rejected")
    assert fb_res.status_code == 200
    assert fb_res.json()["count"] == 1
    assert fb_res.json()["items"][0]["reason"] == "Intentional pattern for legacy clients"

    sarif_res = client.get("/api/runs/run_sarif_1/export.sarif")
    assert sarif_res.status_code == 200
    assert "application/sarif+json" in sarif_res.headers.get("content-type", "")
    assert len(sarif_res.json()["runs"][0]["results"]) == 1

    # 4. CLI sessions export --format sarif writes valid file
    sarif_out = tmp_path / "out.sarif"
    rc_exp = cli_main(["--db", str(db_path), "sessions", "export", "run_sarif_1", "--format", "sarif", "--out", str(sarif_out)])
    assert rc_exp == 0
    written = json.loads(sarif_out.read_text(encoding="utf-8"))
    assert written["version"] == "2.1.0"
    assert len(written["runs"][0]["results"]) == 1
