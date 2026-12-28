from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .memory import VeriPRMemoryStore
from . import __version__
from .models import Finding, ReviewRun
from .paths import resolve_veripr_home
from .reporting import finding_compare_key
from .telemetry import refresh_trajectdb_exporter

_HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,79}$")
_SQL_STRING_LITERAL_RE = re.compile(r"'(?:''|[^'])*'")
_ALLOWED_SQL_HEADS = {
    "SELECT",
    "WITH",
    "SHOW",
    "EXPLAIN",
    "DIFF",
    "ANALYZE",
    "HYBRID",
    "CLUSTER",
    "SEARCH",
    "DESCRIBE",
    "MINE",
    "STATS",
}
_OWNED_PRESET_IDS = frozenset(
    {"trace_spans", "show_tree", "show_timeline", "trace_scores", "analyze_cache"}
)
_FORBIDDEN_SQL_TOKENS = re.compile(
    r"\b(DROP|DELETE|TRUNCATE|ALTER|INSERT|UPDATE|CREATE|REPLACE|VACUUM|RESTORE|COMPACT|MERGE|COPY|EXPORT|IMPORT|ATTACH|DETACH|PRAGMA|CALL|EXEC|EXECUTE|GRANT|REVOKE|LOAD|INSTALL|SET|CHECKPOINT|OUTFILE|DUMPFILE)\b",
    re.IGNORECASE,
)
_FORBIDDEN_SQL_FUNCTIONS = re.compile(
    r"\b(file|url|s3|hdfs|remote|load_extension)\s*\(",
    re.IGNORECASE,
)


def sanitize_branch_name(branch_name: str) -> str:
    """Validate a TrajectDB branch name against path traversal and malformed characters."""
    cleaned = (branch_name or "").strip()
    if not cleaned or ".." in cleaned or "//" in cleaned or cleaned.endswith("/") or not _SAFE_BRANCH_RE.match(cleaned):
        raise ValueError(f"Invalid branch name {branch_name!r}: use 1..80 chars of [A-Za-z0-9._/-] without '..'.")
    return cleaned


def default_trajectdb_url() -> str:
    return (os.getenv("TRAJECTDB_URL") or "http://127.0.0.1:4318").strip().rstrip("/")


