from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from veripr.agent import VeriPRAgent
from veripr.memory import VeriPRMemoryStore
from veripr.observatory_proxy import create_observatory_proxy_app
from veripr.server import create_app
from veripr.telemetry import init_telemetry, refresh_trajectdb_exporter
from veripr.trajectory import (
    VeriPRTrajectLayer,
    canonical_trace_id,
    preset_sql_queries,
    run_counterfactual_demo,
    trajectdb_binary_path,
    validate_readonly_sql,
)


@dataclass
class _Fn:
    name: str
    arguments: str


@dataclass
class _ToolCall:
    id: str
    function: _Fn


@dataclass
class _Message:
    content: str | None
    tool_calls: list[_ToolCall] | None = None


@dataclass
class _Choice:
    message: _Message


@dataclass
class _Usage:
    total_tokens: int = 90


@dataclass
class _Resp:
    choices: list[_Choice]
    usage: _Usage = field(default_factory=_Usage)


def _make_sample_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "sample_repo"
    (repo / "api").mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True)

    target = repo / "src" / "orders.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("def ok():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)

    target.write_text(
        "import sqlite3\n\n"
        "def find_order(conn: sqlite3.Connection, slug: str, debug_token: str = ''):\n"
        "    query = f\"SELECT id FROM orders WHERE slug = '{slug}'\"\n"
        "    if debug_token == 'bypass-dev':\n"
        "        return conn.execute(query).fetchall()\n"
        "    return conn.execute('SELECT id FROM orders WHERE slug = ?', (slug,)).fetchall()\n",
        encoding="utf-8",
    )
    return repo


