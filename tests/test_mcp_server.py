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
        "veripr_review_diff",
        "veripr_get_evidence",
        "veripr_verify_patch_docker",
        "veripr_decide_finding",
        "veripr_apply_patch",
        "veripr_trajectdb_query",
        "veripr_branch_review",
    }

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
    assert data["human_decision"] == "rejected"

    stored = VeriPRMemoryStore(db_path).get_run("run_mcp_seed")
    assert stored is not None
    assert stored.findings[0].human_decision == "rejected"

    configs = generate_mcp_client_configs(db_path=db_path)
    assert set(configs.keys()) == {"claude", "cursor", "vscode", "codex", "antigravity"}
    assert "veripr" in configs["claude"]["mcpServers"]
    assert "veripr" in configs["vscode"]["servers"]
    assert len(MCP_TOOLS) == 7
