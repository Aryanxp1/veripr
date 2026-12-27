from __future__ import annotations

import ast
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .diff_parser import is_sensitive_repo_path
from .models import DiffFile, ObservationRecord
from .rules import TeamRuleEngine

_OBS_RE = re.compile(r"\[\[(obs-[0-9]{6})\]\]")
_EXCERPT_PREFIX_RE = re.compile(r"^\s*\d+\s*(?:[+|:\-]\s*|\t+)")
_WS_NORM_RE = re.compile(r"\s+")


def _normalize_code_line(line: str) -> str:
    stripped = _EXCERPT_PREFIX_RE.sub("", line or "")
    return _WS_NORM_RE.sub(" ", stripped).strip()


def extract_observation_ids(text: str) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for match in _OBS_RE.finditer(text or ""):
        oid = match.group(1)
        if oid not in seen:
            seen.add(oid)
            ordered.append(oid)
    return ordered


def has_malformed_citation(text: str) -> bool:
    stripped = _OBS_RE.sub("", text or "")
    return "[[obs-" in stripped


class ObservationLedger:
    """Tracks every real tool observation with monotonic IDs and validates citations."""

    def __init__(self) -> None:
        self._records: dict[str, ObservationRecord] = {}
        self._ordered: list[ObservationRecord] = []
        self._counter = 0

    @classmethod
    def from_records(cls, records: list[ObservationRecord]) -> "ObservationLedger":
        ledger = cls()
        for rec in records:
            copied = rec.model_copy(deep=True)
            ledger._records[copied.obs_id] = copied
            ledger._ordered.append(copied)
        ledger._counter = len(ledger._ordered)
        return ledger

    def record(
        self,
        tool_name: str,
        target: str,
        summary: str,
        excerpt: str = "",
        *,
        ok: bool = True,
        error_class: str = "",
    ) -> ObservationRecord:
        self._counter += 1
        obs_id = f"obs-{self._counter:06d}"
        rec = ObservationRecord(
            obs_id=obs_id,
            tool_name=tool_name,
            target=target,
            summary=summary,
            excerpt=excerpt[:4000],
            ok=ok,
            error_class=error_class,
        )
        self._records[obs_id] = rec
        self._ordered.append(rec)
        return rec

    def get(self, obs_id: str) -> ObservationRecord | None:
        return self._records.get(obs_id)

    def all_records(self) -> list[ObservationRecord]:
        return list(self._ordered)

    def validate_citations(
        self,
        citations: list[str],
        markdown_text: str = "",
        *,
        existing_code: str = "",
    ) -> tuple[bool, list[str], str]:
        """Verify all cited [[obs-xxxxxx]] exist in this run, succeeded, and ground existing_code."""
        if has_malformed_citation(markdown_text):
            return False, citations, "malformed [[obs-...]] citation syntax"
        merged = list(dict.fromkeys([*citations, *extract_observation_ids(markdown_text)]))
        if not merged:
            return False, [], "finding or report lacks any [[obs-xxxxxx]] observation citation"
        cited_records: list[ObservationRecord] = []
        for oid in merged:
            rec = self._records.get(oid)
            if rec is None:
                return False, merged, f"cited observation {oid} does not exist in run ledger"
            if not rec.ok or rec.error_class:
                return False, merged, f"cited observation {oid} failed ({rec.error_class})"
            cited_records.append(rec)
        if existing_code.strip():
            code_lines = [
                norm
                for raw in existing_code.splitlines()
                if (norm := _normalize_code_line(raw))
            ]
            if code_lines:
                meaningful = [ln for ln in code_lines if len(ln) >= 6] or code_lines
                excerpt_lines: set[str] = set()
                excerpt_blob_parts: list[str] = []
                for rec in cited_records:
                    for raw_ln in (rec.excerpt or "").splitlines():
                        nl = _normalize_code_line(raw_ln)
                        if nl:
                            excerpt_lines.add(nl)
                            excerpt_blob_parts.append(nl)
                excerpt_blob = "\n".join(excerpt_blob_parts)
                grounded = any((ln in excerpt_lines or ln in excerpt_blob) for ln in meaningful)
                if not grounded:
                    return (
                        False,
                        merged,
                        "quoted existing_code is not grounded in any cited observation excerpt",
                    )
        return True, merged, "all cited observations verified"

    def context_for_citations(self, citations: list[str]) -> str:
        parts: list[str] = []
        for oid in citations:
            rec = self._records.get(oid)
            if rec and rec.ok:
                parts.append(f"[{rec.obs_id} | {rec.tool_name}({rec.target})]: {rec.summary}\n{rec.excerpt}")
        return "\n\n".join(parts)