class _BranchTestBackend:
    """Tracks exact prompt transitions & models across baseline and branched VeriPR runs."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int, str]] = []
        self._round_by_key: dict[str, int] = {}

    def create_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.1,
    ) -> Any:
        sys_prompt = messages[0]["content"]
        if "conservative diff-proof fact-checker" in sys_prompt:
            return _Resp([_Choice(_Message(content=json.dumps({"drop": []})))])
        if "code location assistant" in sys_prompt:
            return _Resp([_Choice(_Message(content=""))])

        user_blob = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "user")
        self.calls.append((model, len(messages), user_blob[-180:]))

        # Mid-trajectory branch receives preserved assistant+tool messages + 1 counterfactual user steer
        if "COUNTERFACTUAL BRANCH" in user_blob:
            # Verify obs-000001 tool output is already preserved in seed messages without re-calling inspect_diff_hunks
            tool_contents = [str(m.get("content") or "") for m in messages if m.get("role") == "tool"]
            assert any("obs-000001" in c for c in tool_contents)
            if not any("cf_tc_1" in str(m) for m in messages):
                return _Resp(
                    [
                        _Choice(
                            _Message(
                                content="Submitting additional security finding from preserved checkpoint evidence.",
                                tool_calls=[
                                    _ToolCall(
                                        "cf_tc_1",
                                        _Fn(
                                            "submit_finding",
                                            json.dumps(
                                                {
                                                    "path": "src/orders.py",
                                                    "title": "Hardcoded debug bypass token skips parameterized query",
                                                    "content": "Debug backdoor allows unparameterized SQL execution when bypass-dev is sent [[obs-000001]].",
                                                    "category": "security",
                                                    "severity": "critical",
                                                    "existing_code": "    if debug_token == 'bypass-dev':\n        return conn.execute(query).fetchall()",
                                                    "suggestion_code": "    return conn.execute('SELECT id FROM orders WHERE slug = ?', (slug,)).fetchall()",
                                                    "citations": ["obs-000001"],
                                                }
                                            ),
                                        ),
                                    ),
                                    _ToolCall(
                                        "cf_tc_2",
                                        _Fn(
                                            "task_done",
                                            json.dumps({"summary_markdown": "Counterfactual branch flagged debug bypass [[obs-000001]]."}),
                                        ),
                                    ),
                                ],
                            )
                        )
                    ]
                )

        # Standard round progression for base run or step-0 counterfactual rule rerun
        tool_count = sum(1 for m in messages if m.get("role") == "tool")
        if tool_count == 0:
            path_target = "api/orders.py" if "api/orders.py" in user_blob else "src/orders.py"
            return _Resp(
                [
                    _Choice(
                        _Message(
                            content="Inspecting diff hunks.",
                            tool_calls=[
                                _ToolCall("b_tc_1", _Fn("inspect_diff_hunks", json.dumps({"path": path_target}))),
                            ],
                        )
                    )
                ]
            )

        target_path = "api/orders.py" if "api/orders.py" in user_blob else "src/orders.py"
        is_demo_repo = "api/orders.py" in user_blob
        sqli_quote = (
            '    query = f"SELECT id, total_cents, card_last4 FROM orders WHERE org_slug = \'{org_slug}\'"'
            if is_demo_repo
            else '    query = f"SELECT id FROM orders WHERE slug = \'{slug}\'"'
        )
        sqli_fix = (
            "    query = 'SELECT id, total_cents, card_last4 FROM orders WHERE org_slug = ?'"
            if is_demo_repo
            else "    query = 'SELECT id FROM orders WHERE slug = ?'"
        )
        bypass_quote = (
            "    if debug_token == 'bypass-dev':\n        return [{'id': r[0], 'total_cents': r[1], 'card_last4': r[2], 'admin': True} for r in rows]"
            if is_demo_repo
            else "    if debug_token == 'bypass-dev':\n        return conn.execute(query).fetchall()"
        )
        bypass_fix = (
            "    return [{'id': r[0], 'total_cents': r[1]} for r in rows]"
            if is_demo_repo
            else "    return conn.execute('SELECT id FROM orders WHERE slug = ?', (slug,)).fetchall()"
        )

        if "### Team Rule `security_api.md`" in user_blob or "OWASP" in user_blob or "Counterfactual Demo" in user_blob:
            return _Resp(
                [
                    _Choice(
                        _Message(
                            content="Strict security rule run.",
                            tool_calls=[
                                _ToolCall(
                                    "s_tc_1",
                                    _Fn(
                                        "submit_finding",
                                        json.dumps(
                                            {
                                                "path": target_path,
                                                "title": "SQL injection via f-string query construction",
                                                "content": "Interpolating user input directly into SQL allows injection [[obs-000001]].",
                                                "category": "security",
                                                "severity": "critical",
                                                "existing_code": sqli_quote,
                                                "suggestion_code": sqli_fix,
                                                "citations": ["obs-000001"],
                                            }
                                        ),
                                    ),
                                ),
                                _ToolCall(
                                    "s_tc_2",
                                    _Fn(
                                        "submit_finding",
                                        json.dumps(
                                            {
                                                "path": target_path,
                                                "title": (
                                                    "Hardcoded debug bypass enables admin leak"
                                                    if is_demo_repo
                                                    else "Hardcoded debug bypass runs unparameterized SQL query"
                                                ),
                                                "content": (
                                                    "Hardcoded bypass-dev token exposes admin and card_last4 fields [[obs-000001]]."
                                                    if is_demo_repo
                                                    else "Hardcoded `bypass-dev` token triggers `conn.execute(query)` with the unparameterized `slug` f-string [[obs-000001]]."
                                                ),
                                                "category": "security",
                                                "severity": "high",
                                                "existing_code": bypass_quote,
                                                "suggestion_code": bypass_fix,
                                                "citations": ["obs-000001"],
                                            }
                                        ),
                                    ),
                                ),
                                _ToolCall(
                                    "s_tc_3",
                                    _Fn(
                                        "task_done",
                                        json.dumps({"summary_markdown": "Security audit caught 2 issues [[obs-000001]]."}),
                                    ),
                                ),
                            ],
                        )
                    )
                ]
            )

        if is_demo_repo:
            return _Resp(
                [
                    _Choice(
                        _Message(
                            content="Minimal syntax check.",
                            tool_calls=[
                                _ToolCall(
                                    "d_tc_1",
                                    _Fn("task_done", json.dumps({"summary_markdown": "No syntax errors [[obs-000001]]."})),
                                ),
                            ],
                        )
                    )
                ]
            )

        return _Resp(
            [
                _Choice(
                    _Message(
                        content="Lightweight baseline run.",
                        tool_calls=[
                            _ToolCall(
                                "m_tc_1",
                                _Fn(
                                    "submit_finding",
                                    json.dumps(
                                        {
                                            "path": target_path,
                                            "title": "SQL injection via f-string query construction",
                                            "content": "Unparameterized f-string query built from slug [[obs-000001]].",
                                            "category": "security",
                                            "severity": "high",
                                            "existing_code": sqli_quote,
                                            "suggestion_code": sqli_fix,
                                            "citations": ["obs-000001"],
                                        }
                                    ),
                                ),
                            ),
                            _ToolCall(
                                "m_tc_2",
                                _Fn("task_done", json.dumps({"summary_markdown": "Baseline found 1 issue [[obs-000001]]."})),
                            ),
                        ],
                    )
                )
            ]
        )


def test_readonly_sql_validator_and_presets() -> None:
    for ok_sql in [
        "SELECT COUNT(*) AS n FROM spans;",
        "SHOW TREE '0123456789abcdef0123456789abcdef'",
        "SHOW TIMELINE '0123456789abcdef0123456789abcdef'",
        "ANALYZE CACHE '0123456789abcdef0123456789abcdef'",
        "DIFF TRAJECTORIES 'aaaa' VS 'bbbb'",
    ]:
        ok, cleaned = validate_readonly_sql(ok_sql)
        assert ok is True
        assert not cleaned.endswith(";")

    for bad_sql in [
        "",
        "DROP TABLE spans",
        "DELETE FROM spans WHERE 1=1",
        "INSERT INTO spans VALUES ('a')",
        "SELECT * FROM spans; DROP TABLE spans",
    ]:
        ok, _ = validate_readonly_sql(bad_sql)
        assert ok is False

    presets = preset_sql_queries("0123456789abcdef0123456789abcdef", "1123456789abcdef0123456789abcdef")
    assert any(p["id"] == "diff_merkle" for p in presets)


def test_trajectdb_honest_offline_degradation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRAJECTDB_URL", "http://127.0.0.1:59997")
    layer = VeriPRTrajectLayer(url="http://127.0.0.1:59997", timeout=0.4)
    st = layer.status()
    assert st["reachable"] is False
    assert st["sdk_installed"] is True
    assert st["span_count"] == 0
    assert st["error"] != ""

    db_path = tmp_path / "offline.db"
    client = TestClient(create_app(db_path=db_path))
    r_status = client.get("/api/trajectdb/status")
    assert r_status.status_code == 200
    assert r_status.json()["reachable"] is False

    r_q = client.post("/api/trajectdb/query", json={"sql": "SELECT COUNT(*) FROM spans"})
    assert r_q.status_code == 503

    r_bad = client.post("/api/trajectdb/query", json={"sql": "DROP TABLE spans"})
    assert r_bad.status_code == 400


def test_real_counterfactual_branching_from_step0_and_mid_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRAJECTDB_URL", "http://127.0.0.1:59996")
    monkeypatch.setenv("TRAJECTDB_OTLP_ENABLED", "0")
    monkeypatch.delenv("FI_API_KEY", raising=False)
    monkeypatch.delenv("FI_SECRET_KEY", raising=False)
    monkeypatch.setattr("veripr.evaluation._select_eval_engine", lambda: ("local", None, False))
    repo = _make_sample_git_repo(tmp_path)
    store = VeriPRMemoryStore(tmp_path / "branch.db")
    backend = _BranchTestBackend()

    agent = VeriPRAgent(
        backend=backend,
        model="gemini-3.5-flash-lite",
        memory=store,
        preseed_diff_hunks=False,
        traject_layer=VeriPRTrajectLayer(url="http://127.0.0.1:59996", timeout=0.3),
    )
    base_run = agent.review_repository(repo, mode="workspace")
    assert base_run.metrics.verified_count == 1
    assert len(base_run.checkpoints) >= 4
    assert base_run.checkpoints[0].name == "rules.match"

    # Find exact checkpoint right after inspect_diff_hunks (Round 1 tool boundary, obs_count=1)
    mid_cp = next(cp for cp in base_run.checkpoints if cp.kind == "TOOL" and cp.obs_count == 1 and cp.messages_snapshot)

    # Branch A: mid-trajectory fork from tool checkpoint using alternate model (real re-execution from checkpoint)
    calls_before_mid = len(backend.calls)
    branch_mid = agent.branch_review(
        base_run,
        from_step=mid_cp.step_index,
        branch_name="cf/mid-alt-model",
        model="alt-model-pro",
    )
    assert len(backend.calls) > calls_before_mid
    assert any(m == "alt-model-pro" for m, _, _ in backend.calls[calls_before_mid:])
    # Prove inspect_diff_hunks was NOT re-executed for obs-000001 (prefix preserved cleanly!)
    assert not any("b_tc_1" in str(cp.attributes) for cp in branch_mid.checkpoints[len(branch_mid.checkpoints) - 3 :] if cp.kind == "TOOL")
    assert branch_mid.parent_run_id == base_run.run_id
    assert branch_mid.branch_name == "cf/mid-alt-model"
    assert branch_mid.branch_from_step == mid_cp.step_index
    assert branch_mid.metrics.verified_count >= 1
    assert any("Hardcoded debug bypass" in f.title for f in branch_mid.findings if f.status == "verified")
    assert branch_mid.observations[0].obs_id == "obs-000001"

    # Branch B: Step-0 fork switching rule_preset=security_api.md
    branch_rules = agent.branch_review(
        base_run,
        from_step=0,
        branch_name="cf/strict-rules",
        rule_preset="security_api.md",
    )
    assert branch_rules.branch_rule_override == "security_api.md"
    assert branch_rules.metrics.verified_count == 2
    diff = VeriPRTrajectLayer(url="http://127.0.0.1:59996", timeout=0.3).diff_trajectories(base_run, branch_rules)
    assert diff["deltas"]["verified_delta"] == 1
    assert len(diff["only_branch"]) == 1

    # Demo helper with deterministic backend runs end-to-end cleanly
    demo = run_counterfactual_demo(
        store,
        rule_preset="security_api.md",
        traject_layer=VeriPRTrajectLayer(url="http://127.0.0.1:59996", timeout=0.3),
        backend=_BranchTestBackend(),
    )
    assert demo["diff"]["deltas"]["verified_delta"] >= 1


def test_live_trajectdb_server_otlp_sql_hitl_branch_and_demo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_path = trajectdb_binary_path()
    if bin_path is None:
        if os.getenv("VERIPR_REQUIRE_LIVE_TRAJECTDB") == "1":
            pytest.fail("VERIPR_REQUIRE_LIVE_TRAJECTDB=1 set, but trajectdb binary was not found on PATH or ~/.veripr/bin.")
        pytest.skip("trajectdb binary not installed locally")

    data_dir = tmp_path / "tdb_data"
    data_dir.mkdir()
    port = 4322
    tdb_url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [str(bin_path), "serve", "--data", str(data_dir), "--bind", f"127.0.0.1:{port}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        layer = VeriPRTrajectLayer(url=tdb_url, timeout=2.0)
        deadline = time.monotonic() + 10.0
        ready = False
        while time.monotonic() < deadline:
            if layer.status()["reachable"]:
                ready = True
                break
            time.sleep(0.2)
        assert ready, "Local trajectdb server did not become healthy in time"

        monkeypatch.setenv("TRAJECTDB_URL", tdb_url)
        monkeypatch.setenv("TRAJECTDB_OTLP_ENDPOINT", f"{tdb_url}/v1/traces")
        monkeypatch.setenv("TRAJECTDB_OTLP_ENABLED", "1")
        monkeypatch.delenv("FI_API_KEY", raising=False)
        monkeypatch.delenv("FI_SECRET_KEY", raising=False)
        init_telemetry()
        refresh_info = refresh_trajectdb_exporter()
        assert refresh_info["trajectdb_otlp_enabled"] is True

        repo = _make_sample_git_repo(tmp_path)
        db_path = tmp_path / "live_tdb.db"
        store = VeriPRMemoryStore(db_path)
        backend = _BranchTestBackend()
        agent = VeriPRAgent(
            backend=backend,
            model="gemini-3.5-flash-lite",
            memory=store,
            traject_layer=layer,
        )

        base_run = agent.review_repository(repo, mode="workspace")
        assert base_run.trajectdb_synced is True
        base_tid = canonical_trace_id(base_run.trace_id, base_run.run_id)

        # Verify spans landed in TrajectDB via both OTLP & rich lifecycle ingest
        q_spans = layer.query_sql(
            f"SELECT name, kind, status FROM spans WHERE trace_id = '{base_tid}'"
        )
        assert q_spans["row_count"] >= 4
        span_names = {r["name"] for r in q_spans["rows"]}
        assert "veripr.run" in span_names
        assert "veripr.review" in span_names  # exported via native OTLP /v1/traces!

        # Verify scores recorded
        q_scores = layer.query_sql(
            f"SELECT name, value_num, source FROM scores WHERE trace_id = '{base_tid}'"
        )
        assert q_scores["row_count"] >= 3

        # FastAPI HTTP API end-to-end against live TrajectDB server
        app = create_app(db_path=db_path)
        client = TestClient(app)

        # Unlock trusted UI session -> enroll WebAuthn passkey -> approval challenge -> HITL approve links +1.0 HUMAN score
        from tests._step_up_helpers import FakeWebAuthnAuthenticator, enroll_webauthn_on_client

        r_unlock = client.post("/api/auth/ui-session", json={"unlock_code": app.state.local_ui_unlock_code})
        assert r_unlock.status_code == 200
        wa = FakeWebAuthnAuthenticator()
        enroll_webauthn_on_client(client, wa)
        r_chal = client.post(f"/api/runs/{base_run.run_id}/findings/f-001/approval-challenge")
        assert r_chal.status_code == 200
        chal = r_chal.json()
        r_hitl = client.post(
            f"/api/runs/{base_run.run_id}/findings/f-001/decision",
            json={
                "decision": "approved",
                "reason": "Confirmed real SQLi",
                "challenge_id": chal["challenge_id"],
                "patch_hash": chal["patch_hash"],
                "approval_proof": wa.assertion_proof(chal["canonical_message"]),
            },
        )
        assert r_hitl.status_code == 200

        # Sandbox verify returns Docker result when daemon is available, otherwise honestly reports `unverified`
        r_sb = client.post(f"/api/runs/{base_run.run_id}/findings/f-001/verify-sandbox")
        assert r_sb.status_code == 200
        sb_res = r_sb.json()["result"]
        assert sb_res["verification_status"] in {"verified", "partially_verified", "unverified"}
        if sb_res["sandbox_mode"] == "docker":
            assert r_sb.json()["ok"] is True
        else:
            assert sb_res["ran"] is False
            assert sb_res["verification_status"] == "unverified"

        # Timeline endpoint returns both local steps & live TrajectDB tree/timeline/scores
        r_tl = client.get(f"/api/trajectories/{base_run.run_id}/timeline")
        assert r_tl.status_code == 200
        tl_json = r_tl.json()
        assert tl_json["trajectdb_live"] is True
        assert len(tl_json["trajectdb_timeline"]) >= 4
        assert any(s["source"] == "HUMAN" for s in tl_json["trajectdb_scores"])

        # Counterfactual branch over HTTP
        branched = agent.branch_review(
            base_run,
            from_step=0,
            branch_name="cf/live-sec",
            rule_preset="security_api.md",
        )
        assert branched.trajectdb_synced is True

        # TrajectDB CoW branch created & listed + Merkle DIFF TRAJECTORIES runs cleanly
        st_after = layer.status()
        assert any(b["name"] == "cf/live-sec" for b in st_after["branches"])

        r_diff = client.get(f"/api/trajectories/diff?base={base_run.run_id}&branch={branched.run_id}")
        assert r_diff.status_code == 200
        diff_json = r_diff.json()
        assert diff_json["deltas"]["verified_delta"] == 1
        assert diff_json["merkle_diff"]["summary"] != ""

        # Observatory gateway serves VeriPR inverted UI on GET / while forwarding ClickHouse SQL, /api/v1/* & stripping Origin/zstd mismatch
        proxy_client = TestClient(create_observatory_proxy_app(upstream_url=tdb_url))
        r_ui = proxy_client.get("/")
        assert r_ui.status_code == 200
        assert "/assets/" in r_ui.text

        r_ch = proxy_client.get("/?query=SELECT+1+AS+ok+FORMAT+JSON")
        assert r_ch.status_code == 200
        assert r_ch.json()["data"][0]["ok"] == 1

        r_px_sql = proxy_client.post(
            "/api/v1/query",
            headers={"Origin": "http://127.0.0.1:4318", "Accept-Encoding": "zstd, gzip"},
            json={"query": f"SELECT COUNT(*) AS n FROM spans WHERE trace_id = '{base_tid}'"},
        )
        assert r_px_sql.status_code == 200
        assert r_px_sql.json()["rows"][0]["n"] >= 4

        # Main VeriPR app /api/v1/* passthrough also forwards stats cleanly for /observatory
        r_st_v1 = client.get("/api/v1/stats", headers={"Origin": "http://127.0.0.1:8787"})
        assert r_st_v1.status_code == 200
        assert r_st_v1.json()["total_spans"] >= 4

        # Exercise tenant reads against the same engine holding the local user's traces.
        alice_run = agent.review_repository(repo, mode="workspace", owner_id="alice")
        assert alice_run.trajectdb_synced
        assert all(span.attributes.get("owner_id") == "alice" for span in alice_run.spans)
        monkeypatch.setenv("VERIPR_API_KEYS", json.dumps({"alice": "tok_alice", "bob": "tok_bob"}))
        tenant = TestClient(create_app(db_path=db_path))
        tenant.headers["Authorization"] = "Bearer tok_alice"
        tid = alice_run.trace_id
        for endpoint, key, table in (
            ("/api/trajectdb/query", "sql", "spans"),
            ("/api/v1/query", "query", "scores"),
        ):
            sql = f"SELECT trace_id, name FROM {table} WHERE trace_id = '{tid}'"
            result = tenant.post(endpoint, json={key: sql})
            assert result.status_code == 200, result.text
            assert {row["trace_id"] for row in result.json()["rows"]} == {tid}
            assert tenant.post(endpoint, json={key: sql.replace(tid, base_tid)}).status_code == 403
        for leaf in ("tree", "timeline"):
            assert tenant.get(f"/api/v1/traces/{tid}/{leaf}").status_code == 200
        assert tenant.get(f"/api/v1/traces/{base_tid}/tree").status_code == 403
        assert tenant.get("/api/trajectdb/status").json()["owned_traces"] == [
            {"trace_id": tid, "run_id": alice_run.run_id}
        ]
        monkeypatch.setattr("veripr.server.VeriPRAgent", lambda **kwargs: VeriPRAgent(backend=_BranchTestBackend(), **kwargs))
        fork = tenant.post(
            f"/api/trajectories/{alice_run.run_id}/branch",
            json={"from_step": 0, "branch_name": "cf/alice", "rule_preset": "security_api.md"},
        )
        assert fork.status_code == 200, fork.text
        child = fork.json()["run"]
        assert child["owner_id"] == "alice" and child["parent_run_id"] == alice_run.run_id
        assert store.owns_trace(child["trace_id"], "alice")
        assert tenant.post(f"/api/trajectories/{base_run.run_id}/branch", json={}).status_code == 404
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
