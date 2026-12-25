from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from veripr.mcp_server import MCP_TOOLS, McpServer, generate_mcp_client_configs
from veripr.memory import VeriPRMemoryStore
from veripr.models import (
    AnchorResult,
    DiffFile,
    EvalVerdict,
    Finding,
    ObservationRecord,
    ReviewMetrics,
    ReviewRun,
    SandboxVerificationResult,
)


def _seed_run(db_path: Path, repo_dir: Path) -> ReviewRun:
    run = ReviewRun(
        run_id="run_mcp_seed",
        repo_path=str(repo_dir),
        target_label="workspace",
        created_at="2026-12-25T10:00:00+00:00",
        model="stub-model",
        diff_files=[
            DiffFile(old_path="app.py", new_path="app.py", status="modified", hunks=[], raw_diff="@@ -1 +1 @@\n-x=1\n+x=2\n")
        ],
        observations=[
            ObservationRecord(
                obs_id="obs-000042",
                tool_name="read_repo_file",
                target="app.py",
                summary="Read app.py",
                excerpt="x = 1",
            )
        ],
        findings=[
            Finding(
                id="f-unapproved",
                path="app.py",
                title="Unsafe constant",
                content="Use safe value.",
                existing_code="x = 1",
                suggestion_code="x = 2",
                patch_diff="--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n",
                patch_valid=True,
                status="verified",
                citations=["obs-000042"],
                anchor=AnchorResult(anchored=True, resolved_path="app.py", start_line=1, end_line=1),
                eval_verdict=EvalVerdict(passed=True, engine="local", check_label="local fallback"),
                human_decision="pending",
                sandbox_verification=SandboxVerificationResult(
                    ran=False,
                    ok=False,
                    verification_status="unverified",
                    sandbox_mode="unverified",
                    summary="Not yet verified",
                ),
            )
        ],
        metrics=ReviewMetrics(files_changed=1, total_candidates=1, verified_count=1),
    )
    VeriPRMemoryStore(db_path).save_run(run)
    return run


def test_mcp_stdio_subprocess_roundtrip_and_fail_closed_guards(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "mcp.db"
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    _seed_run(db_path, repo_dir)

    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "veripr_get_evidence", "arguments": {"run_id": "run_mcp_seed", "obs_id": "[[obs-000042]]"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "veripr_apply_patch", "arguments": {"run_id": "run_mcp_seed", "finding_id": "f-unapproved"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "veripr_trajectdb_query", "arguments": {"sql": "DROP TABLE spans"}},
        },
    ]

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_pp}" if existing_pp else str(repo_root)

    proc = subprocess.run(
        [sys.executable, "-m", "veripr.cli", "--db", str(db_path), "mcp"],
        input="\n".join(json.dumps(r) for r in requests) + "\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=True,
    )

    lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    by_id = {m["id"]: m for m in lines}
    assert set(by_id.keys()) == {1, 2, 3, 4, 5, 6}

    assert by_id[1]["result"]["serverInfo"]["name"] == "veripr-mcp"
    assert by_id[2]["result"] == {}

    tool_names = {t["name"] for t in by_id[3]["result"]["tools"]}
    assert tool_names == {
        "veripr_status",
        "veripr_review_diff",
        "veripr_get_evidence",
        "veripr_verify_patch_docker",
        "veripr_decide_finding",
        "veripr_apply_patch",
        "veripr_trajectdb_query",
        "veripr_branch_review",
    }
    by_name = {t["name"]: t for t in by_id[3]["result"]["tools"]}
    assert by_name["veripr_status"]["annotations"]["readOnlyHint"] is True
    assert by_name["veripr_apply_patch"]["annotations"]["destructiveHint"] is True

    ev_res = by_id[4]["result"]
    assert ev_res["isError"] is False
    ev_payload = json.loads(ev_res["content"][0]["text"])
    assert ev_payload["count"] == 1
    assert ev_payload["observations"][0]["obs_id"] == "obs-000042"
    assert ev_payload["observations"][0]["excerpt"] == "x = 1"

    apply_res = by_id[5]["result"]
    assert apply_res["isError"] is True
    assert "human approval required" in apply_res["content"][0]["text"].lower()

    sql_res = by_id[6]["result"]
    assert sql_res["isError"] is True
    assert "unsupported statement" in sql_res["content"][0]["text"].lower() or "forbidden" in sql_res["content"][0]["text"].lower()


