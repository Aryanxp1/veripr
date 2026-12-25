from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from .agent import VeriPRAgent
from .github_bridge import apply_approved_patch
from .memory import VeriPRMemoryStore
from .models import Finding, ReviewRun
from .sandbox import verify_patch_in_sandbox
from .trajectory import VeriPRTrajectLayer, validate_readonly_sql

_SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
_SERVER_NAME = "veripr-mcp"
_SERVER_VERSION = "0.1.0"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "veripr_review_diff",
        "description": (
            "Run a grounded VeriPR code review on a local git repository or GitHub PR. "
            "Every returned verified finding is backed by immutable [[obs-id]] tool observations "
            "and verbatim code anchors; hallucinations are quarantined."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo_path": {"type": "string", "description": "Local git repo path or GitHub repo URL.", "default": "."},
                "mode": {
                    "type": "string",
                    "enum": ["auto", "workspace", "staged", "range", "commit", "scan"],
                    "default": "auto",
                },
                "pr_ref": {"type": "string", "description": "Optional GitHub PR ref (owner/repo#123 or URL)."},
                "base_ref": {"type": "string", "description": "Optional base ref for range mode."},
                "head_ref": {"type": "string", "description": "Optional head ref for range mode."},
                "commit": {"type": "string", "description": "Optional commit SHA for commit mode."},
                "model": {"type": "string", "description": "Optional LLM model override."},
                "max_files": {"type": "integer", "minimum": 1, "maximum": 50, "default": 12},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "veripr_get_evidence",
        "description": "Retrieve immutable [[obs-xxxxxx]] tool observations captured during a VeriPR review run.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "VeriPR review run_id."},
                "obs_id": {"type": "string", "description": "Optional specific observation ID (with or without brackets)."},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "veripr_verify_patch_docker",
        "description": (
            "Test a finding's candidate patch inside a hardened, secret-free, --network=none Docker container. "
            "Never executes untrusted code on the host; marks patch unverified when Docker is offline."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "finding_id": {"type": "string"},
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 300, "default": 45},
            },
            "required": ["run_id", "finding_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "veripr_decide_finding",
        "description": "Record a human-in-the-loop approval or rejection (persisted to repo memory and TrajectDB).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "finding_id": {"type": "string"},
                "decision": {"type": "string", "enum": ["approved", "rejected"]},
                "reason": {"type": "string", "default": ""},
            },
            "required": ["run_id", "finding_id", "decision"],
            "additionalProperties": False,
        },
    },
    {
        "name": "veripr_apply_patch",
        "description": (
            "Fail-closed patch application: refuses unless finding is verified, human-approved, single-target valid, "
            "AND passed Docker --network=none verification (ran=true, ok=true, verification_status='verified')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "finding_id": {"type": "string"},
            },
            "required": ["run_id", "finding_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "veripr_trajectdb_query",
        "description": "Run a strictly read-only SQL or ATQL query (SELECT, SHOW TREE, ANALYZE CACHE, DIFF TRAJECTORIES) against TrajectDB.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "Read-only SQL or ATQL statement."},
            },
            "required": ["sql"],
            "additionalProperties": False,
        },
    },
    {
        "name": "veripr_branch_review",
        "description": "Fork a past VeriPR run at a checkpoint step and genuinely re-run with a different model, prompt, or team ruleset.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "from_step": {"type": "integer", "minimum": 0, "default": 0},
                "rule_preset": {"type": "string", "description": "Optional rule preset e.g. security_api.md or default.md."},
                "model": {"type": "string", "description": "Optional LLM model override."},
                "prompt_override": {"type": "string"},
                "branch_name": {"type": "string"},
            },
            "required": ["run_id"],
            "additionalProperties": False,
        },
    },
]


def _find_finding(run: ReviewRun, finding_id: str) -> Finding | None:
    target = (finding_id or "").strip()
    return next((f for f in run.findings if f.id == target), None)


def _summarize_run(run: ReviewRun) -> dict[str, Any]:
    verified = [f for f in run.findings if f.status == "verified"]
    quarantined = [f for f in run.findings if f.status != "verified"]
    return {
        "run_id": run.run_id,
        "repo_path": run.repo_path,
        "target_label": run.target_label,
        "model": run.model,
        "trace_id": run.trace_id,
        "branch_name": run.branch_name,
        "summary_markdown": run.summary_markdown,
        "metrics": run.metrics.model_dump(),
        "verified_findings": [
            {
                "id": f.id,
                "path": f.anchor.resolved_path or f.path,
                "start_line": f.anchor.start_line,
                "end_line": f.anchor.end_line,
                "severity": f.severity,
                "category": f.category,
                "title": f.title,
                "content": f.content,
                "citations": list(f.citations),
                "check_label": f.eval_verdict.check_label,
                "patch_valid": f.patch_valid,
                "human_decision": f.human_decision,
            }
            for f in verified
        ],
        "quarantined_findings": [
            {
                "id": f.id,
                "path": f.path,
                "title": f.title,
                "status": f.status,
                "filter_reason": f.filter_reason,
            }
            for f in quarantined
        ],
    }


