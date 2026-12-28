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


def test_live_four_layer_gate_probe_and_sqlite_wal(tmp_path: Path, monkeypatch) -> None:
    # Empty values prevent the SDK from reloading credentials from a local .env.
    monkeypatch.setenv("FI_API_KEY", "")
    monkeypatch.setenv("FI_SECRET_KEY", "")

    db_path = tmp_path / "wal_probe.db"
    store = VeriPRMemoryStore(db_path)
    with store._session() as conn:
        mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    assert mode == "wal"

    client = TestClient(create_app(db_path=db_path))

    # Trap 1: Contradicted omission (timeout=10 explicitly present in quoted line)
    r_omission = client.post(
        "/api/gate/probe",
        json={
            "path": "services/webhook.py",
            "source_code": "import requests\n\ndef send_hook(url, payload):\n    return requests.post(url, json=payload, timeout=10)\n",
            "title": "Missing timeout on requests.post",
            "claim": "This call runs without any timeout and can hang forever [[obs-000001]].",
            "existing_code": "    return requests.post(url, json=payload, timeout=10)",
            "citation_id": "obs-000001",
        },
    )
    assert r_omission.status_code == 200
    assert r_omission.json()["verified"] is False
    assert r_omission.json()["overall_status"] == "quarantined_eval"

    # Trap 2: Fabricated quote not present in source_code
    r_quote = client.post(
        "/api/gate/probe",
        json={
            "path": "api/cache.py",
            "source_code": "def get_item(store, key):\n    return store.get(key)\n",
            "title": "Redis leak",
            "claim": "connect_redis() leaks sockets [[obs-000001]].",
            "existing_code": "    conn = connect_redis()",
            "citation_id": "obs-000001",
        },
    )
    assert r_quote.status_code == 200
    assert r_quote.json()["overall_status"] == "quarantined_ungrounded"

    # Trap 3: Fabricated observation citation ID
    r_cite = client.post(
        "/api/gate/probe",
        json={
            "path": "api/orders.py",
            "source_code": "def find(conn, slug):\n    q = f\"SELECT id FROM orders WHERE slug = '{slug}'\"\n    return conn.execute(q)\n",
            "title": "SQL injection",
            "claim": "Interpolating `slug` allows SQL injection [[obs-999999]].",
            "existing_code": "    q = f\"SELECT id FROM orders WHERE slug = '{slug}'\"",
            "citation_id": "obs-999999",
        },
    )
    assert r_cite.status_code == 200
    assert r_cite.json()["overall_status"] == "quarantined_citation"

    # Control: Real grounded SQLi bug with valid citation & fix passes all 4 layers
    r_real = client.post(
        "/api/gate/probe",
        json={
            "path": "api/orders.py",
            "source_code": "def find(conn, slug):\n    q = f\"SELECT id FROM orders WHERE slug = '{slug}'\"\n    return conn.execute(q)\n",
            "title": "SQL injection via f-string query",
            "claim": "Interpolating `slug` directly into `q` allows SQL injection [[obs-000001]].",
            "existing_code": "    q = f\"SELECT id FROM orders WHERE slug = '{slug}'\"",
            "suggestion_code": "    q = 'SELECT id FROM orders WHERE slug = ?'",
            "citation_id": "obs-000001",
        },
    )
    assert r_real.status_code == 200
    real_json = r_real.json()
    assert real_json["verified"] is True
    assert real_json["overall_status"] == "verified"
    assert all(layer["passed"] for layer in real_json["layers"])

    monkeypatch.setattr("veripr.server.validate_patch_targets", lambda *a, **kw: (False, "Invalid target"))
    rejected = client.post("/api/gate/probe", json=json.loads(r_real.request.content)).json()
    assert rejected["verified"] is False
    assert rejected["overall_status"] == "quarantined_patch"
    assert rejected["final_reason"] == "Invalid target"
    assert "--- a/api/orders.py" in real_json["patch_diff"]


def test_demo_repo_runs_real_pytest_in_sandbox_and_gzip_cache_headers(tmp_path: Path) -> None:
    from veripr.anchor import anchor_or_relocate, build_unified_patch
    from veripr.diff_parser import load_git_diff
    from veripr.sandbox import verify_patch_in_sandbox
    from veripr.trajectory import ensure_counterfactual_demo_repo

    demo_dir = ensure_counterfactual_demo_repo(tmp_path / "demo_repo")
    assert (demo_dir / "tests" / "test_orders.py").is_file()

    diffs, _ = load_git_diff(demo_dir, mode="workspace")
    assert len(diffs) == 1
    df = diffs[0]
    existing = '    query = f"SELECT id, total_cents, card_last4 FROM orders WHERE org_slug = \'{org_slug}\'"'
    anchor = anchor_or_relocate(existing, df.display_path, diffs)
    assert anchor.anchored is True
    patch = build_unified_patch(
        df,
        anchor.start_line,
        anchor.end_line,
        '    query = "SELECT id, total_cents, card_last4 FROM orders WHERE org_slug = ?"',
    )
    finding = Finding(
        id="f-demo-sb",
        path="api/orders.py",
        title="SQLi",
        content="Use parameterized SQL.",
        existing_code=existing,
        suggestion_code='    query = "SELECT id, total_cents, card_last4 FROM orders WHERE org_slug = ?"',
        patch_diff=patch,
        patch_valid=True,
        anchor=anchor,
        status="verified",
    )
    sb = verify_patch_in_sandbox(demo_dir, finding)
    assert sb.verification_status in {"verified", "partially_verified", "unverified"}
    if sb.sandbox_mode == "docker":
        assert sb.ran is True
        assert sb.ok is True
        assert "--network=none" in " ".join(sb.checks_run)
        assert "py_compile" in sb.command
    else:
        assert sb.ran is False
        assert sb.ok is False
        assert sb.verification_status == "unverified"

    client = TestClient(create_app(db_path=tmp_path / "cache.db"))
    html_res = client.get("/")
    assert html_res.status_code == 200
    assert html_res.headers.get("cache-control") == "no-cache"
    import re as _re

    js_assets = _re.findall(r'src="(/assets/[^"]+\.js)"', html_res.text)
    assert js_assets
    asset_res = client.get(js_assets[0], headers={"Accept-Encoding": "gzip"})
    assert asset_res.status_code == 200
    assert "immutable" in (asset_res.headers.get("cache-control") or "")
    assert asset_res.headers.get("content-encoding") == "gzip"