def test_mcp_decide_and_client_configs(tmp_path: Path) -> None:
    db_path = tmp_path / "mcp_unit.db"
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    _seed_run(db_path, repo_dir)

    server = McpServer(db_path=db_path)

    # MCP agent MUST NOT be able to grant independent human approval
    approve_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {
                "name": "veripr_decide_finding",
                "arguments": {"run_id": "run_mcp_seed", "finding_id": "f-unapproved", "decision": "approved", "reason": "looks safe"},
            },
        }
    )
    assert approve_resp is not None
    assert approve_resp["result"]["isError"] is True
    approve_data = json.loads(approve_resp["result"]["content"][0]["text"])
    assert approve_data["requires_human_approval"] is True
    assert approve_data["human_decision"] == "pending"
    assert approve_data["agent_recommended_decision"] == "approved"

    stored_after_approve = VeriPRMemoryStore(db_path).get_run("run_mcp_seed")
    assert stored_after_approve is not None
    assert stored_after_approve.findings[0].human_decision == "pending"
    assert stored_after_approve.findings[0].agent_recommended_decision == "approved"

    # Reject via MCP records agent recommendation without silently overwriting human_decision
    resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "veripr_decide_finding",
                "arguments": {"run_id": "run_mcp_seed", "finding_id": "f-unapproved", "decision": "rejected", "reason": "false positive"},
            },
        }
    )
    assert resp is not None
    assert resp["result"]["isError"] is False
    data = json.loads(resp["result"]["content"][0]["text"])
    assert data["recorded_as"] == "agent_recommendation"
    assert data["human_decision"] == "pending"
    assert data["agent_recommended_decision"] == "rejected"

    # Unknown extra arguments rejected by schema validator
    extra_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {
                "name": "veripr_get_evidence",
                "arguments": {"run_id": "run_mcp_seed", "unexpected_flag": True},
            },
        }
    )
    assert extra_resp is not None
    assert extra_resp["result"]["isError"] is True
    assert "unexpected argument" in extra_resp["result"]["content"][0]["text"].lower()

    stored = VeriPRMemoryStore(db_path).get_run("run_mcp_seed")
    assert stored is not None
    assert stored.findings[0].human_decision == "pending"
    assert stored.findings[0].agent_recommended_decision == "rejected"

    configs = generate_mcp_client_configs(db_path=db_path)
    assert set(configs.keys()) == {"claude", "cursor", "vscode", "codex", "antigravity"}
    assert "veripr" in configs["claude"]["mcpServers"]
    assert "veripr" in configs["vscode"]["servers"]
    assert len(MCP_TOOLS) == 8

    # Resources & prompts protocol support
    r_list = server.handle_message({"jsonrpc": "2.0", "id": 10, "method": "resources/list"})
    assert r_list is not None
    assert {r["uri"] for r in r_list["result"]["resources"]} == {"veripr://health", "veripr://runs/recent"}

    r_read = server.handle_message(
        {"jsonrpc": "2.0", "id": 11, "method": "resources/read", "params": {"uri": "veripr://runs/run_mcp_seed"}}
    )
    assert r_read is not None
    parsed_run = json.loads(r_read["result"]["contents"][0]["text"])
    assert parsed_run["run_id"] == "run_mcp_seed"

    p_list = server.handle_message({"jsonrpc": "2.0", "id": 12, "method": "prompts/list"})
    assert p_list is not None
    assert {p["name"] for p in p_list["result"]["prompts"]} == {"pre_pr_audit", "security_counterfactual"}

    p_get = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "prompts/get",
            "params": {"name": "security_counterfactual", "arguments": {"run_id": "run_mcp_seed"}},
        }
    )
    assert p_get is not None
    assert "security_api.md" in p_get["result"]["messages"][0]["content"]["text"]