def _tool_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2, default=str)}],
        "isError": is_error,
    }


class McpServer:
    """Zero-dependency JSON-RPC 2.0 stdio MCP server exposing the real VeriPR engine."""

    def __init__(
        self,
        *,
        db_path: str | Path | None = None,
        traject_layer: VeriPRTrajectLayer | None = None,
        agent_backend: Any = None,
    ) -> None:
        self.memory = VeriPRMemoryStore(db_path)
        self.traject_layer = traject_layer or VeriPRTrajectLayer()
        self.agent_backend = agent_backend

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "veripr_review_diff":
            repo_path = str(args.get("repo_path") or ".").strip() or "."
            mode = str(args.get("mode") or "auto").strip()
            pr_ref = args.get("pr_ref") or None
            base_ref = args.get("base_ref") or None
            head_ref = args.get("head_ref") or None
            commit = args.get("commit") or None
            model = args.get("model") or None
            max_files = max(1, min(50, int(args.get("max_files") or 12)))
            agent = VeriPRAgent(
                backend=self.agent_backend,
                model=model,
                memory=self.memory,
                traject_layer=self.traject_layer,
            )
            run = agent.review_repository(
                repo_path,
                mode=mode,  # type: ignore[arg-type]
                base_ref=base_ref,
                head_ref=head_ref,
                commit=commit,
                pr_ref=pr_ref,
                max_files=max_files,
            )
            return _tool_result(_summarize_run(run))

        if name == "veripr_get_evidence":
            run_id = str(args.get("run_id") or "").strip()
            run = self.memory.get_run(run_id)
            if run is None:
                return _tool_result({"ok": False, "error": f"Run not found: {run_id}"}, is_error=True)
            obs_filter = str(args.get("obs_id") or "").strip().strip("[]")
            observations = run.observations
            if obs_filter:
                observations = [o for o in observations if o.obs_id == obs_filter]
            return _tool_result(
                {
                    "run_id": run.run_id,
                    "count": len(observations),
                    "observations": [o.model_dump() for o in observations],
                }
            )

        if name == "veripr_verify_patch_docker":
            run_id = str(args.get("run_id") or "").strip()
            finding_id = str(args.get("finding_id") or "").strip()
            timeout_seconds = max(5, min(300, int(args.get("timeout_seconds") or 45)))
            run = self.memory.get_run(run_id)
            if run is None:
                return _tool_result({"ok": False, "error": f"Run not found: {run_id}"}, is_error=True)
            finding = _find_finding(run, finding_id)
            if finding is None:
                return _tool_result({"ok": False, "error": f"Finding not found: {finding_id}"}, is_error=True)
            sb = verify_patch_in_sandbox(run.repo_path, finding, timeout_seconds=timeout_seconds)
            finding.sandbox_verification = sb
            self.memory.save_run(run)
            self.traject_layer.record_sandbox_event(run, finding)
            return _tool_result(
                {"ok": sb.ok, "run_id": run.run_id, "finding_id": finding.id, "sandbox_verification": sb.model_dump()},
                is_error=False,
            )

        if name == "veripr_decide_finding":
            run_id = str(args.get("run_id") or "").strip()
            finding_id = str(args.get("finding_id") or "").strip()
            decision = str(args.get("decision") or "").strip().lower()
            reason = str(args.get("reason") or "").strip()
            if decision not in {"approved", "rejected"}:
                return _tool_result({"ok": False, "error": f"Invalid decision: {decision!r}"}, is_error=True)
            run = self.memory.get_run(run_id)
            if run is None:
                return _tool_result({"ok": False, "error": f"Run not found: {run_id}"}, is_error=True)
            finding = _find_finding(run, finding_id)
            if finding is None:
                return _tool_result({"ok": False, "error": f"Finding not found: {finding_id}"}, is_error=True)
            finding.human_decision = decision  # type: ignore[assignment]
            self.memory.save_run(run)
            if decision == "rejected":
                self.memory.record_feedback(
                    repo_path=run.repo_path,
                    path=finding.path,
                    title=finding.title,
                    existing_code=finding.existing_code,
                    decision="rejected",
                    rule_matched=finding.rule_matched,
                    reason=reason,
                    owner_id=run.owner_id or "local",
                )
            self.traject_layer.record_feedback_event(run, finding, decision, reason)
            return _tool_result(
                {
                    "ok": True,
                    "run_id": run.run_id,
                    "finding_id": finding.id,
                    "human_decision": finding.human_decision,
                    "reason": reason,
                }
            )

        if name == "veripr_apply_patch":
            run_id = str(args.get("run_id") or "").strip()
            finding_id = str(args.get("finding_id") or "").strip()
            run = self.memory.get_run(run_id)
            if run is None:
                return _tool_result({"ok": False, "error": f"Run not found: {run_id}"}, is_error=True)
            finding = _find_finding(run, finding_id)
            if finding is None:
                return _tool_result({"ok": False, "error": f"Finding not found: {finding_id}"}, is_error=True)
            ok, message = apply_approved_patch(run.repo_path, finding, allow_unverified_override=False)
            if not ok:
                return _tool_result({"ok": False, "applied": False, "error": message}, is_error=True)
            finding.human_decision = "applied"
            self.memory.save_run(run)
            self.traject_layer.record_feedback_event(run, finding, "applied", message)
            return _tool_result({"ok": True, "applied": True, "message": message, "run_id": run.run_id, "finding_id": finding.id})

        if name == "veripr_trajectdb_query":
            sql = str(args.get("sql") or "")
            valid, cleaned_or_err = validate_readonly_sql(sql)
            if not valid:
                return _tool_result({"ok": False, "error": cleaned_or_err}, is_error=True)
            try:
                result = self.traject_layer.query_sql(cleaned_or_err)
                return _tool_result({"ok": True, **result})
            except Exception as exc:
                return _tool_result({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, is_error=True)

        if name == "veripr_branch_review":
            run_id = str(args.get("run_id") or "").strip()
            parent = self.memory.get_run(run_id)
            if parent is None:
                return _tool_result({"ok": False, "error": f"Run not found: {run_id}"}, is_error=True)
            agent = VeriPRAgent(
                backend=self.agent_backend,
                model=args.get("model") or parent.model,
                memory=self.memory,
                traject_layer=self.traject_layer,
            )
            branched = agent.branch_review(
                parent,
                from_step=int(args.get("from_step") or 0),
                branch_name=args.get("branch_name") or None,
                model=args.get("model") or None,
                rule_preset=args.get("rule_preset") or None,
                prompt_override=args.get("prompt_override") or None,
                owner_id=parent.owner_id or "local",
            )
            diff = self.traject_layer.diff_trajectories(parent, branched)
            return _tool_result({"ok": True, "branch_run": _summarize_run(branched), "diff": diff})

        return _tool_result({"ok": False, "error": f"Unknown tool: {name}"}, is_error=True)

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = str(msg.get("method") or "")
        msg_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if msg_id is None:
            return None

        if method == "initialize":
            requested = str(params.get("protocolVersion") or "")
            version = requested if requested in _SUPPORTED_PROTOCOL_VERSIONS else _SUPPORTED_PROTOCOL_VERSIONS[0]
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": _SERVER_NAME, "version": _SERVER_VERSION},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": MCP_TOOLS}}

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                result = self._call_tool(tool_name, tool_args)
            except Exception as exc:
                result = _tool_result({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, is_error=True)
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def run_stdio_server(db_path: str | Path | None = None) -> int:
    server = McpServer(db_path=db_path)
    out = sys.stdout
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            out.write(json.dumps(err_resp) + "\n")
            out.flush()
            continue
        if not isinstance(msg, dict):
            continue
        resp = server.handle_message(msg)
        if resp is not None:
            out.write(json.dumps(resp) + "\n")
            out.flush()
    return 0


def generate_mcp_client_configs(db_path: str | Path | None = None) -> dict[str, Any]:
    repo_root = str(Path(__file__).resolve().parents[1])
    args = ["-m", "veripr.cli"]
    if db_path:
        args.extend(["--db", str(db_path)])
    args.append("mcp")
    env: dict[str, str] = {}
    venv_site = Path(repo_root) / ".venv" / "Lib" / "site-packages"
    if venv_site.is_dir():
        env["PYTHONPATH"] = f"{venv_site}{os.pathsep}{repo_root}"
    else:
        env["PYTHONPATH"] = repo_root

    entry: dict[str, Any] = {"command": sys.executable, "args": args, "env": env}
    return {
        "claude": {"mcpServers": {"veripr": entry}},
        "cursor": {"mcpServers": {"veripr": entry}},
        "vscode": {"servers": {"veripr": {"type": "stdio", **entry}}},
        "codex": {"mcp_servers": {"veripr": entry}},
        "antigravity": {"mcpServers": {"veripr": entry}},
    }
