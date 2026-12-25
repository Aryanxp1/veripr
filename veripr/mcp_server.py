from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .agent import VeriPRAgent
from .github_bridge import apply_approved_patch
from .memory import VeriPRMemoryStore
from .models import Finding, ReviewRun
from .sandbox import docker_daemon_available, verify_patch_in_sandbox
from .trajectory import VeriPRTrajectLayer, validate_readonly_sql

_SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
_SERVER_NAME = "veripr-mcp"
_SERVER_VERSION = "0.2.0"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "veripr_status",
        "description": (
            "Check VeriPR engine readiness: active LLM model, Future AGI keys, "
            "Docker daemon availability, TrajectDB status, and reviewed repository count."
        ),
        "annotations": {
            "title": "VeriPR Engine Status",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "veripr_review_diff",
        "description": (
            "Run a grounded VeriPR code review on a local git repository or GitHub PR. "
            "Every returned verified finding is backed by immutable [[obs-id]] tool observations "
            "and verbatim code anchors; hallucinations are quarantined."
        ),
        "annotations": {
            "title": "Run Grounded PR Review",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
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
        "annotations": {
            "title": "Read Observation Evidence",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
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
        "annotations": {
            "title": "Verify Patch in Offline Docker",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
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
        "description": (
            "Record an automated agent triage recommendation ('approved' or 'rejected'). "
            "Server-side policy prevents MCP agents from granting independent human approval: "
            "approving a patch requires explicit human authorization in VeriPR Studio (/studio), "
            "VS Code/Cursor, Mobile Companion, or `veripr decide` CLI before `veripr_apply_patch` can run."
        ),
        "annotations": {
            "title": "Record Agent Triage Recommendation",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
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
            "Fail-closed patch application enforced server-side: refuses unless the finding is verified, "
            "approved via an authenticated interactive VeriPR UI session (Studio, Desktop, or Mobile — never MCP or CLI), "
            "carries a valid short-lived single-use approval_token matching the exact patch hash, "
            "passes single-target validation, AND passed offline Docker --network=none verification "
            "(ran=true, ok=true, verification_status='verified')."
        ),
        "annotations": {
            "title": "Apply Human-Approved Docker-Verified Patch",
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
            "openWorldHint": False,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "finding_id": {"type": "string"},
                "approval_token": {
                    "type": "string",
                    "description": "Single-use short-lived approval token minted by an authenticated VeriPR UI confirmation.",
                },
            },
            "required": ["run_id", "finding_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "veripr_trajectdb_query",
        "description": "Run a strictly read-only SQL or ATQL query (SELECT, SHOW TREE, ANALYZE CACHE, DIFF TRAJECTORIES) against TrajectDB.",
        "annotations": {
            "title": "Query TrajectDB (Read-Only)",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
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
        "annotations": {
            "title": "Counterfactual Branch Review",
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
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

MCP_RESOURCES: list[dict[str, Any]] = [
    {
        "uri": "veripr://health",
        "name": "VeriPR Engine Health",
        "description": "Live status of LLM configuration, Future AGI keys, Docker sandbox daemon, and TrajectDB.",
        "mimeType": "application/json",
    },
    {
        "uri": "veripr://runs/recent",
        "name": "Recent Review Runs",
        "description": "Latest grounded PR review sessions persisted in VeriPR's SQLite store.",
        "mimeType": "application/json",
    },
]

MCP_RESOURCE_TEMPLATES: list[dict[str, Any]] = [
    {
        "uriTemplate": "veripr://runs/{run_id}",
        "name": "Review Run Details",
        "description": "Verified findings, blocked hallucinations, check labels, and observations for a specific run.",
        "mimeType": "application/json",
    },
]

MCP_PROMPTS: list[dict[str, Any]] = [
    {
        "name": "pre_pr_audit",
        "description": "Verify local uncommitted/staged changes with VeriPR before opening a Pull Request.",
        "arguments": [
            {"name": "repo_path", "description": "Path to local git repository (default: .)", "required": False},
            {"name": "mode", "description": "Diff mode: staged, workspace, or auto", "required": False},
        ],
    },
    {
        "name": "security_counterfactual",
        "description": "Branch an existing VeriPR review from Step 0 using stricter security_api.md rules and compare results.",
        "arguments": [
            {"name": "run_id", "description": "Existing VeriPR run_id to fork", "required": True},
            {"name": "rule_preset", "description": "Rule preset to apply (default: security_api.md)", "required": False},
        ],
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

    def _build_status_payload(self) -> dict[str, Any]:
        docker_ok, docker_detail = docker_daemon_available(timeout=2.0)
        try:
            tdb = self.traject_layer.status()
        except Exception as exc:
            tdb = {"reachable": False, "error": str(exc)}
        return {
            "status": "ok",
            "version": _SERVER_VERSION,
            "model": (os.getenv("VERIPR_MODEL") or "gemini-3.5-flash-lite").strip(),
            "has_llm_key": bool((os.getenv("VERIPR_API_KEY") or "").strip()),
            "has_future_agi_keys": bool(
                (os.getenv("FI_API_KEY") or "").strip() and (os.getenv("FI_SECRET_KEY") or "").strip()
            ),
            "docker_available": docker_ok,
            "docker_detail": docker_detail,
            "trajectdb": {
                "reachable": bool(tdb.get("reachable")),
                "url": tdb.get("url", ""),
                "span_count": int(tdb.get("span_count") or 0),
                "trace_count": int(tdb.get("trace_count") or 0),
            },
            "repos_count": len(self.memory.list_repos(limit=500)),
        }

    def _validate_tool_args(self, name: str, args: dict[str, Any]) -> str | None:
        tool_def = next((t for t in MCP_TOOLS if t["name"] == name), None)
        if tool_def is None:
            return None
        schema = tool_def.get("inputSchema") or {}
        props = schema.get("properties") or {}
        if schema.get("additionalProperties") is False:
            extra = sorted(k for k in args.keys() if k not in props)
            if extra:
                return f"Unexpected argument(s) for {name}: {', '.join(extra)}"
        for req_key in schema.get("required") or []:
            val = args.get(req_key)
            if val is None or (isinstance(val, str) and not val.strip()):
                return f"Missing required argument '{req_key}' for {name}"
        return None

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        arg_err = self._validate_tool_args(name, args)
        if arg_err:
            return _tool_result({"ok": False, "error": arg_err}, is_error=True)

        if name == "veripr_status":
            return _tool_result(self._build_status_payload())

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
            finding.agent_recommended_decision = decision  # type: ignore[assignment]
            finding.agent_recommendation_reason = reason or f"Recommended by MCP agent at {datetime.now(timezone.utc).isoformat()}"
            self.memory.save_run(run)
            if decision == "approved":
                return _tool_result(
                    {
                        "ok": False,
                        "requires_human_approval": True,
                        "run_id": run.run_id,
                        "finding_id": finding.id,
                        "human_decision": finding.human_decision,
                        "human_decision_source": finding.human_decision_source,
                        "agent_recommended_decision": "approved",
                        "error": (
                            "Automated MCP agents cannot grant independent human approval. "
                            "Confirm approval in an authenticated VeriPR Studio (/studio), Desktop, or Mobile Companion UI session "
                            "to receive a single-use approval_token before applying a patch."
                        ),
                    },
                    is_error=True,
                )
            return _tool_result(
                {
                    "ok": True,
                    "recorded_as": "agent_recommendation",
                    "run_id": run.run_id,
                    "finding_id": finding.id,
                    "human_decision": finding.human_decision,
                    "human_decision_source": finding.human_decision_source,
                    "agent_recommended_decision": "rejected",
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
            ok, message = apply_approved_patch(
                run.repo_path,
                finding,
                allow_unverified_override=False,
                require_trusted_approval_source=True,
                approval_token=str(args.get("approval_token") or ""),
                memory=self.memory,
                owner_id=run.owner_id or "local",
                run_id=run.run_id,
                require_authorization=True,
            )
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

    def _read_resource(self, uri: str) -> tuple[bool, dict[str, Any]]:
        clean = (uri or "").strip()
        if clean == "veripr://health":
            return True, {
                "contents": [
                    {
                        "uri": clean,
                        "mimeType": "application/json",
                        "text": json.dumps(self._build_status_payload(), indent=2),
                    }
                ]
            }
        if clean == "veripr://runs/recent":
            runs = self.memory.list_runs(limit=20)
            return True, {
                "contents": [
                    {
                        "uri": clean,
                        "mimeType": "application/json",
                        "text": json.dumps({"count": len(runs), "runs": runs}, indent=2, default=str),
                    }
                ]
            }
        if clean.startswith("veripr://runs/"):
            run_id = clean[len("veripr://runs/") :].strip()
            run = self.memory.get_run(run_id)
            if run is None:
                return False, {"code": -32002, "message": f"Resource not found: {clean}"}
            return True, {
                "contents": [
                    {
                        "uri": clean,
                        "mimeType": "application/json",
                        "text": json.dumps(_summarize_run(run), indent=2, default=str),
                    }
                ]
            }
        return False, {"code": -32002, "message": f"Resource not found: {clean}"}

    def _get_prompt(self, name: str, args: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        if name == "pre_pr_audit":
            repo_path = str(args.get("repo_path") or ".").strip()
            mode = str(args.get("mode") or "staged").strip()
            return True, {
                "description": "Grounded pre-PR audit with Docker verification gate.",
                "messages": [
                    {
                        "role": "user",
                        "content": {
                            "type": "text",
                            "text": (
                                f"Run `veripr_review_diff` on repo_path='{repo_path}' with mode='{mode}'. "
                                "Inspect every verified finding's `[[obs-id]]` evidence and check_label "
                                "(`turing`, `local fallback`, or `unverified`). For any finding with a candidate patch, "
                                "call `veripr_verify_patch_docker` first and ask me for explicit approval before "
                                "calling `veripr_decide_finding` or `veripr_apply_patch`."
                            ),
                        },
                    }
                ],
            }
        if name == "security_counterfactual":
            run_id = str(args.get("run_id") or "").strip()
            rule_preset = str(args.get("rule_preset") or "security_api.md").strip()
            if not run_id:
                return False, {"code": -32602, "message": "Missing required prompt argument: run_id"}
            return True, {
                "description": "Counterfactual rule comparison via TrajectDB branch.",
                "messages": [
                    {
                        "role": "user",
                        "content": {
                            "type": "text",
                            "text": (
                                f"Call `veripr_branch_review` on run_id='{run_id}' with from_step=0 and "
                                f"rule_preset='{rule_preset}'. Summarize every newly caught vulnerability, "
                                "changed finding status, and check_label delta between the base and branch runs."
                            ),
                        },
                    }
                ],
            }
        return False, {"code": -32602, "message": f"Unknown prompt: {name}"}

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
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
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

        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": MCP_RESOURCES}}

        if method == "resources/templates/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"resourceTemplates": MCP_RESOURCE_TEMPLATES}}

        if method == "resources/read":
            ok, payload = self._read_resource(str(params.get("uri") or ""))
            if ok:
                return {"jsonrpc": "2.0", "id": msg_id, "result": payload}
            return {"jsonrpc": "2.0", "id": msg_id, "error": payload}

        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"prompts": MCP_PROMPTS}}

        if method == "prompts/get":
            prompt_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            ok, payload = self._get_prompt(str(params.get("name") or ""), prompt_args)
            if ok:
                return {"jsonrpc": "2.0", "id": msg_id, "result": payload}
            return {"jsonrpc": "2.0", "id": msg_id, "error": payload}

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def run_stdio_server(db_path: str | Path | None = None) -> int:
    protocol_out = sys.stdout
    orig_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        server = McpServer(db_path=db_path)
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
                protocol_out.write(json.dumps(err_resp) + "\n")
                protocol_out.flush()
                continue
            if not isinstance(msg, dict):
                continue
            resp = server.handle_message(msg)
            if resp is not None:
                protocol_out.write(json.dumps(resp) + "\n")
                protocol_out.flush()
        return 0
    finally:
        sys.stdout = orig_stdout


def _discover_venv_site_packages(repo_root: Path) -> str:
    win_site = repo_root / ".venv" / "Lib" / "site-packages"
    if win_site.is_dir():
        return f"{win_site}{os.pathsep}{repo_root}"
    posix_lib = repo_root / ".venv" / "lib"
    if posix_lib.is_dir():
        matches = sorted(p for p in posix_lib.glob("python*/site-packages") if p.is_dir())
        if matches:
            return f"{matches[0]}{os.pathsep}{repo_root}"
    return str(repo_root)


def generate_mcp_client_configs(db_path: str | Path | None = None) -> dict[str, Any]:
    repo_root = Path(__file__).resolve().parents[1]
    args = ["-m", "veripr.cli"]
    if db_path:
        args.extend(["--db", str(db_path)])
    args.append("mcp")
    env = {"PYTHONPATH": _discover_venv_site_packages(repo_root)}
    entry: dict[str, Any] = {"command": sys.executable, "args": args, "env": env}
    return {
        "claude": {"mcpServers": {"veripr": entry}},
        "cursor": {"mcpServers": {"veripr": entry}},
        "vscode": {"servers": {"veripr": {"type": "stdio", **entry}}},
        "codex": {"mcp_servers": {"veripr": entry}},
        "antigravity": {"mcpServers": {"veripr": entry}},
    }