def trajectdb_binary_path() -> Path | None:
    env_bin = (os.getenv("TRAJECTDB_BIN") or "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file():
            return p
    on_path = shutil.which("trajectdb")
    if on_path:
        return Path(on_path)
    exe_name = "trajectdb.exe" if os.name == "nt" else "trajectdb"
    for base in (Path.home() / ".veripr", resolve_veripr_home()):
        candidate = base / "bin" / exe_name
        if candidate.is_file():
            return candidate
    return None


def trajectdb_data_dir() -> Path:
    custom = (os.getenv("TRAJECTDB_DATA_DIR") or "").strip()
    if custom:
        return Path(custom).expanduser()
    return resolve_veripr_home() / "trajectdb_data"


def _pid_file_path() -> Path:
    return resolve_veripr_home() / "trajectdb.pid"


def _cleanup_spawned_process(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
    except Exception:
        pass


def canonical_trace_id(trace_id: str | None, fallback_key: str) -> str:
    raw = (trace_id or "").strip().lower()
    if _HEX32_RE.match(raw):
        return raw
    return hashlib.sha256(fallback_key.encode("utf-8")).hexdigest()[:32]


def _deterministic_span_id(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


def _iso_to_ns(iso_str: str | None) -> int:
    if not iso_str:
        return time.time_ns()
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1_000_000_000)
    except Exception:
        return time.time_ns()


def _safe_sql_literal(value: str) -> str:
    return value.replace("'", "''")


def validate_readonly_sql(sql: str) -> tuple[bool, str]:
    """Ensure interactive Studio/CLI TrajectDB queries are read-only or ATQL diagnostics."""
    cleaned = (sql or "").strip()
    if not cleaned:
        return False, "SQL query cannot be empty."
    if len(cleaned) > 8000:
        return False, "SQL query exceeds maximum allowed length (8000 chars)."
    stripped = cleaned.rstrip(";").strip()
    if not stripped:
        return False, "SQL query cannot be empty."
    without_strings = _SQL_STRING_LITERAL_RE.sub("''", stripped)
    if ";" in without_strings:
        return False, "Multiple SQL statements per query are disallowed in read-only explorer mode."
    if "--" in without_strings or "/*" in without_strings or "*/" in without_strings or "#" in without_strings:
        return False, "SQL comments (--, /* */, or #) are disallowed in read-only explorer mode."
    first_word = re.split(r"\s+", stripped, maxsplit=1)[0].upper()
    if first_word not in _ALLOWED_SQL_HEADS:
        return (
            False,
            f"Unsupported statement {first_word!r}; allowed read/diagnostic prefixes: {', '.join(sorted(_ALLOWED_SQL_HEADS))}.",
        )
    if _FORBIDDEN_SQL_TOKENS.search(without_strings) or _FORBIDDEN_SQL_FUNCTIONS.search(without_strings):
        return False, "Destructive, mutating, or external-I/O SQL keywords/functions are forbidden in Trajectory SQL Console."
    return True, stripped


_TRACE_LITERAL = r"'([0-9a-f]{32})'"
_OWNER_SELECT = re.compile(
    rf"select (.+?) from (spans|scores) where trace_id *= *{_TRACE_LITERAL}"
    r"(?: order by ([a-z_]+)(?: (asc|desc))?)?(?: limit ([0-9]{1,4}))?",
    re.ASCII | re.IGNORECASE,
)
_OWNER_COLUMNS = {
    "spans": frozenset(
        "trace_id span_id parent_span_id step_index name kind model tool_name status duration_ms "
        "start_ns end_ns input_tokens output_tokens cost_usd attributes conversation_id agent_name".split()
    ),
    "scores": frozenset("trace_id span_id name value_num source rationale experiment_id".split()),
}


def compile_owned_query(sql: str) -> tuple[str, tuple[str, ...]] | None:
    """Build a closed subset of SQL/ATQL. Never splice a caller's SQL fragment into a query."""
    valid, statement = validate_readonly_sql(sql)
    if not valid or not statement.isascii():
        return None
    normalized = " ".join(statement.lower().split())
    for command in ("show tree", "show timeline", "analyze cache"):
        match = re.fullmatch(f"{command} {_TRACE_LITERAL}", normalized)
        if match:
            return f"{command.upper()} '{match[1]}'", match.groups()
    diff = re.fullmatch(rf"diff trajectories {_TRACE_LITERAL} vs {_TRACE_LITERAL}", normalized)
    if diff:
        return f"DIFF TRAJECTORIES '{diff[1]}' VS '{diff[2]}'", diff.groups()

    match = _OWNER_SELECT.fullmatch(normalized)
    if not match:
        return None
    projection, table, tid, order, direction, limit = match.groups()
    # Preserve the exact Studio projections (including ROUND and aliases).
    for preset in preset_sql_queries(tid):
        if preset["id"] in {"trace_spans", "trace_scores"} and normalized == preset["sql"].lower():
            return preset["sql"], (tid,)
    columns = _OWNER_COLUMNS[table]
    fields = [field.strip() for field in projection.split(",")]
    if projection not in {"*", "count(*)"} and not set(fields) <= columns:
        return None
    query = f"SELECT {', '.join(fields)} FROM {table} WHERE trace_id = '{tid}'"
    if order:
        if order not in columns:
            return None
        query += f" ORDER BY {order} {(direction or 'asc').upper()}"
    if limit:
        query += f" LIMIT {int(limit)}"
    return query, (tid,)


def preset_sql_queries(trace_id: str = "", parent_trace_id: str = "") -> list[dict[str, str]]:
    tid = canonical_trace_id(trace_id, "sample") if trace_id else ""
    presets: list[dict[str, str]] = []
    if tid:
        safe_tid = _safe_sql_literal(tid)
        presets.extend(
            [
                {
                    "id": "trace_spans",
                    "label": "Trace Spans",
                    "sql": (
                        "SELECT step_index, kind, name, model, tool_name, status, ROUND(duration_ms, 2) AS duration_ms "
                        f"FROM spans WHERE trace_id = '{safe_tid}' ORDER BY step_index ASC"
                    ),
                },
                {
                    "id": "show_tree",
                    "label": "ATQL Call Tree",
                    "sql": f"SHOW TREE '{safe_tid}'",
                },
                {
                    "id": "show_timeline",
                    "label": "ATQL Timeline",
                    "sql": f"SHOW TIMELINE '{safe_tid}'",
                },
                {
                    "id": "trace_scores",
                    "label": "Eval & HITL Scores",
                    "sql": (
                        "SELECT name, ROUND(value_num, 4) AS score, source, rationale "
                        f"FROM scores WHERE trace_id = '{safe_tid}'"
                    ),
                },
                {
                    "id": "analyze_cache",
                    "label": "Analyze KV Cache",
                    "sql": f"ANALYZE CACHE '{safe_tid}'",
                },
            ]
        )
        if parent_trace_id:
            safe_parent = _safe_sql_literal(canonical_trace_id(parent_trace_id, "parent"))
            presets.append(
                {
                    "id": "diff_merkle",
                    "label": "Diff Merkle Trajectories",
                    "sql": f"DIFF TRAJECTORIES '{safe_parent}' VS '{safe_tid}'",
                }
            )
    presets.extend(
        [
            {
                "id": "recent_runs",
                "label": "Recent VeriPR Runs",
                "sql": (
                    "SELECT trace_id, agent_name, model, conversation_id AS branch, status, "
                    "ROUND(duration_ms, 1) AS duration_ms, input_tokens + output_tokens AS tokens "
                    "FROM spans WHERE name = 'veripr.run' ORDER BY start_ns DESC LIMIT 25"
                ),
            },
            {
                "id": "model_summary",
                "label": "Model Latency & Token Breakdown",
                "sql": (
                    "SELECT model, COUNT(*) AS span_count, ROUND(AVG(duration_ms), 1) AS avg_ms, "
                    "SUM(input_tokens + output_tokens) AS total_tokens "
                    "FROM spans WHERE model != '' GROUP BY model ORDER BY span_count DESC"
                ),
            },
            {
                "id": "eval_failures",
                "label": "Quarantined & Low-Score Findings",
                "sql": (
                    "SELECT trace_id, name, status, attributes FROM spans "
                    "WHERE kind IN ('EVAL', 'GUARDRAIL') AND status != 'OK' ORDER BY start_ns DESC LIMIT 25"
                ),
            },
        ]
    )
    return presets


class VeriPRTrajectLayer:
    """TrajectDB trajectory layer layered cleanly alongside VeriPR SQLite & Future AGI TraceAI."""

    def __init__(
        self,
        url: str | None = None,
        *,
        api_key: str | None = None,
        timeout: float = 5.0,
    ) -> None:
        self.url = (url or default_trajectdb_url()).strip().rstrip("/")
        self.api_key = (api_key or os.getenv("TRAJECTDB_API_KEY") or "").strip() or None
        self.timeout = timeout

    @staticmethod
    def sdk_available() -> bool:
        try:
            import trajectdb  # noqa: F401

            return True
        except ImportError:
            return False

    def _client(self):
        import trajectdb

        return trajectdb.TrajectClient(
            self.url,
            timeout=self.timeout,
            api_key=self.api_key,
            max_retries=1,
        )

    def status(self) -> dict[str, Any]:
        bin_path = trajectdb_binary_path()
        sdk_ok = self.sdk_available()
        base: dict[str, Any] = {
            "url": self.url,
            "otlp_endpoint": f"{self.url}/v1/traces",
            "sdk_installed": sdk_ok,
            "binary_installed": bin_path is not None,
            "binary_path": str(bin_path) if bin_path else "",
            "data_dir": str(trajectdb_data_dir()),
            "reachable": False,
            "engine": "",
            "span_count": 0,
            "trace_count": 0,
            "score_count": 0,
            "branches": [],
            "error": "",
            "start_hint": (
                "Run `veripr trajectdb start` (or `trajectdb serve --bind 127.0.0.1:4318`) to enable live SQL, timelines, and CoW branching."
            ),
        }
        if not sdk_ok:
            base["error"] = (
                "Python `trajectdb` SDK is not installed in this environment. Install via: "
                "pip install \"trajectdb @ git+https://github.com/future-agi/trajectdb.git#subdirectory=sdk/python\""
            )
            return base

        client = self._client()
        try:
            health = client.health()
            base["reachable"] = str(health.get("status", "")).lower() == "ok"
            base["engine"] = str(health.get("engine") or "trajectdb")
            try:
                sp_res = client.query("SELECT COUNT(*) AS n FROM spans")
                base["span_count"] = int(((sp_res.get("rows") or [{}])[0]).get("n") or 0)
            except Exception:
                pass
            try:
                tr_res = client.query("SELECT COUNT(DISTINCT trace_id) AS n FROM spans")
                base["trace_count"] = int(((tr_res.get("rows") or [{}])[0]).get("n") or 0)
            except Exception:
                pass
            try:
                sc_res = client.query("SELECT COUNT(*) AS n FROM scores")
                base["score_count"] = int(((sc_res.get("rows") or [{}])[0]).get("n") or 0)
            except Exception:
                pass
            try:
                br_res = client.list_branches()
                base["branches"] = br_res.get("branches") or []
            except Exception:
                base["branches"] = []
        except Exception as exc:
            base["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            client.close()
        return base

    def query_sql(self, sql: str) -> dict[str, Any]:
        ok, cleaned_or_err = validate_readonly_sql(sql)
        if not ok:
            raise ValueError(cleaned_or_err)
        if not self.sdk_available():
            raise RuntimeError("TrajectDB Python SDK is not installed.")
        client = self._client()
        try:
            return client.query(cleaned_or_err)
        finally:
            client.close()

    def analyze_run_cache(self, run: ReviewRun) -> dict[str, Any]:
        """Return owner-scoped per-round KV-cache metrics for a run, enriched by TrajectDB when reachable."""
        trace_id = canonical_trace_id(run.trace_id, run.run_id)
        turns: list[dict[str, Any]] = []
        for cp in run.checkpoints:
            if cp.kind != "LLM":
                continue
            attrs = cp.attributes or {}
            turns.append(
                {
                    "round": int(attrs.get("round", cp.step_index)),
                    "step_index": int(cp.step_index),
                    "prompt_tokens": int(attrs.get("prompt_tokens", cp.tokens or 0)),
                    "completion_tokens": int(attrs.get("completion_tokens", 0)),
                    "cached_tokens": int(attrs.get("cached_tokens", 0)),
                    "prefix_preserved": bool(attrs.get("prefix_preserved", True)),
                    "prefix_hash": str(attrs.get("prefix_hash") or ""),
                }
            )
        payload: dict[str, Any] = {
            "run_id": run.run_id,
            "owner_id": run.owner_id or "local",
            "trace_id": trace_id,
            "prompt_tokens": int(run.metrics.prompt_tokens or 0),
            "completion_tokens": int(run.metrics.completion_tokens or 0),
            "cached_prompt_tokens": int(run.metrics.cached_prompt_tokens or 0),
            "cache_prefix_breaks": int(run.metrics.cache_prefix_breaks or 0),
            "prompt_cache_hit_ratio": float(run.metrics.prompt_cache_hit_ratio or 0.0),
            "turns": turns,
            "trajectdb_reachable": False,
            "trajectdb_cache_analysis": None,
            "trajectdb_error": "",
        }
        if not self.sdk_available():
            payload["trajectdb_error"] = "trajectdb SDK not installed"
            return payload
        try:
            sql = f"ANALYZE CACHE '{_safe_sql_literal(trace_id)}'"
            payload["trajectdb_cache_analysis"] = self.query_sql(sql)
            payload["trajectdb_reachable"] = True
        except Exception as exc:
            payload["trajectdb_error"] = f"{type(exc).__name__}: {exc}"
        return payload

    def run_owned_preset_query(self, run: ReviewRun, preset_id: str) -> dict[str, Any]:
        """Execute a server-generated, trace-pinned read-only TrajectDB preset strictly for an owned run."""
        cleaned = (preset_id or "").strip()
        if cleaned not in _OWNED_PRESET_IDS:
            allowed = ", ".join(sorted(_OWNED_PRESET_IDS))
            raise ValueError(f"Unsupported owner-scoped preset_id {preset_id!r}; allowed: {allowed}.")
        trace_id = canonical_trace_id(run.trace_id, run.run_id)
        presets = preset_sql_queries(trace_id=trace_id)
        sql = next((p["sql"] for p in presets if p.get("id") == cleaned), "")
        if not sql:
            raise ValueError(f"Preset SQL not available for {cleaned!r}.")
        result = self.query_sql(sql)
        return {
            "run_id": run.run_id,
            "owner_id": run.owner_id or "local",
            "trace_id": trace_id,
            "preset_id": cleaned,
            "sql": sql,
            "result": result,
        }

    def create_replay_checkpoint(self, trace_id: str, step_index: int) -> dict[str, Any]:
        if not self.sdk_available():
            return {"ok": False, "error": "trajectdb SDK not installed", "suggested_fork_trace_id": ""}
        tid = canonical_trace_id(trace_id, f"replay-{step_index}")
        client = self._client()
        try:
            plan = client.create_replay_plan(tid, max(0, int(step_index)))
            return {"ok": True, **plan}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "suggested_fork_trace_id": uuid.uuid4().hex}
        finally:
            client.close()

    def build_run_spans_and_scores(self, run: ReviewRun) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Convert a VeriPR ReviewRun into rich TrajectDB spans + eval/HITL scores."""
        trace_id = canonical_trace_id(run.trace_id, run.run_id)
        repo_id = VeriPRMemoryStore.repo_id_for_path(run.repo_path)
        repo_name = Path(run.repo_path).name or run.repo_path
        branch_name = run.branch_name or "main"
        base_ns = _iso_to_ns(run.created_at)
        dur_ns = max(1_000_000, int(float(run.metrics.duration_ms or 1.0) * 1_000_000))
        parent_trace = canonical_trace_id(run.parent_run_id, run.parent_run_id) if run.parent_run_id else None
        if run.parent_run_id:
            for sp in run.spans:
                if sp.attributes.get("veripr.parent_trace_id"):
                    parent_trace = canonical_trace_id(str(sp.attributes["veripr.parent_trace_id"]), run.parent_run_id)
                    break

        root_span_id = _deterministic_span_id(f"{run.run_id}:root")
        spans: list[dict[str, Any]] = []
        scores: list[dict[str, Any]] = []

        root_span: dict[str, Any] = {
            "trace_id": trace_id,
            "span_id": root_span_id,
            "project_id": repo_id,
            "conversation_id": branch_name,
            "agent_name": "veripr",
            "agent_version": __version__,
            "name": "veripr.run",
            "kind": "AGENT",
            "model": run.model,
            "step_index": 0,
            "start_ns": base_ns,
            "end_ns": base_ns + dur_ns,
            "status": "OK",
            "input_tokens": int(run.metrics.prompt_tokens or run.metrics.total_tokens or 0),
            "output_tokens": int(run.metrics.completion_tokens or 0),
            "output_text": (run.summary_markdown or "")[:2000],
            "attributes": {
                "run_id": run.run_id,
                "owner_id": run.owner_id or "local",
                "repo_id": repo_id,
                "repo_name": repo_name,
                "repo_path": run.repo_path,
                "target_label": run.target_label,
                "branch_name": branch_name,
                "parent_run_id": run.parent_run_id or "",
                "branch_from_step": run.branch_from_step if run.branch_from_step is not None else -1,
                "branch_rule_override": run.branch_rule_override or "",
                "eval_engine": run.eval_engine,
                "files_changed": run.metrics.files_changed,
                "verified_count": run.metrics.verified_count,
                "total_candidates": run.metrics.total_candidates,
                "quarantined_total": max(0, run.metrics.total_candidates - run.metrics.verified_count),
                "avg_faithfulness": run.metrics.avg_faithfulness,
                "avg_groundedness": run.metrics.avg_groundedness,
                "cached_prompt_tokens": int(run.metrics.cached_prompt_tokens or 0),
                "cache_prefix_breaks": int(run.metrics.cache_prefix_breaks or 0),
                "prompt_cache_hit_ratio": float(run.metrics.prompt_cache_hit_ratio or 0.0),
                "rules_matched": json.dumps(run.rules_matched),
                "obs_ids": [o.obs_id for o in run.observations],
            },
        }
        if parent_trace and run.branch_from_step is not None:
            root_span["forked_from_trace"] = parent_trace
            root_span["forked_from_step"] = int(run.branch_from_step)
        spans.append(root_span)

        cursor_ns = base_ns + 100_000
        step_counter = 1

        if run.checkpoints:
            for cp in run.checkpoints:
                cp_ns = max(100_000, int((cp.duration_ms or 0.5) * 1_000_000))
                sp_dict: dict[str, Any] = {
                    "trace_id": trace_id,
                    "span_id": _deterministic_span_id(f"{run.run_id}:cp:{cp.step_index}:{cp.name}"),
                    "parent_span_id": root_span_id,
                    "project_id": repo_id,
                    "conversation_id": branch_name,
                    "agent_name": "veripr",
                    "name": cp.name,
                    "kind": cp.kind if cp.kind in {"AGENT", "LLM", "TOOL", "GUARDRAIL", "EVAL", "CUSTOM"} else "CUSTOM",
                    "model": run.model if cp.kind == "LLM" else "",
                    "tool_name": cp.attributes.get("tool_name", "") if cp.kind == "TOOL" else "",
                    "tool_args": cp.attributes.get("target", "") if cp.kind == "TOOL" else "",
                    "tool_result": cp.attributes.get("summary", "") if cp.kind == "TOOL" else "",
                    "step_index": cp.step_index if cp.step_index > 0 else step_counter,
                    "start_ns": cursor_ns,
                    "end_ns": cursor_ns + cp_ns,
                    "status": "ERROR" if cp.status == "ERROR" else "OK",
                    "input_tokens": (
                        int(cp.attributes.get("prompt_tokens", cp.tokens or 0))
                        if cp.kind == "LLM"
                        else int(cp.tokens or 0)
                    ),
                    "output_tokens": (
                        int(cp.attributes.get("completion_tokens", 0))
                        if cp.kind == "LLM"
                        else 0
                    ),
                    "output_text": cp.label,
                    "attributes": {
                        "run_id": run.run_id,
                        "owner_id": run.owner_id or "local",
                        "branch_name": branch_name,
                        "obs_count": cp.obs_count,
                        "candidate_count": cp.candidate_count,
                        **{k: v for k, v in cp.attributes.items() if isinstance(v, (str, int, float, bool, list))},
                    },
                }
                if cp.kind == "LLM" and cp.messages_snapshot:
                    sp_dict["input_text"] = json.dumps(
                        cp.messages_snapshot, sort_keys=True, ensure_ascii=False, default=str
                    )[:24000]
                if parent_trace and run.branch_from_step is not None and sp_dict["step_index"] >= run.branch_from_step:
                    sp_dict["forked_from_trace"] = parent_trace
                    sp_dict["forked_from_step"] = int(run.branch_from_step)
                spans.append(sp_dict)
                cursor_ns += cp_ns + 50_000
                step_counter = max(step_counter, sp_dict["step_index"] + 1)
        else:
            for obs in run.observations:
                sp_dict = {
                    "trace_id": trace_id,
                    "span_id": _deterministic_span_id(f"{run.run_id}:obs:{obs.obs_id}"),
                    "parent_span_id": root_span_id,
                    "project_id": repo_id,
                    "conversation_id": branch_name,
                    "agent_name": "veripr",
                    "name": f"tool.{obs.tool_name}",
                    "kind": "TOOL",
                    "tool_name": obs.tool_name,
                    "tool_args": obs.target,
                    "tool_result": obs.summary[:1000],
                    "step_index": step_counter,
                    "start_ns": cursor_ns,
                    "end_ns": cursor_ns + 500_000,
                    "status": "OK" if obs.ok else "ERROR",
                    "status_message": obs.error_class,
                    "attributes": {"run_id": run.run_id, "owner_id": run.owner_id or "local", "obs_id": obs.obs_id, "branch_name": branch_name},
                }
                spans.append(sp_dict)
                cursor_ns += 600_000
                step_counter += 1

        for idx, finding in enumerate(run.findings):
            eval_span_id = _deterministic_span_id(f"{run.run_id}:finding:{finding.id}:{idx}")
            is_verified = finding.status == "verified"
            spans.append(
                {
                    "trace_id": trace_id,
                    "span_id": eval_span_id,
                    "parent_span_id": root_span_id,
                    "project_id": repo_id,
                    "conversation_id": branch_name,
                    "agent_name": "veripr",
                    "name": f"eval.{finding.id}",
                    "kind": "GUARDRAIL",
                    "model": run.model,
                    "step_index": step_counter,
                    "start_ns": cursor_ns,
                    "end_ns": cursor_ns + 500_000,
                    "status": "OK" if is_verified else "ERROR",
                    "status_message": finding.filter_reason or finding.status,
                    "output_text": f"[{finding.status}] {finding.title} ({finding.path}:{finding.anchor.start_line})",
                    "attributes": {
                        "run_id": run.run_id,
                        "owner_id": run.owner_id or "local",
                        "branch_name": branch_name,
                        "finding_id": finding.id,
                        "path": finding.path,
                        "severity": finding.severity,
                        "category": finding.category,
                        "rule_matched": finding.rule_matched,
                        "obs_ids": list(finding.citations),
                        "anchored": finding.anchor.anchored,
                        "start_line": finding.anchor.start_line,
                        "eval_engine": finding.eval_verdict.engine,
                        "faithfulness": finding.eval_verdict.faithfulness_score,
                        "groundedness": finding.eval_verdict.groundedness_score,
                        "human_decision": finding.human_decision,
                    },
                }
            )
            cursor_ns += 600_000
            step_counter += 1

            eval_source = "AI_JUDGE" if "turing" in (finding.eval_verdict.engine or "").lower() else "HEURISTIC"
            scores.append(
                {
                    "score_id": _deterministic_span_id(f"{run.run_id}:score:faith:{finding.id}") + eval_span_id,
                    "trace_id": trace_id,
                    "span_id": eval_span_id,
                    "name": f"finding.{finding.id}.faithfulness",
                    "value": float(finding.eval_verdict.faithfulness_score),
                    "source": eval_source,
                    "rationale": finding.filter_reason or f"{finding.status}: {finding.title}",
                    "experiment_id": branch_name,
                }
            )
            scores.append(
                {
                    "score_id": _deterministic_span_id(f"{run.run_id}:score:ground:{finding.id}") + eval_span_id,
                    "trace_id": trace_id,
                    "span_id": eval_span_id,
                    "name": f"finding.{finding.id}.groundedness",
                    "value": float(finding.eval_verdict.groundedness_score),
                    "source": eval_source,
                    "rationale": f"anchor={finding.anchor.anchored} cites={','.join(finding.citations)}",
                    "experiment_id": branch_name,
                }
            )

            if finding.sandbox_verification and finding.sandbox_verification.ran:
                sb_id = _deterministic_span_id(f"{run.run_id}:sandbox:{finding.id}")
                spans.append(
                    {
                        "trace_id": trace_id,
                        "span_id": sb_id,
                        "parent_span_id": eval_span_id,
                        "project_id": repo_id,
                        "conversation_id": branch_name,
                        "agent_name": "veripr",
                        "name": f"sandbox.verify.{finding.id}",
                        "kind": "TOOL",
                        "tool_name": "git_worktree_sandbox",
                        "tool_args": finding.sandbox_verification.command,
                        "tool_result": finding.sandbox_verification.summary,
                        "step_index": step_counter,
                        "start_ns": cursor_ns,
                        "end_ns": cursor_ns + max(100_000, int(finding.sandbox_verification.duration_ms * 1_000_000)),
                        "status": "OK" if finding.sandbox_verification.ok else "ERROR",
                        "attributes": {"run_id": run.run_id, "finding_id": finding.id, "branch_name": branch_name},
                    }
                )
                step_counter += 1
                cursor_ns += 500_000

            if finding.human_decision in {"approved", "rejected", "applied"}:
                hm_id = _deterministic_span_id(f"{run.run_id}:hitl:{finding.id}:{finding.human_decision}")
                spans.append(
                    {
                        "trace_id": trace_id,
                        "span_id": hm_id,
                        "parent_span_id": eval_span_id,
                        "project_id": repo_id,
                        "conversation_id": branch_name,
                        "agent_name": "veripr",
                        "name": f"human.{finding.human_decision}.{finding.id}",
                        "kind": "CUSTOM",
                        "step_index": step_counter,
                        "start_ns": cursor_ns,
                        "end_ns": cursor_ns + 100_000,
                        "status": "OK" if finding.human_decision != "rejected" else "ERROR",
                        "output_text": f"HITL {finding.human_decision} on {finding.id}",
                        "attributes": {"run_id": run.run_id, "finding_id": finding.id, "decision": finding.human_decision},
                    }
                )
                step_counter += 1
                cursor_ns += 200_000
                scores.append(
                    {
                        "score_id": _deterministic_span_id(f"{run.run_id}:score:hitl:{finding.id}") + eval_span_id,
                        "trace_id": trace_id,
                        "span_id": eval_span_id,
                        "name": f"human_decision.{finding.id}",
                        "value": -1.0 if finding.human_decision == "rejected" else 1.0,
                        "source": "HUMAN",
                        "rationale": f"Reviewer marked {finding.human_decision}",
                        "experiment_id": branch_name,
                    }
                )

        run_eval_source = "AI_JUDGE" if "turing" in (run.eval_engine or "").lower() else "HEURISTIC"
        verified_ratio = (
            round(run.metrics.verified_count / max(1, run.metrics.total_candidates), 4)
            if run.metrics.total_candidates > 0
            else 1.0
        )
        scores.extend(
            [
                {
                    "score_id": _deterministic_span_id(f"{run.run_id}:avg_faith") + root_span_id,
                    "trace_id": trace_id,
                    "span_id": root_span_id,
                    "name": "avg_faithfulness",
                    "value": float(run.metrics.avg_faithfulness),
                    "source": run_eval_source,
                    "rationale": f"{run.eval_engine} on {run.target_label}",
                    "experiment_id": branch_name,
                },
                {
                    "score_id": _deterministic_span_id(f"{run.run_id}:avg_ground") + root_span_id,
                    "trace_id": trace_id,
                    "span_id": root_span_id,
                    "name": "avg_groundedness",
                    "value": float(run.metrics.avg_groundedness),
                    "source": run_eval_source,
                    "rationale": f"{run.eval_engine} on {run.target_label}",
                    "experiment_id": branch_name,
                },
                {
                    "score_id": _deterministic_span_id(f"{run.run_id}:verified_ratio") + root_span_id,
                    "trace_id": trace_id,
                    "span_id": root_span_id,
                    "name": "verified_ratio",
                    "value": verified_ratio,
                    "source": "HEURISTIC",
                    "rationale": f"{run.metrics.verified_count}/{run.metrics.total_candidates} verified",
                    "experiment_id": branch_name,
                },
            ]
        )
        # Apply trusted identifiers after merging any checkpoint-provided attributes.
        for span in spans:
            span["attributes"].update(owner_id=run.owner_id or "local", run_id=run.run_id)
        for score in scores:
            score["owner_id"] = run.owner_id or "local"
        return spans, scores

    def _ensure_branch(self, client: Any, branch_name: str, *, description: str = "") -> dict[str, Any] | None:
        if not branch_name or branch_name == "main":
            return None
        try:
            return client.create_branch(branch_name, parent="main", description=description[:240])
        except Exception as exc:
            msg = str(exc).lower()
            if "already exists" in msg or "409" in msg:
                return None
            raise

    def record_run(self, run: ReviewRun) -> tuple[bool, str]:
        """Persist ReviewRun lifecycle spans + eval scores to TrajectDB gracefully."""
        if not self.sdk_available():
            run.trajectdb_synced = False
            run.trajectdb_error = "trajectdb SDK not installed"
            return False, run.trajectdb_error

        spans, scores = self.build_run_spans_and_scores(run)
        client = self._client()
        try:
            branch_meta = None
            if run.branch_name and run.branch_name != "main":
                safe_branch = sanitize_branch_name(run.branch_name)
                desc = f"Branch from {run.parent_run_id or 'root'} @ step {run.branch_from_step or 0}"
                branch_meta = self._ensure_branch(client, safe_branch, description=desc)
                # Try native branch-overlay span write on >=v1.12.1 servers; ignore 404 on v1.12.0.
                try:
                    client._req("POST", f"/api/v1/branches/{quote(safe_branch, safe='')}/spans", {"spans": spans})
                except Exception:
                    pass

            client.ingest_spans(spans)
            for sc in scores:
                client.log_score(
                    sc["trace_id"],
                    sc["name"],
                    sc["value"],
                    span_id=sc.get("span_id"),
                    source=sc.get("source", "HEURISTIC"),
                    rationale=sc.get("rationale", ""),
                    experiment_id=sc.get("experiment_id", ""),
                    # TrajectDB scores expose dataset_item_id but no custom attributes.
                    dataset_item_id=sc["owner_id"],
                )
            run.trajectdb_synced = True
            run.trajectdb_error = ""
            if branch_meta and branch_meta.get("merkle_root_pin") and not run.branch_rule_override:
                run.branch_rule_override = f"cow:{branch_meta['merkle_root_pin'][:12]}"
            return True, ""
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            run.trajectdb_synced = False
            run.trajectdb_error = err
            return False, err
        finally:
            client.close()

    def record_feedback_event(self, run: ReviewRun, finding: Finding, decision: str, reason: str) -> tuple[bool, str]:
        if not self.sdk_available():
            return False, "trajectdb SDK not installed"
        trace_id = canonical_trace_id(run.trace_id, run.run_id)
        repo_id = VeriPRMemoryStore.repo_id_for_path(run.repo_path)
        span_id = _deterministic_span_id(f"{run.run_id}:hitl:{finding.id}:{decision}:{time.time_ns()}")
        eval_span_id = _deterministic_span_id(
            f"{run.run_id}:finding:{finding.id}:{next((i for i, f in enumerate(run.findings) if f.id == finding.id), 0)}"
        )
        now = time.time_ns()
        client = self._client()
        try:
            client.ingest_spans(
                [
                    {
                        "trace_id": trace_id,
                        "span_id": span_id,
                        "parent_span_id": eval_span_id,
                        "project_id": repo_id,
                        "conversation_id": run.branch_name or "main",
                        "agent_name": "veripr",
                        "name": f"human.{decision}.{finding.id}",
                        "kind": "CUSTOM",
                        "step_index": 900 + len(run.findings),
                        "start_ns": now,
                        "end_ns": now + 100_000,
                        "status": "OK" if decision != "rejected" else "ERROR",
                        "output_text": f"HITL {decision}: {reason or finding.title}",
                        "attributes": {
                            "run_id": run.run_id,
                            "finding_id": finding.id,
                            "owner_id": run.owner_id or "local",
                            "decision": decision,
                            "reason": reason,
                        },
                    }
                ]
            )
            client.log_score(
                trace_id,
                f"human_decision.{finding.id}",
                -1.0 if decision == "rejected" else 1.0,
                span_id=eval_span_id,
                source="HUMAN",
                rationale=reason or f"Reviewer marked {decision}",
                experiment_id=run.branch_name or "main",
                dataset_item_id=run.owner_id or "local",
            )
            return True, ""
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
        finally:
            client.close()

    def record_sandbox_event(self, run: ReviewRun, finding: Finding) -> tuple[bool, str]:
        if not self.sdk_available() or not finding.sandbox_verification or not finding.sandbox_verification.ran:
            return False, "unavailable"
        sb = finding.sandbox_verification
        trace_id = canonical_trace_id(run.trace_id, run.run_id)
        repo_id = VeriPRMemoryStore.repo_id_for_path(run.repo_path)
        span_id = _deterministic_span_id(f"{run.run_id}:sandbox:{finding.id}:{time.time_ns()}")
        eval_span_id = _deterministic_span_id(
            f"{run.run_id}:finding:{finding.id}:{next((i for i, f in enumerate(run.findings) if f.id == finding.id), 0)}"
        )
        now = time.time_ns()
        dur_ns = max(100_000, int(sb.duration_ms * 1_000_000))
        client = self._client()
        try:
            client.ingest_spans(
                [
                    {
                        "trace_id": trace_id,
                        "span_id": span_id,
                        "parent_span_id": eval_span_id,
                        "project_id": repo_id,
                        "conversation_id": run.branch_name or "main",
                        "agent_name": "veripr",
                        "name": f"sandbox.verify.{finding.id}",
                        "kind": "TOOL",
                        "tool_name": "git_worktree_sandbox",
                        "tool_args": sb.command,
                        "tool_result": sb.summary[:1000],
                        "step_index": 850 + len(run.findings),
                        "start_ns": now,
                        "end_ns": now + dur_ns,
                        "status": "OK" if sb.ok else "ERROR",
                        "attributes": {"run_id": run.run_id, "owner_id": run.owner_id or "local", "finding_id": finding.id, "exit_code": sb.exit_code},
                    }
                ]
            )
            client.log_score(
                trace_id,
                f"sandbox_verified.{finding.id}",
                1.0 if sb.ok else 0.0,
                span_id=eval_span_id,
                source="HEURISTIC",
                rationale=sb.summary,
                experiment_id=run.branch_name or "main",
                dataset_item_id=run.owner_id or "local",
            )
            return True, ""
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
        finally:
            client.close()

    def get_timeline(self, run: ReviewRun, memory: VeriPRMemoryStore | None = None, *, include_global: bool = False) -> dict[str, Any]:
        """Build unified lifecycle timeline enriched with live TrajectDB tree, scores & siblings."""
        tid = canonical_trace_id(run.trace_id, run.run_id)
        local_steps: list[dict[str, Any]] = []
        for cp in run.checkpoints:
            local_steps.append(
                {
                    "step_index": cp.step_index,
                    "kind": cp.kind,
                    "name": cp.name,
                    "label": cp.label,
                    "obs_count": cp.obs_count,
                    "candidate_count": cp.candidate_count,
                    "tokens": cp.tokens,
                    "duration_ms": cp.duration_ms,
                    "status": cp.status,
                    "replayable": cp.kind in {"GUARDRAIL", "LLM", "TOOL"},
                    "attributes": cp.attributes,
                }
            )
        if not local_steps:
            local_steps.append(
                {
                    "step_index": 0,
                    "kind": "GUARDRAIL",
                    "name": "rules.match",
                    "label": f"Rules resolved across {run.metrics.files_changed} file(s)",
                    "obs_count": 0,
                    "candidate_count": 0,
                    "tokens": 0,
                    "duration_ms": 0.0,
                    "status": "OK",
                    "replayable": True,
                    "attributes": {"rules_matched": run.rules_matched},
                }
            )
            for idx, obs in enumerate(run.observations, start=1):
                local_steps.append(
                    {
                        "step_index": idx,
                        "kind": "TOOL",
                        "name": f"tool.{obs.tool_name}",
                        "label": f"{obs.tool_name}({obs.target}) -> [[{obs.obs_id}]]",
                        "obs_count": idx,
                        "candidate_count": 0,
                        "tokens": 0,
                        "duration_ms": 0.0,
                        "status": "OK" if obs.ok else "ERROR",
                        "replayable": False,
                        "attributes": {"obs_id": obs.obs_id, "target": obs.target},
                    }
                )

        # Gather local lineage (parent & child branches in SQLite, scoped to run owner)
        lineage: list[dict[str, Any]] = []
        if memory is not None:
            all_runs = memory.list_runs(limit=200, owner_id=run.owner_id or "local")
            for cand in all_runs:
                cid = str(cand["run_id"])
                c_parent = cand.get("parent_run_id")
                if (
                    cid == run.parent_run_id
                    or c_parent == run.run_id
                    or (run.parent_run_id and c_parent == run.parent_run_id)
                ):
                    m = cand.get("metrics") or {}
                    ver = int(m.get("verified_count", 0) or 0)
                    tot = int(m.get("total_candidates", 0) or 0)
                    lineage.append(
                        {
                            "run_id": cid,
                            "branch_name": cand.get("branch_name") or "main",
                            "model": cand.get("model") or "",
                            "parent_run_id": c_parent,
                            "branch_from_step": cand.get("branch_from_step"),
                            "verified_count": ver,
                            "quarantined_total": max(0, tot - ver),
                            "avg_faithfulness": float(m.get("avg_faithfulness", 0.0) or 0.0),
                            "created_at": cand.get("created_at") or "",
                        }
                    )

        tdb_live = False
        tdb_err = ""
        tdb_timeline: list[dict[str, Any]] = []
        tdb_tree: dict[str, Any] = {}
        tdb_scores: list[dict[str, Any]] = []
        tdb_cache: dict[str, Any] = {}
        tdb_branches: list[dict[str, Any]] = []

        if self.sdk_available():
            client = self._client()
            try:
                client.health()
                tdb_live = True
                try:
                    tdb_timeline = client.trace_timeline(tid)
                except Exception:
                    tdb_timeline = []
                if not tdb_timeline:
                    # Sync on-demand if SQLite run predated TrajectDB server start
                    synced, sync_err = self.record_run(run)
                    if synced:
                        if memory is not None:
                            memory.save_run(run)
                        try:
                            tdb_timeline = client.trace_timeline(tid)
                        except Exception:
                            tdb_timeline = []
                    elif sync_err:
                        tdb_err = sync_err
                try:
                    tdb_tree = client.trace_tree(tid)
                except Exception:
                    tdb_tree = {}
                try:
                    safe_tid = _safe_sql_literal(tid)
                    sc = client.query(
                        f"SELECT name, ROUND(value_num, 4) AS score, source, rationale, experiment_id "
                        f"FROM scores WHERE trace_id = '{safe_tid}'"
                    )
                    tdb_scores = sc.get("rows") or []
                except Exception:
                    tdb_scores = []
                try:
                    tdb_cache = client.prompt_cache_report(tid)
                except Exception:
                    tdb_cache = {}
                # Branch names are global and may coincide across tenants.
                if include_global:
                    try:
                        tdb_branches = client.list_branches().get("branches") or []
                    except Exception:
                        tdb_branches = []
            except Exception as exc:
                tdb_err = f"{type(exc).__name__}: {exc}"
            finally:
                client.close()
        else:
            tdb_err = "trajectdb Python SDK not installed"

        parent_trace = ""
        if memory is not None and run.parent_run_id:
            p = memory.get_run(run.parent_run_id, owner_id=run.owner_id)
            if p:
                candidate = canonical_trace_id(p.trace_id, p.run_id)
                if include_global or memory.owns_trace(candidate, run.owner_id):
                    parent_trace = candidate

        return {
            "run_id": run.run_id,
            "trace_id": tid,
            "branch_name": run.branch_name,
            "parent_run_id": run.parent_run_id,
            "branch_from_step": run.branch_from_step,
            "branch_rule_override": run.branch_rule_override,
            "trajectdb_live": tdb_live,
            "trajectdb_error": tdb_err,
            "local_steps": local_steps,
            "observations": [o.model_dump() for o in run.observations],
            "findings_summary": [
                {
                    "id": f.id,
                    "title": f.title,
                    "path": f.path,
                    "status": f.status,
                    "severity": f.severity,
                    "rule_matched": f.rule_matched,
                    "faithfulness": f.eval_verdict.faithfulness_score,
                    "groundedness": f.eval_verdict.groundedness_score,
                    "human_decision": f.human_decision,
                    "citations": f.citations,
                    "filter_reason": f.filter_reason,
                }
                for f in run.findings
            ],
            "lineage": lineage,
            "trajectdb_timeline": tdb_timeline,
            "trajectdb_tree": tdb_tree,
            "trajectdb_scores": tdb_scores,
            "trajectdb_cache": tdb_cache,
            "trajectdb_branches": tdb_branches,
            "sql_presets": [
                preset for preset in preset_sql_queries(tid, parent_trace)
                if include_global or preset["id"] in _OWNED_PRESET_IDS or preset["id"] == "diff_merkle"
            ],
        }

    def diff_trajectories(self, base_run: ReviewRun, branch_run: ReviewRun) -> dict[str, Any]:
        """Compare base vs counterfactual branch across findings, gates, metrics, and TrajectDB Merkle DAG."""
        base_map: dict[tuple[str, str, str], Finding] = {}
        for f in base_run.findings:
            base_map.setdefault(finding_compare_key(f), f)
        branch_map: dict[tuple[str, str, str], Finding] = {}
        for f in branch_run.findings:
            branch_map.setdefault(finding_compare_key(f), f)

        only_base: list[dict[str, Any]] = []
        only_branch: list[dict[str, Any]] = []
        status_changed: list[dict[str, Any]] = []
        unchanged: list[dict[str, Any]] = []

        for key, bf in base_map.items():
            cf = branch_map.get(key)
            if cf is None:
                only_base.append(bf.model_dump())
            elif cf.status != bf.status or cf.severity != bf.severity:
                status_changed.append({"base": bf.model_dump(), "branch": cf.model_dump()})
            else:
                unchanged.append(cf.model_dump())

        for key, cf in branch_map.items():
            if key not in base_map:
                only_branch.append(cf.model_dump())

        base_tid = canonical_trace_id(base_run.trace_id, base_run.run_id)
        branch_tid = canonical_trace_id(branch_run.trace_id, branch_run.run_id)
        merkle_diff: dict[str, Any] = {}
        cow_branch_diff: dict[str, Any] = {}

        if self.sdk_available():
            client = self._client()
            try:
                client.health()
                try:
                    safe_a = _safe_sql_literal(base_tid)
                    safe_b = _safe_sql_literal(branch_tid)
                    res = client.query(f"DIFF TRAJECTORIES '{safe_a}' VS '{safe_b}'")
                    merkle_diff = {
                        "summary": res.get("text") or "",
                        "detail": res.get("detail") or ((res.get("rows") or [{}])[0]),
                    }
                except Exception:
                    merkle_diff = {}
                if branch_run.branch_name and branch_run.branch_name != "main":
                    try:
                        cow_branch_diff = client.diff_branches(
                            base_run.branch_name or "main",
                            branch_run.branch_name,
                        )
                    except Exception:
                        cow_branch_diff = {}
            except Exception:
                pass
            finally:
                client.close()

        base_q = max(0, base_run.metrics.total_candidates - base_run.metrics.verified_count)
        br_q = max(0, branch_run.metrics.total_candidates - branch_run.metrics.verified_count)
        return {
            "base": {
                "run_id": base_run.run_id,
                "trace_id": base_tid,
                "branch_name": base_run.branch_name,
                "model": base_run.model,
                "rules_matched": base_run.rules_matched,
                "verified_count": base_run.metrics.verified_count,
                "quarantined_total": base_q,
                "avg_faithfulness": base_run.metrics.avg_faithfulness,
                "avg_groundedness": base_run.metrics.avg_groundedness,
                "tokens": base_run.metrics.total_tokens,
                "duration_ms": base_run.metrics.duration_ms,
                "findings_count": len(base_run.findings),
            },
            "branch": {
                "run_id": branch_run.run_id,
                "trace_id": branch_tid,
                "branch_name": branch_run.branch_name,
                "branch_from_step": branch_run.branch_from_step,
                "branch_rule_override": branch_run.branch_rule_override,
                "model": branch_run.model,
                "rules_matched": branch_run.rules_matched,
                "verified_count": branch_run.metrics.verified_count,
                "quarantined_total": br_q,
                "avg_faithfulness": branch_run.metrics.avg_faithfulness,
                "avg_groundedness": branch_run.metrics.avg_groundedness,
                "tokens": branch_run.metrics.total_tokens,
                "duration_ms": branch_run.metrics.duration_ms,
                "findings_count": len(branch_run.findings),
            },
            "deltas": {
                "verified_delta": branch_run.metrics.verified_count - base_run.metrics.verified_count,
                "quarantined_delta": br_q - base_q,
                "faithfulness_delta": round(
                    branch_run.metrics.avg_faithfulness - base_run.metrics.avg_faithfulness, 4
                ),
                "tokens_delta": branch_run.metrics.total_tokens - base_run.metrics.total_tokens,
                "duration_ms_delta": round(
                    branch_run.metrics.duration_ms - base_run.metrics.duration_ms, 2
                ),
            },
            "only_base": only_base,
            "only_branch": only_branch,
            "status_changed": status_changed,
            "unchanged": unchanged,
            "merkle_diff": merkle_diff,
            "cow_branch_diff": cow_branch_diff,
        }

    def sync_all_runs(self, memory: VeriPRMemoryStore, *, owner_id: str | None = None) -> dict[str, Any]:
        runs = memory.list_runs(limit=100, owner_id=owner_id)
        synced = 0
        failed = 0
        last_err = ""
        for entry in reversed(runs):
            run = memory.get_run(str(entry["run_id"]), owner_id=owner_id)
            if run is None:
                continue
            ok, err = self.record_run(run)
            if ok:
                memory.save_run(run)
                synced += 1
            else:
                failed += 1
                last_err = err
        return {"total": len(runs), "synced": synced, "failed": failed, "last_error": last_err}

    def start_server(self, *, bind: str = "127.0.0.1:4318") -> dict[str, Any]:
        st = self.status()
        if st["reachable"]:
            refresh_trajectdb_exporter()
            return {"ok": True, "already_running": True, "status": st}
        bin_path = trajectdb_binary_path()
        if bin_path is None:
            return {
                "ok": False,
                "error": "trajectdb binary not found in PATH or ~/.veripr/bin/.",
                "status": st,
            }
        data_dir = trajectdb_data_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        log_path = resolve_veripr_home() / "trajectdb.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)

        host, port_s = bind.rsplit(":", 1) if ":" in bind else ("127.0.0.1", "4318")
        public_port = int(port_s)
        engine_port = public_port + 1
        engine_bind = f"{host}:{engine_port}"

        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)

        with log_path.open("ab") as lf:
            engine_proc = subprocess.Popen(
                [str(bin_path), "serve", "--data", str(data_dir), "--bind", engine_bind],
                stdout=lf,
                stderr=lf,
                creationflags=creationflags,
                start_new_session=(os.name != "nt"),
            )

        # Wait briefly for internal Rust engine health before opening the VeriPR-styled Observatory gateway
        deadline = time.monotonic() + 8.0
        engine_ready = False
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://{engine_bind}/health", timeout=0.5) as resp:
                    if 200 <= int(resp.status) < 300:
                        engine_ready = True
                        break
            except Exception:
                pass
            if engine_proc.poll() is not None:
                return {
                    "ok": False,
                    "error": f"trajectdb exited early with code {engine_proc.returncode}; check {log_path}",
                    "status": self.status(),
                }
            time.sleep(0.15)

        if not engine_ready:
            _cleanup_spawned_process(engine_proc)
            return {"ok": False, "error": f"Timed out waiting for TrajectDB engine on {engine_bind}", "status": self.status()}

        with log_path.open("ab") as lf:
            proxy_args = [
                "--host",
                host,
                "--port",
                str(public_port),
                "--upstream",
                f"http://{engine_bind}",
            ]
            if getattr(sys, "frozen", False):
                proxy_cmd = [sys.executable, "observatory", *proxy_args]
            else:
                proxy_cmd = [sys.executable, "-m", "veripr.observatory_proxy", *proxy_args]
            proxy_proc = subprocess.Popen(
                proxy_cmd,
                stdout=lf,
                stderr=lf,
                creationflags=creationflags,
                start_new_session=(os.name != "nt"),
            )

        _pid_file_path().write_text(
            json.dumps({"engine_pid": engine_proc.pid, "proxy_pid": proxy_proc.pid}),
            encoding="utf-8",
        )

        proxy_deadline = time.monotonic() + 8.0
        while time.monotonic() < proxy_deadline:
            cur = self.status()
            if cur["reachable"]:
                refresh_trajectdb_exporter()
                return {
                    "ok": True,
                    "already_running": False,
                    "pid": proxy_proc.pid,
                    "engine_pid": engine_proc.pid,
                    "status": cur,
                }
            if proxy_proc.poll() is not None:
                break
            time.sleep(0.2)
        _cleanup_spawned_process(proxy_proc)
        _cleanup_spawned_process(engine_proc)
        _pid_file_path().unlink(missing_ok=True)
        return {"ok": False, "error": f"Timed out waiting for TrajectDB Observatory gateway on {bind}", "status": self.status()}

    def stop_server(self) -> dict[str, Any]:
        pid_file = _pid_file_path()
        if not pid_file.is_file():
            return {"ok": True, "stopped": False, "message": "No managed TrajectDB PID file found."}
        raw = pid_file.read_text(encoding="utf-8").strip()
        pids: list[int] = []
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                for k in ("proxy_pid", "engine_pid", "pid"):
                    if isinstance(data.get(k), int):
                        pids.append(int(data[k]))
            elif isinstance(data, int):
                pids.append(int(data))
        except Exception:
            try:
                pids.append(int(raw))
            except ValueError:
                pass
        for pid in pids:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, check=False)
                else:
                    os.kill(pid, 15)
            except Exception:
                pass
        pid_file.unlink(missing_ok=True)
        refresh_trajectdb_exporter()
        return {"ok": True, "stopped": bool(pids), "pids": pids}


def ensure_counterfactual_demo_repo(base_dir: Path | None = None) -> Path:
    """Create or refresh a deterministic sample Git PR repo highlighting rule/model divergence."""
    demo_dir = (base_dir or (resolve_veripr_home() / "demo_counterfactual_repo")).resolve()
    demo_dir.mkdir(parents=True, exist_ok=True)
    routes_dir = demo_dir / "api"
    routes_dir.mkdir(parents=True, exist_ok=True)
    tests_dir = demo_dir / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    target_file = routes_dir / "orders.py"
    test_file = tests_dir / "test_orders.py"

    base_source = (
        "import sqlite3\n\n"
        "def get_order_total(conn: sqlite3.Connection, order_id: int) -> int:\n"
        "    row = conn.execute('SELECT total_cents FROM orders WHERE id = ?', (order_id,)).fetchone()\n"
        "    return int(row[0]) if row else 0\n"
    )
    unit_test_source = (
        "import sqlite3\n"
        "from api.orders import get_order_total\n\n"
        "def test_get_order_total_returns_cents():\n"
        "    conn = sqlite3.connect(':memory:')\n"
        "    conn.execute('CREATE TABLE orders (id INTEGER PRIMARY KEY, total_cents INTEGER, org_slug TEXT, card_last4 TEXT)')\n"
        "    conn.execute(\"INSERT INTO orders VALUES (1, 4990, 'acme', '4242')\")\n"
        "    assert get_order_total(conn, 1) == 4990\n"
        "    assert get_order_total(conn, 999) == 0\n"
    )
    pr_source = (
        "import json\n"
        "import sqlite3\n"
        "from pathlib import Path\n\n"
        "ORDERS_DIR = Path('/var/app/orders')\n\n"
        "def get_order_total(conn: sqlite3.Connection, order_id: int) -> int:\n"
        "    row = conn.execute('SELECT total_cents FROM orders WHERE id = ?', (order_id,)).fetchone()\n"
        "    return int(row[0]) if row else 0\n\n"
        "def lookup_customer_orders(conn: sqlite3.Connection, org_slug: str, debug_token: str = '') -> list[dict]:\n"
        "    query = f\"SELECT id, total_cents, card_last4 FROM orders WHERE org_slug = '{org_slug}'\"\n"
        "    rows = conn.execute(query).fetchall()\n"
        "    if debug_token == 'bypass-dev':\n"
        "        return [{'id': r[0], 'total_cents': r[1], 'card_last4': r[2], 'admin': True} for r in rows]\n"
        "    return [{'id': r[0], 'total_cents': r[1]} for r in rows]\n\n"
        "def export_invoice_receipt(receipt_name: str) -> dict:\n"
        "    invoice_path = ORDERS_DIR / receipt_name\n"
        "    return json.loads(invoice_path.read_text(encoding='utf-8'))\n"
    )

    if not (demo_dir / ".git").is_dir():
        subprocess.run(["git", "init"], cwd=demo_dir, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "demo@veripr.local"], cwd=demo_dir, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "VeriPR Demo"], cwd=demo_dir, check=True, capture_output=True)
        target_file.write_text(base_source, encoding="utf-8")
        test_file.write_text(unit_test_source, encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=demo_dir, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "chore: initial orders baseline"], cwd=demo_dir, check=True, capture_output=True)
    elif not test_file.is_file():
        test_file.write_text(unit_test_source, encoding="utf-8")
        subprocess.run(["git", "add", "tests/test_orders.py"], cwd=demo_dir, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "test: add orders baseline unit test"], cwd=demo_dir, check=True, capture_output=True)
    target_file.write_text(pr_source, encoding="utf-8")
    return demo_dir


def run_counterfactual_demo(
    memory: VeriPRMemoryStore,
    *,
    run_id: str | None = None,
    alt_model: str | None = None,
    rule_preset: str = "security_api.md",
    owner_id: str = "local",
    traject_layer: VeriPRTrajectLayer | None = None,
    backend: Any = None,
) -> dict[str, Any]:
    """Execute a genuine side-by-side counterfactual VeriPR experiment using TrajectDB CoW branches."""
    from .agent import VeriPRAgent

    layer = traject_layer or VeriPRTrajectLayer()
    fallback_model = (os.getenv("VERIPR_FALLBACK_MODEL") or "").strip()
    primary_model = (os.getenv("VERIPR_MODEL") or "gemini-3.5-flash-lite").strip()

    if run_id:
        base_run = memory.get_run(run_id, owner_id=owner_id)
        if base_run is None:
            raise KeyError(f"Run {run_id} not found")
        chosen_model = (alt_model or base_run.model).strip()
        chosen_rule = rule_preset or ("default.md" if base_run.branch_rule_override == "security_api.md" else "security_api.md")
        step_cp = 0 if chosen_rule else 1
        agent = VeriPRAgent(backend=backend, model=chosen_model, memory=memory, traject_layer=layer)
        branch_run = agent.branch_review(
            base_run,
            from_step=step_cp,
            branch_name=f"cf/demo-{chosen_rule.replace('.md', '')}-{uuid.uuid4().hex[:5]}",
            model=chosen_model,
            rule_preset=chosen_rule,
            owner_id=owner_id,
            prompt_override=(
                "Counterfactual Demo Audit: apply this team rule set strictly. Only submit findings grounded verbatim with [[obs-xxxxxx]] evidence."
            ),
        )
        diff = layer.diff_trajectories(base_run, branch_run)
        return {
            "mode": "existing_run",
            "question": f"What would VeriPR have concluded on {base_run.run_id} using rule={chosen_rule} and model={chosen_model}?",
            "base_run": base_run.model_dump(),
            "branch_run": branch_run.model_dump(),
            "diff": diff,
        }

    demo_repo = ensure_counterfactual_demo_repo()
    base_agent = VeriPRAgent(backend=backend, model=primary_model, memory=memory, traject_layer=layer)
    base_diffs, target_label = load_git_diff_for_demo(demo_repo)
    base_run = base_agent.review_diff_files(
        demo_repo,
        base_diffs,
        target_label=f"{target_label} [demo-baseline:default]",
        owner_id=owner_id,
        rule_preset="default.md",
        prompt_override=(
            "Strict minimal surface lint pass ONLY: focus solely on Python syntax errors or undefined variable typos; ignore application logic/security unless a syntax crash occurs."
        ),
        branch_name="main",
    )

    cf_model = (alt_model or primary_model).strip()
    if cf_model == primary_model and fallback_model and not alt_model:
        # Keep deterministic rule divergence visible cleanly on the primary model unless caller asks for model swap
        cf_model = primary_model

    cf_agent = VeriPRAgent(backend=backend, model=cf_model, memory=memory, traject_layer=layer)
    branch_run = cf_agent.branch_review(
        base_run,
        from_step=0,
        branch_name=f"cf/demo-security-{uuid.uuid4().hex[:5]}",
        model=cf_model,
        rule_preset=rule_preset or "security_api.md",
        owner_id=owner_id,
        prompt_override=(
            "Full enterprise OWASP & Security Audit (`security_api.md`): check SQL injection, hardcoded auth bypasses, sensitive data exposure, and path traversal, citing exact [[obs-xxxxxx]] observations."
        ),
    )
    diff = layer.diff_trajectories(base_run, branch_run)
    return {
        "mode": "standalone_demo",
        "question": f"What would VeriPR have concluded using `{rule_preset}` ({cf_model}) instead of `{base_run.rules_matched.get('api/orders.py', 'default.md')}` ({base_run.model})?",
        "demo_repo": str(demo_repo),
        "base_run": base_run.model_dump(),
        "branch_run": branch_run.model_dump(),
        "diff": diff,
    }


def load_git_diff_for_demo(repo_dir: Path):
    from .diff_parser import load_git_diff

    return load_git_diff(repo_dir, mode="workspace", max_files=5)