class RepoToolchain:
    """Sandboxed repository inspection tools backed by ObservationLedger."""

    def __init__(self, repo_path: str | Path, diff_files: list[DiffFile], rules: TeamRuleEngine, ledger: ObservationLedger) -> None:
        self.repo_dir = Path(repo_path).resolve()
        self.diff_by_path = {df.display_path: df for df in diff_files}
        self.rules = rules
        self.ledger = ledger

    def _safe_path(self, rel_path: str) -> Path:
        root = os.path.realpath(str(self.repo_dir))
        cleaned = rel_path.replace("\\", "/").lstrip("/")
        if is_sensitive_repo_path(cleaned):
            raise PermissionError(f"access to sensitive or .git file blocked: {rel_path}")
        candidate = os.path.realpath(os.path.join(root, cleaned))
        if os.path.commonpath([root, candidate]) != root:
            raise ValueError(f"path escapes repository root: {rel_path}")
        rel_resolved = os.path.relpath(candidate, root).replace("\\", "/")
        if is_sensitive_repo_path(rel_resolved):
            raise PermissionError(f"access to sensitive or .git file blocked: {rel_path}")
        return Path(candidate)

    def inspect_diff_hunks(self, path: str) -> str:
        df = self.diff_by_path.get(path)
        if df is None:
            rec = self.ledger.record(
                "inspect_diff_hunks", path, f"No diff found for {path}", ok=False, error_class="not_found"
            )
            return f"[[{rec.obs_id}]] Error: no diff found for {path}"
        lines = [f"File: {df.display_path} (status={df.status})"]
        for hunk in df.hunks:
            lines.append(f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@ {hunk.header}")
            for dl in hunk.lines:
                tag = "+" if dl.kind == "added" else "-" if dl.kind == "deleted" else " "
                ln = dl.new_line if dl.new_line is not None else dl.old_line or 0
                lines.append(f"{ln:5d} {tag} {dl.content}")
        payload = "\n".join(lines)
        rec = self.ledger.record(
            "inspect_diff_hunks",
            path,
            f"Inspected {len(df.hunks)} hunk(s) in {path}",
            payload[:3000],
        )
        return f"[[{rec.obs_id}]]\n{payload}"

    def read_repo_file(self, path: str, start_line: int = 1, end_line: int = 120) -> str:
        try:
            target = self._safe_path(path)
            if not target.is_file():
                rec = self.ledger.record(
                    "read_repo_file", path, f"File not found: {path}", ok=False, error_class="not_found"
                )
                return f"[[{rec.obs_id}]] Error: file not found: {path}"
            all_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            s = max(1, start_line)
            e = min(len(all_lines), max(s, end_line), s + 119)
            numbered = "\n".join(f"{idx:5d}: {all_lines[idx - 1]}" for idx in range(s, e + 1))
            if len(numbered) > 4500:
                numbered = numbered[:4500] + "\n...[truncated at 4500 chars; request a narrower line range]"
            rec = self.ledger.record(
                "read_repo_file",
                f"{path}:{s}-{e}",
                f"Read lines {s}-{e} of {path} ({len(all_lines)} total lines)",
                numbered[:3000],
            )
            return f"[[{rec.obs_id}]] {path}:{s}-{e}\n{numbered}"
        except Exception as exc:
            rec = self.ledger.record(
                "read_repo_file", path, str(exc), ok=False, error_class="read_error"
            )
            return f"[[{rec.obs_id}]] Error: {exc}"

    def search_codebase(self, query: str, glob: str | None = None) -> str:
        if not query or len(query) > 120:
            rec = self.ledger.record("search_codebase", query, "Invalid query length", ok=False, error_class="invalid_query")
            return f"[[{rec.obs_id}]] Error: query must be 1..120 characters"
        args = ["git", "-c", "core.quotepath=false", "grep", "-n", "-F", "--max-count=30", "-e", query]
        if glob:
            cleaned_glob = glob.strip()
            if cleaned_glob.startswith("-") or ".." in cleaned_glob or any(ord(c) < 32 for c in cleaned_glob):
                rec = self.ledger.record("search_codebase", query, "Invalid glob pattern", ok=False, error_class="invalid_glob")
                return f"[[{rec.obs_id}]] Error: invalid glob pattern"
            args.extend(["--", cleaned_glob])
        proc = subprocess.run(
            args,
            cwd=str(self.repo_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        if proc.returncode not in (0, 1):
            rec = self.ledger.record("search_codebase", query, proc.stderr.strip(), ok=False, error_class="git_grep_error")
            return f"[[{rec.obs_id}]] Error: {proc.stderr.strip()}"
        matches = [
            ln for ln in proc.stdout.splitlines()
            if not is_sensitive_repo_path(ln.split(":", 1)[0])
        ][:30]
        body = "\n".join(matches) if matches else "(no matches)"
        rec = self.ledger.record(
            "search_codebase",
            query,
            f"Found {len(matches)} match(es) for {query!r}",
            body[:3000],
        )
        return f"[[{rec.obs_id}]]\n{body}"

    def inspect_python_symbols(self, path: str) -> str:
        try:
            target = self._safe_path(path)
            if not target.is_file() or target.suffix != ".py":
                rec = self.ledger.record(
                    "inspect_python_symbols", path, "Not a .py file", ok=False, error_class="unsupported"
                )
                return f"[[{rec.obs_id}]] Not a readable .py file"
            tree = ast.parse(target.read_text(encoding="utf-8", errors="replace"))
            items: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = [a.arg for a in node.args.args]
                    items.append(f"L{node.lineno}: def {node.name}({', '.join(args)})")
                elif isinstance(node, ast.ClassDef):
                    items.append(f"L{node.lineno}: class {node.name}")
            summary = "\n".join(sorted(items)[:50]) or "(no classes/functions)"
            rec = self.ledger.record(
                "inspect_python_symbols", path, f"Extracted {len(items)} AST symbol(s) in {path}", summary
            )
            return f"[[{rec.obs_id}]]\n{summary}"
        except Exception as exc:
            rec = self.ledger.record(
                "inspect_python_symbols", path, str(exc), ok=False, error_class="parse_error"
            )
            return f"[[{rec.obs_id}]] Error: {exc}"

    def match_team_rules(self, path: str) -> str:
        df = self.diff_by_path.get(path) or DiffFile(old_path=path, new_path=path)
        rule_name, rule_text = self.rules.resolve_for_file(df)
        rec = self.ledger.record(
            "match_team_rules", path, f"Matched team rule {rule_name}", rule_text[:2000]
        )
        return f"[[{rec.obs_id}]] Rule={rule_name}\n{rule_text}"

    def trace_symbol_impact(self, path: str, symbol: str) -> str:
        from .dependency_context import trace_symbol_impact_detail

        try:
            self._safe_path(path)
            info = trace_symbol_impact_detail(self.repo_dir, path, symbol.strip())
            lines = [f"Symbol: {info['symbol']} ({info['definition'] or info['path']})"]
            if info["callees"]:
                lines.append("Callees: " + ", ".join(str(c) for c in info["callees"]))
            if info["callers"]:
                lines.append("Callers:\n" + "\n".join(f"  {c}" for c in info["callers"]))
            if info["related_tests"]:
                lines.append("Related tests: " + ", ".join(str(t) for t in info["related_tests"]))
            body = "\n".join(lines)
            rec = self.ledger.record(
                "trace_symbol_impact", f"{path}:{symbol}", f"Traced impact for {symbol}", body[:3000]
            )
            return f"[[{rec.obs_id}]]\n{body}"
        except Exception as exc:
            rec = self.ledger.record("trace_symbol_impact", f"{path}:{symbol}", str(exc), ok=False, error_class="trace_error")
            return f"[[{rec.obs_id}]] Error: {exc}"


def openai_tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "inspect_diff_hunks",
                "description": "Inspect line-numbered unified diff hunks for a changed file.",
                "parameters": {
                    "type": "object",
                    "required": ["path"],
                    "properties": {"path": {"type": "string"}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_repo_file",
                "description": "Read exact numbered lines from a file in the repository.",
                "parameters": {
                    "type": "object",
                    "required": ["path"],
                    "properties": {
                        "path": {"type": "string"},
                        "start_line": {"type": "integer", "minimum": 1},
                        "end_line": {"type": "integer", "minimum": 1},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "search_codebase",
                "description": "Search callers, definitions, or patterns in the repository.",
                "parameters": {
                    "type": "object",
                    "required": ["query"],
                    "properties": {
                        "query": {"type": "string"},
                        "glob": {"type": "string"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "inspect_python_symbols",
                "description": "Parse Python AST definitions and line numbers for a .py file.",
                "parameters": {
                    "type": "object",
                    "required": ["path"],
                    "properties": {"path": {"type": "string"}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "trace_symbol_impact",
                "description": "Trace callers, direct callees, and related test files for a changed symbol (Python, JS/TS, Go, Rust).",
                "parameters": {
                    "type": "object",
                    "required": ["path", "symbol"],
                    "properties": {
                        "path": {"type": "string"},
                        "symbol": {"type": "string"},
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "submit_finding",
                "description": "Submit a verified code review finding grounded in exact quoted existing_code and [[obs-xxxxxx]] citations, with behavioral contract, confidence, and optional minimal pytest regression test.",
                "parameters": {
                    "type": "object",
                    "required": ["path", "title", "content", "existing_code", "citations"],
                    "properties": {
                        "path": {"type": "string"},
                        "title": {"type": "string"},
                        "content": {"type": "string"},
                        "category": {
                            "type": "string",
                            "enum": ["bug", "security", "performance", "maintainability", "test", "style", "documentation", "other"],
                        },
                        "severity": {"type": "string", "enum": ["critical", "high", "medium", "low"]},
                        "existing_code": {"type": "string", "description": "Exact verbatim snippet from the diff or file"},
                        "suggestion_code": {"type": "string", "description": "Optional replacement snippet matching indentation"},
                        "behavioral_contract": {"type": "string", "description": "Affected behavioral contract or invariant broken by this change"},
                        "evidence_tier": {
                            "type": "string",
                            "enum": ["confirmed_bug", "plausible_risk", "speculative"],
                            "description": "Use confirmed_bug only when concrete execution path/contract violation is clear; otherwise plausible_risk or speculative",
                        },
                        "confidence": {
                            "type": "number",
                            "minimum": 0.0,
                            "maximum": 1.0,
                            "description": "Estimated probability (0..1) that this finding is a real defect",
                        },
                        "regression_test_code": {
                            "type": "string",
                            "description": "Optional self-contained pytest function reproducing the bug against the target module",
                        },
                        "citations": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Observation IDs like obs-000001 supporting this finding",
                        },
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "task_done",
                "description": "Finish the review once every changed file has been examined.",
                "parameters": {
                    "type": "object",
                    "required": ["summary_markdown"],
                    "properties": {
                        "summary_markdown": {
                            "type": "string",
                            "description": "Concise markdown summary where every factual claim cites exact tool tags like [[obs-000001]].",
                        }
                    },
                },
            },
        },
    ]
