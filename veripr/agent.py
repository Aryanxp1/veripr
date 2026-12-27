from __future__ import annotations

import hashlib
import json
import os
import random
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Protocol

from openai import APIStatusError, OpenAI, RateLimitError

from .anchor import anchor_or_relocate, build_unified_patch, validate_patch_with_git
from .calibration import calibrate_confidence, load_calibration_profile
from .dependency_context import extract_changed_symbol_impact
from .diff_parser import load_git_diff
from .evaluation import _select_eval_engine, evaluate_finding
from .github_bridge import fetch_github_pr_diff, resolve_target_input
from .memory import VeriPRMemoryStore
from .models import (
    AnchorResult,
    DiffFile,
    Finding,
    ReviewMetrics,
    ReviewRun,
    TrajectoryStepCheckpoint,
)
from .regression_runner import verify_finding_regression_in_docker
from .rules import TeamRuleEngine
from .telemetry import current_trace_id, flush_telemetry, get_recorder, init_telemetry, trace_span
from .tools import ObservationLedger, RepoToolchain, openai_tool_definitions

if TYPE_CHECKING:
    from .trajectory import VeriPRTrajectLayer


class ReviewCancelled(Exception):
    """Raised when a review is stopped because the client disconnected."""


def _raise_if_cancelled(should_stop: Callable[[], bool] | None) -> None:
    if should_stop is not None and should_stop():
        raise ReviewCancelled("Review cancelled")


class ChatBackend(Protocol):
    def create_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.1,
    ) -> Any: ...


_PUBLISHED_RATES_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.10, 0.40),
    "gemini-3.1-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.0-flash": (0.10, 0.40),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
}


def estimate_llm_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cached_prompt_tokens: int = 0,
) -> float:
    """Estimate USD cost from published per-1M token rates (75% discount on cached prompt reads)."""
    norm = (model or "").strip().lower()
    in_rate, out_rate = (0.10, 0.40)
    for prefix, rates in _PUBLISHED_RATES_PER_1M.items():
        if prefix in norm:
            in_rate, out_rate = rates
            break
    safe_prompt = max(0, int(prompt_tokens))
    safe_cached = min(safe_prompt, max(0, int(cached_prompt_tokens)))
    uncached_prompt = safe_prompt - safe_cached
    cached_in_rate = in_rate * 0.25
    cost = (
        uncached_prompt * in_rate
        + safe_cached * cached_in_rate
        + max(0, int(completion_tokens)) * out_rate
    ) / 1_000_000.0
    return round(cost, 6)


def _extract_cached_prompt_tokens(usage: Any) -> int:
    if usage is None:
        return 0
    details = getattr(usage, "prompt_tokens_details", None)
    if details is not None:
        cached = getattr(details, "cached_tokens", None)
        if cached is None and isinstance(details, dict):
            cached = details.get("cached_tokens")
        if cached is not None:
            try:
                return max(0, int(cached))
            except (TypeError, ValueError):
                pass
    for attr in ("cache_read_input_tokens", "cached_tokens"):
        val = getattr(usage, attr, None)
        if val is not None:
            try:
                return max(0, int(val))
            except (TypeError, ValueError):
                pass
    return 0


def _usage_counts(usage: Any) -> tuple[int, int, int]:
    if usage is None:
        return 0, 0, 0
    prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion = int(getattr(usage, "completion_tokens", 0) or 0)
    total = int(getattr(usage, "total_tokens", 0) or 0) or (prompt + completion)
    return prompt, completion, total


def _usage_details(usage: Any) -> tuple[int, int, int, int]:
    prompt, completion, total = _usage_counts(usage)
    cached = min(prompt, _extract_cached_prompt_tokens(usage))
    return prompt, completion, total, cached


def _sanitize_messages_for_gemini(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure assistant tool_calls carry Google's thought_signature field on Gemini OpenAI-compat endpoints."""
    sanitized: list[dict[str, Any]] = []
    for msg in messages:
        tool_calls = msg.get("tool_calls")
        if msg.get("role") != "assistant" or not isinstance(tool_calls, list) or not tool_calls:
            sanitized.append(msg)
            continue
        new_tcs: list[dict[str, Any]] = []
        changed = False
        for tc in tool_calls:
            if not isinstance(tc, dict):
                new_tcs.append(tc)
                continue
            extra = tc.get("extra_content")
            google_meta = extra.get("google") if isinstance(extra, dict) else None
            has_sig = isinstance(google_meta, dict) and bool(google_meta.get("thought_signature"))
            if has_sig:
                new_tcs.append(tc)
                continue
            copied_tc = dict(tc)
            copied_extra = dict(extra) if isinstance(extra, dict) else {}
            copied_google = dict(google_meta) if isinstance(google_meta, dict) else {}
            copied_google["thought_signature"] = "skip_thought_signature_validator"
            copied_extra["google"] = copied_google
            copied_tc["extra_content"] = copied_extra
            new_tcs.append(copied_tc)
            changed = True
        if changed:
            copied_msg = dict(msg)
            copied_msg["tool_calls"] = new_tcs
            sanitized.append(copied_msg)
        else:
            sanitized.append(msg)
    return sanitized


def _extract_tool_call_extra_content(tc: Any) -> dict[str, Any] | None:
    extra = getattr(tc, "extra_content", None)
    if isinstance(extra, dict) and extra:
        return extra
    model_extra = getattr(tc, "model_extra", None)
    if isinstance(model_extra, dict):
        nested = model_extra.get("extra_content")
        if isinstance(nested, dict) and nested:
            return nested
    return None


_CANONICAL_CATEGORIES = {
    "bug",
    "security",
    "performance",
    "maintainability",
    "test",
    "style",
    "documentation",
    "other",
}
_CATEGORY_SYNONYMS = {
    "correctness": "bug",
    "logic": "bug",
    "reliability": "bug",
    "robustness": "bug",
    "error_handling": "bug",
    "crash": "bug",
    "defect": "bug",
    "regression": "bug",
    "exception": "bug",
    "perf": "performance",
    "efficiency": "performance",
    "memory": "performance",
    "leak": "performance",
    "sec": "security",
    "vulnerability": "security",
    "auth": "security",
    "docs": "documentation",
    "doc": "documentation",
    "testing": "test",
    "tests": "test",
    "refactor": "maintainability",
    "readability": "maintainability",
    "cleanup": "maintainability",
}
_CANONICAL_SEVERITIES = {"critical", "high", "medium", "low"}
_SEVERITY_SYNONYMS = {
    "blocker": "critical",
    "p0": "critical",
    "sev0": "critical",
    "error": "high",
    "major": "high",
    "severe": "high",
    "p1": "high",
    "warning": "medium",
    "warn": "medium",
    "moderate": "medium",
    "p2": "medium",
    "info": "low",
    "informational": "low",
    "minor": "low",
    "nit": "low",
    "suggestion": "low",
    "p3": "low",
}


def _normalize_category(raw: Any) -> str:
    val = str(raw or "bug").strip().lower().replace("-", "_").replace(" ", "_")
    if val in _CANONICAL_CATEGORIES:
        return val
    return _CATEGORY_SYNONYMS.get(val, "other")


def _normalize_severity(raw: Any) -> str:
    val = str(raw or "medium").strip().lower()
    if val in _CANONICAL_SEVERITIES:
        return val
    return _SEVERITY_SYNONYMS.get(val, "medium")


def _parse_retry_after_seconds(exc: Exception, *, cap: float = 30.0) -> float | None:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) if resp is not None else None
    if headers is None:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if not raw:
        return None
    try:
        val = float(str(raw).strip())
        if val > 0:
            return min(cap, val)
    except ValueError:
        pass
    return None


class OpenAIChatBackend:
    """OpenAI-compatible client automatically traced by traceai-openai, with bounded 429 backoff and optional failover."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        *,
        allow_fallback: bool = True,
        max_retries: int = 4,
        min_interval_s: float = 0.0,
        max_total_backoff_s: float = 45.0,
    ) -> None:
        init_telemetry()
        key = api_key or os.getenv("VERIPR_API_KEY") or os.getenv("OPENAI_API_KEY")
        url = base_url or os.getenv("VERIPR_BASE_URL") or os.getenv("OPENAI_BASE_URL")
        if not key:
            raise RuntimeError(
                "No LLM API key found. Set VERIPR_API_KEY (or OPENAI_API_KEY) in .env or environment."
            )
        kwargs: dict[str, Any] = {"api_key": key, "timeout": 45.0}
        if url:
            kwargs["base_url"] = url
        self._client = OpenAI(**kwargs)
        self._base_url = url or ""
        self._allow_fallback = bool(allow_fallback)
        self._max_retries = max(0, int(max_retries))
        self._min_interval_s = max(0.0, float(min_interval_s))
        self._max_total_backoff_s = max(1.0, float(max_total_backoff_s))
        self._rate_lock = threading.Lock()
        self._next_request_at = 0.0
        self._cooldown_until = 0.0

        fb_key = os.getenv("VERIPR_FALLBACK_API_KEY")
        fb_url = os.getenv("VERIPR_FALLBACK_BASE_URL")
        fb_model = os.getenv("VERIPR_FALLBACK_MODEL")
        self._fallback_model = fb_model or ""
        self._fallback_url = fb_url or ""
        if self._allow_fallback and fb_key and (fb_key != key or fb_url != url):
            fb_kwargs: dict[str, Any] = {"api_key": fb_key, "timeout": 45.0}
            if fb_url:
                fb_kwargs["base_url"] = fb_url
            self._fallback_client: OpenAI | None = OpenAI(**fb_kwargs)
        else:
            self._fallback_client = None

    def _wait_rate_slot(self) -> None:
        with self._rate_lock:
            now = time.monotonic()
            target = max(now, self._next_request_at, self._cooldown_until)
            if self._min_interval_s > 0:
                self._next_request_at = target + self._min_interval_s
            wait_s = target - now
        if wait_s > 0:
            time.sleep(wait_s)

    def _record_rate_cooldown(self, delay_s: float) -> None:
        with self._rate_lock:
            until = time.monotonic() + max(0.0, delay_s)
            if until > self._cooldown_until:
                self._cooldown_until = until

    def _prefers_fallback_client(self, model: str) -> bool:
        if self._fallback_client is None:
            return False
        if self._fallback_model and model == self._fallback_model:
            return True
        if "/" in model and "googleapis.com" in self._base_url.lower():
            return True
        if model.endswith(":free") and "openrouter" in self._fallback_url.lower():
            return True
        return False

    def create_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.1,
    ) -> Any:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        primary_client = self._fallback_client if self._prefers_fallback_client(model) else self._client
        assert primary_client is not None
        active_url = self._fallback_url if primary_client is self._fallback_client else self._base_url
        if "googleapis.com" in active_url.lower() or "gemini" in model.lower():
            kwargs["messages"] = _sanitize_messages_for_gemini(messages)

        def _is_transient(exc: Exception) -> bool:
            if isinstance(exc, RateLimitError):
                return True
            if isinstance(exc, APIStatusError):
                return int(getattr(exc, "status_code", 0) or 0) in {429, 502, 503, 504}
            return False

        last_err: Exception | None = None
        total_slept = 0.0
        for attempt in range(self._max_retries + 1):
            self._wait_rate_slot()
            try:
                return primary_client.chat.completions.create(**kwargs)
            except Exception as exc:
                if not _is_transient(exc):
                    raise
                last_err = exc
                if attempt >= self._max_retries:
                    break
                retry_after = _parse_retry_after_seconds(exc, cap=30.0)
                exp_delay = min(16.0, 2.0 * (2 ** attempt)) + random.uniform(0.0, 1.0)
                delay = retry_after if retry_after is not None else exp_delay
                remaining_budget = self._max_total_backoff_s - total_slept
                if remaining_budget <= 0:
                    break
                delay = min(delay, remaining_budget)
                self._record_rate_cooldown(delay)
                time.sleep(delay)
                total_slept += delay

        if self._allow_fallback and model.endswith(":free") and model != "openrouter/free":
            try:
                free_kwargs = dict(kwargs, model="openrouter/free")
                return primary_client.chat.completions.create(**free_kwargs)
            except Exception as free_exc:
                if not _is_transient(free_exc):
                    raise
                last_err = free_exc

        if self._allow_fallback and primary_client is self._client and self._fallback_client is not None:
            fb_model = self._fallback_model or model
            fb_messages = (
                _sanitize_messages_for_gemini(messages)
                if ("googleapis.com" in self._fallback_url.lower() or "gemini" in fb_model.lower())
                else messages
            )
            fb_kwargs = dict(kwargs, model=fb_model, messages=fb_messages)
            try:
                return self._fallback_client.chat.completions.create(**fb_kwargs)
            except Exception as fb_exc:
                last_err = fb_exc

        msg = str(last_err or "")
        short_msg = msg.split(" 'metadata':", 1)[0].strip()
        raise RuntimeError(
            f"LLM provider rate limit/unavailable for model '{model}': {short_msg}. "
            "Switch VERIPR_MODEL / VERIPR_BASE_URL / VERIPR_API_KEY in .env or configure VERIPR_FALLBACK_*."
        ) from last_err


_SYSTEM_PROMPT = """You are VeriPR, a grounded code-review agent focused on real behavioral regressions.

### Hunk-by-Hunk Behavioral Regression Audit
1. Inspect every changed production hunk in the pre-seeded `[[obs-xxxxxx]]` diff observations AND the `Dependency & Behavioral Impact Map` (callers, callees, related tests, and behavioral risk signals). Call `inspect_diff_hunks`, `read_repo_file`, `search_codebase`, `inspect_python_symbols`, or `trace_symbol_impact` whenever a hunk is truncated, lacks surrounding function context, or affects downstream callers.
2. Audit input, type, and boundary edge cases: `None`, non-numeric strings, unhashable objects in sets/dicts, single-pass iterators/generators consumed twice, empty collections, OS/platform limits (e.g. Windows worker caps, paths, newlines), and tensor/array shape mismatches.
3. Audit removed or narrowed guards, exception handlers, fallbacks, and concurrency checks (e.g. TOCTOU races, missing retries, dropped lock/error handling).
4. Audit API/protocol/delimiter/escaping contracts, shared-state mutation inside loops, caching decorators retaining `self` on instance methods, deprecated/invalid keyword arguments or methods, and security/redaction bugs.
5. Think regression-test-first: for every concrete bug or plausible regression, identify the exact `behavioral_contract` violated and, when feasible, supply a minimal self-contained regression test (`regression_test_code`) that fails on the buggy code and passes once fixed.
6. Every `submit_finding` call MUST cite real observation IDs from this run in `citations` (one ID per list item, e.g. `["obs-000001"]`) and copy `existing_code` verbatim from the diff or file.
7. Set `evidence_tier` honestly (`confirmed_bug` only for concrete contract violations/crashes, `plausible_risk` for likely edge-case bugs, `speculative` for weaker hypotheses) and `confidence` (0.0–1.0).
8. Only wrap identifiers that literally appear in the observed code in backticks (`name`); mention suggested external libraries or replacements in plain text or inside `suggestion_code`.
9. Respect repository memory and team rules. Only call `task_done` after auditing all changed production hunks, citing `[[obs-xxxxxx]]` for factual claims."""

_RELOCATE_PROMPT = """You are a precise code location assistant. Given the unified diff and a review finding whose snippet could not be anchored verbatim, output ONLY a fenced code block containing the exact verbatim code lines from the diff or file that the finding refers to."""

_FACT_CHECK_PROMPT = """You are a conservative diff-proof fact-checker (modeled after OpenCodeReview's REVIEW_FILTER_TASK).
Given the unified diff and candidate review findings, identify ONLY findings that the diff LITERALLY disproves:
- Ground A: the symbol/construct mentioned in the finding does not exist in the target file/diff.
- Ground B: a line in the diff explicitly contradicts the finding (e.g., finding says a null/auth check is missing, and the diff explicitly contains it).
Protected subjects (security, memory safety, concurrency, behavioral breakages) should only be removed if literally disproven.

Respond ONLY with JSON: {"drop": [{"id": "<finding_id>", "reason": "<specific diff proof>"}]} (or {"drop": []} if all stand)."""


def _extract_code_block(text: str) -> str:
    stripped = (text or "").strip()
    start = stripped.find("```")
    if start < 0:
        return ""
    after_open = stripped.find("\n", start + 3)
    if after_open < 0:
        return ""
    end = stripped.find("```", after_open + 1)
    if end < 0:
        return ""
    return stripped[after_open + 1 : end].strip()


def _parse_json_object(raw: str) -> dict[str, Any]:
    raw = (raw or "").strip()
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            return {}
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}


_OBS_ID_TOKEN_RE = re.compile(r"obs-\d+")


def _normalize_citation_ids(raw_cites: Any) -> list[str]:
    """Split combined citation strings like '[[obs-000003]], [[obs-000004]]' while preserving invalid IDs to fail closed."""
    if isinstance(raw_cites, str):
        items = [raw_cites]
    elif isinstance(raw_cites, list):
        items = [str(c) for c in raw_cites]
    else:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = item.strip()
        if not cleaned:
            continue
        tokens = _OBS_ID_TOKEN_RE.findall(cleaned)
        if tokens:
            for tok in tokens:
                if tok not in seen:
                    seen.add(tok)
                    result.append(tok)
        else:
            fallback = cleaned.strip("[] ")
            if fallback and fallback not in seen:
                seen.add(fallback)
                result.append(fallback)
    return result


def _serialized_messages_len(messages: list[dict[str, Any]]) -> int:
    return len(json.dumps(messages, sort_keys=True, ensure_ascii=False, default=str))


def _build_llm_messages_window(
    messages: list[dict[str, Any]],
    *,
    max_total_chars: int = 96000,
    keep_recent_messages: int = 6,
) -> list[dict[str, Any]]:
    """
    Strictly append-only / prefix-preserving message window for KV prompt-cache reuse.
    Never mutates messages[0], messages[1], or earlier tool turns while within budget.
    Only when total serialized size exceeds `max_total_chars` are overflow middle turns
    folded into a single bridge summary while keeping the system/initial prefix intact
    and without splitting assistant tool_calls from their matching tool responses.
    """
    if _serialized_messages_len(messages) <= max_total_chars or len(messages) <= 2 + keep_recent_messages:
        return list(messages)

    prefix = list(messages[:2])
    tail_start = max(2, len(messages) - max(1, keep_recent_messages))
    # Avoid splitting an assistant tool_calls message from its subsequent tool responses
    while tail_start > 2 and messages[tail_start].get("role") == "tool":
        tail_start -= 1
    if tail_start <= 2:
        return list(messages)

    middle = messages[2:tail_start]
    tail = list(messages[tail_start:])
    if not middle:
        return list(messages)

    obs_tags: list[str] = []
    tool_events: list[str] = []
    for m in middle:
        content = str(m.get("content") or "")
        for tok in _OBS_ID_TOKEN_RE.findall(content):
            if tok not in obs_tags:
                obs_tags.append(tok)
        if m.get("role") == "tool":
            first_line = content.splitlines()[0][:120] if content else ""
            if first_line:
                tool_events.append(first_line)
        elif m.get("role") == "assistant" and isinstance(m.get("tool_calls"), list):
            names = [
                str((tc.get("function") or {}).get("name") or "")
                for tc in m["tool_calls"]
                if isinstance(tc, dict)
            ]
            names = [n for n in names if n]
            if names:
                tool_events.append(f"called {', '.join(names)}")

    summary_lines = [
        f"[Context overflow bridge: folded {len(middle)} earlier message(s) to preserve prompt budget.]"
    ]
    if obs_tags:
        summary_lines.append("Observed ledger IDs: " + ", ".join(obs_tags[:40]))
    if tool_events:
        summary_lines.append("Summary: " + " | ".join(tool_events[:12]))
    bridge = {"role": "user", "content": "\n".join(summary_lines)}
    return [*prefix, bridge, *tail]


def _compact_messages(messages: list[dict[str, Any]], max_content_chars: int = 16000) -> list[dict[str, Any]]:
    snapshot: list[dict[str, Any]] = []
    for msg in messages:
        copied = dict(msg)
        content = copied.get("content")
        if isinstance(content, str) and len(content) > max_content_chars:
            copied["content"] = content[:max_content_chars] + "\n...[truncated in checkpoint]"
        if "tool_calls" in copied and isinstance(copied["tool_calls"], list):
            copied["tool_calls"] = [dict(tc) if isinstance(tc, dict) else tc for tc in copied["tool_calls"]]
        snapshot.append(copied)
    return snapshot


class VeriPRAgent:
    """Multi-stage grounded PR review agent with deterministic anchor + Future AGI trace & eval gate."""

    def __init__(
        self,
        *,
        backend: ChatBackend | None = None,
        model: str | None = None,
        memory: VeriPRMemoryStore | None = None,
        max_rounds: int = 12,
        min_faithfulness: float = 0.45,
        enable_fact_check: bool = True,
        preseed_diff_hunks: bool = True,
        flush_traces: bool = True,
        traject_layer: "VeriPRTrajectLayer | None" = None,
    ) -> None:
        init_telemetry()
        self.model = model or os.getenv("VERIPR_MODEL") or "gpt-4o-mini"
        self.backend = backend or OpenAIChatBackend()
        self.memory = memory or VeriPRMemoryStore()
        self.max_rounds = max_rounds
        self.min_faithfulness = min_faithfulness
        self.enable_fact_check = enable_fact_check
        self.preseed_diff_hunks = preseed_diff_hunks
        self.flush_traces = flush_traces
        self.traject_layer = traject_layer

    def review_repository(
        self,
        repo_path: str | Path,
        *,
        mode: str = "auto",
        base_ref: str | None = None,
        head_ref: str | None = None,
        commit: str | None = None,
        pr_ref: str | None = None,
        include_paths: list[str] | None = None,
        exclude_globs: list[str] | None = None,
        max_files: int = 12,
        owner_id: str = "local",
        on_event: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> ReviewRun:
        _raise_if_cancelled(should_stop)
        resolved_dir, resolved_pr, is_remote = resolve_target_input(str(repo_path), pr_ref=pr_ref)
        if resolved_pr:
            diff_files, label = fetch_github_pr_diff(resolved_pr)
            return self.review_diff_files(
                resolved_dir,
                diff_files,
                target_label=label,
                owner_id=owner_id,
                on_event=on_event,
                should_stop=should_stop,
            )

        effective_mode = mode
        if is_remote and mode in ("workspace", "staged"):
            # Fresh remote clones have zero uncommitted local edits; upgrade smoothly to auto (latest commit / full scan).
            effective_mode = "auto"

        diff_files, target_label = load_git_diff(
            resolved_dir,
            mode=effective_mode,  # type: ignore[arg-type]
            base_ref=base_ref,
            head_ref=head_ref,
            commit=commit,
            include_paths=include_paths,
            exclude_globs=exclude_globs,
            max_files=max_files,
        )
        return self.review_diff_files(
            resolved_dir,
            diff_files,
            target_label=target_label,
            owner_id=owner_id,
            on_event=on_event,
            should_stop=should_stop,
        )

    def review_diff_files(
        self,
        repo_path: str | Path,
        diff_files: list[DiffFile],
        *,
        target_label: str = "diff",
        owner_id: str = "local",
        on_event: Callable[[dict[str, Any]], None] | None = None,
        rule_preset: str | None = None,
        rule_override_text: str | None = None,
        prompt_override: str | None = None,
        branch_name: str = "main",
        initial_context_bundle: str | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> ReviewRun:
        return self._execute_review(
            Path(repo_path).resolve(),
            diff_files,
            target_label=target_label,
            owner_id=owner_id,
            on_event=on_event,
            rule_preset=rule_preset,
            rule_override_text=rule_override_text,
            prompt_override=prompt_override,
            branch_name=branch_name,
            initial_context_bundle=initial_context_bundle,
            should_stop=should_stop,
        )

    def branch_review(
        self,
        parent_run: ReviewRun,
        *,
        from_step: int = 0,
        branch_name: str | None = None,
        model: str | None = None,
        rule_preset: str | None = None,
        rule_override_text: str | None = None,
        prompt_override: str | None = None,
        min_faithfulness: float | None = None,
        enable_fact_check: bool | None = None,
        owner_id: str | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> ReviewRun:
        """Fork an existing ReviewRun at `from_step` and genuinely re-run VeriPR live."""
        _raise_if_cancelled(should_stop)
        if not parent_run.diff_files:
            raise ValueError(f"Parent run {parent_run.run_id} has no stored diff files to branch from.")

        from .trajectory import VeriPRTrajectLayer, canonical_trace_id

        layer = self.traject_layer or VeriPRTrajectLayer()
        effective_model = (model or parent_run.model).strip()
        effective_branch = (branch_name or "").strip()
        if not effective_branch:
            tag = (rule_preset or effective_model.split("/")[-1].split(":")[0] or "alt").replace(" ", "_")
            tag = re.sub(r"[^a-zA-Z0-9._-]+", "-", tag)[:24].strip("-") or "alt"
            effective_branch = f"cf/{tag}-s{max(0, int(from_step))}-{uuid.uuid4().hex[:6]}"

        # Query TrajectDB replay endpoint first when reachable (real checkpoint lineage).
        parent_tid = canonical_trace_id(parent_run.trace_id, parent_run.run_id)
        replay_meta = layer.create_replay_checkpoint(parent_tid, max(0, int(from_step)))

        # Build alternate execution agent using caller's model/faithfulness overrides cleanly.
        orig_model = self.model
        orig_min_faith = self.min_faithfulness
        orig_fc = self.enable_fact_check
        self.model = effective_model
        if min_faithfulness is not None:
            self.min_faithfulness = min_faithfulness
        if enable_fact_check is not None:
            self.enable_fact_check = enable_fact_check

        try:
            # Mid-trajectory branch preserves exact observation ledger & message prefix (including rule_preset overrides)
            use_mid_checkpoint = from_step > 0 and bool(parent_run.checkpoints)
            actual_from_step = 0
            seed_ledger: ObservationLedger | None = None
            seed_messages: list[dict[str, Any]] | None = None
            seed_candidates: list[Finding] | None = None
            preserved_checkpoints: list[TrajectoryStepCheckpoint] = []
            start_round = 0
            rules_matched_seed: dict[str, str] | None = None

            if use_mid_checkpoint:
                chosen_cp: TrajectoryStepCheckpoint | None = None
                for cp in parent_run.checkpoints:
                    if cp.step_index <= from_step and cp.messages_snapshot:
                        chosen_cp = cp
                if chosen_cp is not None and chosen_cp.step_index > 0:
                    actual_from_step = chosen_cp.step_index
                    obs_slice = parent_run.observations[: chosen_cp.obs_count]
                    seed_ledger = ObservationLedger.from_records(obs_slice)
                    seed_messages = _compact_messages(chosen_cp.messages_snapshot)
                    # Reset candidate statuses freshly for downstream gate re-eval
                    seed_candidates = []
                    for c in parent_run.findings[: chosen_cp.candidate_count]:
                        c_copy = c.model_copy(deep=True)
                        c_copy.status = "verified"
                        c_copy.filter_reason = ""
                        c_copy.human_decision = "pending"
                        c_copy.sandbox_verification = None
                        seed_candidates.append(c_copy)
                    rules_matched_seed = dict(parent_run.rules_matched)
                    start_round = int(chosen_cp.attributes.get("next_round", 1))
                    if start_round >= self.max_rounds:
                        start_round = max(0, self.max_rounds - 2)

                    steer_parts: list[str] = [
                        f"[COUNTERFACTUAL BRANCH `{effective_branch}` FROM STEP {chosen_cp.step_index}]",
                        f"You are continuing from preserved observations obs-000001..obs-{len(obs_slice):06d} under model `{effective_model}`.",
                    ]
                    if rule_override_text:
                        steer_parts.append(f"New rule override:\n{rule_override_text}")
                    if prompt_override:
                        steer_parts.append(f"Counterfactual focus:\n{prompt_override}")
                    if not rule_override_text and not prompt_override:
                        steer_parts.append(
                            "Re-evaluate the codebase evidence independently from this checkpoint: verify if existing findings hold, inspect any missed risks, call `submit_finding` for additional confirmed issues if warranted, and finish with `task_done`."
                        )
                    seed_messages.append({"role": "user", "content": "\n\n".join(steer_parts)})

                    for cp in parent_run.checkpoints:
                        if cp.step_index <= chosen_cp.step_index:
                            cp_copy = cp.model_copy(deep=True)
                            cp_copy.attributes["preserved_from_parent"] = parent_run.run_id
                            preserved_checkpoints.append(cp_copy)

            return self._execute_review(
                Path(parent_run.repo_path).resolve(),
                [df.model_copy(deep=True) for df in parent_run.diff_files],
                target_label=f"{parent_run.target_label} [branch:{effective_branch}]",
                owner_id=owner_id or parent_run.owner_id or "local",
                on_event=on_event,
                rule_preset=rule_preset,
                rule_override_text=rule_override_text,
                prompt_override=prompt_override,
                parent_run=parent_run,
                parent_trace_id=parent_tid,
                replay_meta=replay_meta,
                branch_name=effective_branch,
                from_step=actual_from_step,
                seed_ledger=seed_ledger,
                seed_messages=seed_messages,
                seed_candidates=seed_candidates,
                seed_rules_matched=rules_matched_seed,
                preserved_checkpoints=preserved_checkpoints,
                start_round=start_round,
                should_stop=should_stop,
            )
        finally:
            self.model = orig_model
            self.min_faithfulness = orig_min_faith
            self.enable_fact_check = orig_fc

    def _execute_review(
        self,
        repo_dir: Path,
        diff_files: list[DiffFile],
        *,
        target_label: str = "diff",
        owner_id: str = "local",
        on_event: Callable[[dict[str, Any]], None] | None = None,
        rule_preset: str | None = None,
        rule_override_text: str | None = None,
        prompt_override: str | None = None,
        parent_run: ReviewRun | None = None,
        parent_trace_id: str = "",
        replay_meta: dict[str, Any] | None = None,
        branch_name: str = "main",
        from_step: int | None = None,
        seed_ledger: ObservationLedger | None = None,
        seed_messages: list[dict[str, Any]] | None = None,
        seed_candidates: list[Finding] | None = None,
        seed_rules_matched: dict[str, str] | None = None,
        preserved_checkpoints: list[TrajectoryStepCheckpoint] | None = None,
        start_round: int = 0,
        initial_context_bundle: str | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> ReviewRun:
        def _emit(event: dict[str, Any]) -> None:
            _raise_if_cancelled(should_stop)
            if on_event is not None:
                try:
                    on_event(event)
                except Exception:
                    pass

        _raise_if_cancelled(should_stop)
        started = time.perf_counter()
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        created_at = datetime.now(timezone.utc).isoformat()
        ledger = seed_ledger or ObservationLedger()
        rules_engine = TeamRuleEngine(repo_dir)
        toolchain = RepoToolchain(repo_dir, diff_files, rules_engine, ledger)
        warnings: list[str] = []
        llm_calls = 0
        prompt_tokens = 0
        completion_tokens = 0
        cached_prompt_tokens = 0
        cache_prefix_breaks = 0
        prev_sent_messages: list[dict[str, Any]] | None = None
        total_tokens = 0
        checkpoints: list[TrajectoryStepCheckpoint] = list(preserved_checkpoints or [])
        next_step_idx = (checkpoints[-1].step_index + 1) if checkpoints else 0
        last_valid_messages: list[dict[str, Any]] = []

        span_attrs: dict[str, Any] = {
            "veripr.run_id": run_id,
            "veripr.owner_id": owner_id,
            "veripr.repo": str(repo_dir),
            "veripr.files": len(diff_files),
            "veripr.branch": branch_name,
            "veripr.model": self.model,
        }
        if parent_run is not None:
            span_attrs["veripr.parent_run_id"] = parent_run.run_id
            span_attrs["veripr.parent_trace_id"] = parent_trace_id
            if from_step is not None:
                span_attrs["veripr.forked_from_step"] = from_step

        with trace_span("veripr.review", span_attrs) as root_span:
            trace_id = current_trace_id()
            if not diff_files:
                run = ReviewRun(
                    run_id=run_id,
                    owner_id=owner_id,
                    repo_path=str(repo_dir),
                    target_label=target_label,
                    created_at=created_at,
                    model=self.model,
                    trace_id=trace_id,
                    parent_run_id=parent_run.run_id if parent_run else None,
                    branch_name=branch_name,
                    branch_from_step=from_step,
                    summary_markdown="No changes detected in target diff.",
                    metrics=ReviewMetrics(duration_ms=round((time.perf_counter() - started) * 1000, 2)),
                )
                _raise_if_cancelled(should_stop)
                self.memory.save_run(run)
                return run

            # Stage 1: Deterministic rule matching (or seed restore when mid-trajectory branching)
            dismissed_fps = self.memory.dismissed_fingerprints(str(repo_dir), owner_id=owner_id)
            if seed_messages is not None:
                messages = seed_messages
                rules_matched = dict(seed_rules_matched or {})
                candidates = list(seed_candidates or [])
                last_valid_messages = _compact_messages(messages)
            else:
                rules_matched = {}
                rule_prompt_blocks: list[str] = []
                with trace_span("rules.match", {"files.count": len(diff_files)}):
                    seen_rules: set[str] = set()
                    for df in diff_files:
                        if df.is_binary:
                            continue
                        if rule_preset:
                            rname = rule_preset
                            rtext = rules_engine.read_rule_doc(rule_preset)
                        else:
                            rname, rtext = rules_engine.resolve_for_file(df)
                        rules_matched[df.display_path] = rname
                        if rname not in seen_rules:
                            seen_rules.add(rname)
                            rule_prompt_blocks.append(f"### Team Rule `{rname}`\n{rtext}")
                    if rule_override_text:
                        seen_rules.add("custom_override")
                        rule_prompt_blocks.append(f"### Counterfactual Rule Override\n{rule_override_text.strip()}")
                    _emit({"stage": "rules", "files": len(diff_files), "rules": len(seen_rules)})

                feedback_notes = self.memory.recent_feedback_notes(str(repo_dir), owner_id=owner_id)
                memory_block = "\n".join(feedback_notes) if feedback_notes else "(no prior feedback in this repository)"
                file_overview = "\n".join(
                    f"- `{df.display_path}` ({df.status}, {len(df.hunks)} hunk(s), rule=`{rules_matched.get(df.display_path, 'default.md')}`)"
                    for df in diff_files
                    if not df.is_binary
                )
                preseeded_blocks: list[str] = []
                unseeded_paths: list[str] = []
                if initial_context_bundle and initial_context_bundle.strip():
                    # Chunk the identical initial PR bundle along line boundaries into immutable ledger observations
                    lines_buf: list[str] = []
                    buf_len = 0
                    chunk_idx = 0
                    for raw_ln in initial_context_bundle.splitlines():
                        if lines_buf and (buf_len + len(raw_ln) + 1) > 3800:
                            chunk_idx += 1
                            chunk_text = "\n".join(lines_buf)
                            rec = ledger.record(
                                "initial_pr_context",
                                f"{target_label}#chunk{chunk_idx}",
                                f"Equivalent PR context chunk {chunk_idx}",
                                chunk_text,
                            )
                            preseeded_blocks.append(f"[[{rec.obs_id}]]\n{chunk_text}")
                            lines_buf = []
                            buf_len = 0
                        lines_buf.append(raw_ln)
                        buf_len += len(raw_ln) + 1
                    if lines_buf:
                        chunk_idx += 1
                        chunk_text = "\n".join(lines_buf)
                        rec = ledger.record(
                            "initial_pr_context",
                            f"{target_label}#chunk{chunk_idx}",
                            f"Equivalent PR context chunk {chunk_idx}",
                            chunk_text,
                        )
                        preseeded_blocks.append(f"[[{rec.obs_id}]]\n{chunk_text}")
                elif self.preseed_diff_hunks:
                    inline_budget = 14000
                    for df in diff_files:
                        if df.is_binary:
                            continue
                        if inline_budget <= 0:
                            unseeded_paths.append(df.display_path)
                            continue
                        hunk_out = toolchain.inspect_diff_hunks(df.display_path)
                        if len(hunk_out) <= inline_budget:
                            preseeded_blocks.append(hunk_out)
                            inline_budget -= len(hunk_out)
                        elif not preseeded_blocks:
                            # Ensure at least a bounded excerpt of the first large file is visible in round 1
                            preseeded_blocks.append(
                                hunk_out[:inline_budget]
                                + "\n...[truncated; call read_repo_file for omitted lines]"
                            )
                            inline_budget = 0
                        else:
                            unseeded_paths.append(df.display_path)
                diff_section = ""
                if preseeded_blocks:
                    diff_section = "\n\n### Pre-Seeded Diff Observations\n" + "\n\n".join(preseeded_blocks)
                    if unseeded_paths:
                        diff_section += (
                            "\n\n### Unseeded Large Files (call `inspect_diff_hunks` selectively)\n"
                            + "\n".join(f"- `{p}`" for p in unseeded_paths)
                        )
                impact_section = ""
                if self.preseed_diff_hunks:
                    try:
                        impact_text = extract_changed_symbol_impact(repo_dir, diff_files, max_chars=2600)
                        if impact_text.strip():
                            impact_rec = ledger.record(
                                "dependency_impact",
                                target_label,
                                "AST changed-symbol callers, callees, and related tests",
                                impact_text,
                            )
                            impact_section = f"\n\n### Dependency & Behavioral Impact Map [[{impact_rec.obs_id}]]\n{impact_text}"
                    except Exception:
                        impact_section = ""
                extra_focus = f"\n\n### Review Focus Override\n{prompt_override.strip()}" if prompt_override else ""
                round_hint = (
                    f"You have {self.max_rounds} rounds. Audit every changed production hunk in the pre-seeded `[[obs-xxxxxx]]` diff observations "
                    "and the `Dependency & Behavioral Impact Map`; call `read_repo_file`, `search_codebase`, or `trace_symbol_impact` whenever surrounding context or callers are needed. "
                    "Submit every concrete bug or plausible regression via `submit_finding` citing `[[obs-xxxxxx]]`, and call `task_done` only after auditing all changed hunks."
                    if preseeded_blocks
                    else f"You have {self.max_rounds} tool-calling rounds. In round 1, batch `inspect_diff_hunks` calls for ALL listed changed files together in parallel, read surrounding context as needed, submit every concrete bug or plausible regression via `submit_finding` citing `[[obs-xxxxxx]]`, and call `task_done` only after auditing all changed hunks."
                )
                messages = [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": (
                            f"Repository: `{repo_dir}`\nTarget: {target_label}\n\n"
                            f"### Changed Files\n{file_overview}\n\n"
                            f"### Matched Team Rules\n" + "\n\n".join(rule_prompt_blocks) + "\n\n"
                            f"### Repository Memory (Recent Human Feedback)\n{memory_block}"
                            f"{diff_section}"
                            f"{impact_section}"
                            f"{extra_focus}\n\n"
                            f"{round_hint}"
                        ),
                    },
                ]
                candidates = []
                last_valid_messages = _compact_messages(messages)
                checkpoints.append(
                    TrajectoryStepCheckpoint(
                        step_index=next_step_idx,
                        kind="GUARDRAIL",
                        name="rules.match",
                        label=f"Matched {len(seen_rules)} rule set(s) across {len(diff_files)} file(s)",
                        obs_count=len(ledger.all_records()),
                        candidate_count=0,
                        messages_snapshot=last_valid_messages,
                        attributes={"rules_matched": rules_matched, "next_round": 0, "preseeded_obs": len(preseeded_blocks)},
                    )
                )
                next_step_idx += 1

            summary_markdown = ""
            tools = openai_tool_definitions()
            done = False

            # Stage 2: Tool-calling agent loop (+ grace round)
            for round_idx in range(start_round, self.max_rounds + 1):
                _raise_if_cancelled(should_stop)
                is_grace = round_idx == self.max_rounds
                active_tools = (
                    [t for t in tools if t["function"]["name"] in ("submit_finding", "task_done")]
                    if is_grace
                    else tools
                )
                if is_grace:
                    warnings.append("review_round_budget_reached: entered final grace round")
                    messages.append(
                        {
                            "role": "user",
                            "content": "Budget reached. Final round: call `submit_finding` for confirmed issues or `task_done`.",
                        }
                    )

                round_started = time.perf_counter()
                round_prompt_tokens = 0
                round_completion_tokens = 0
                round_cached_tokens = 0
                round_tokens = 0
                sent_messages = _build_llm_messages_window(messages)
                prefix_preserved = True
                if prev_sent_messages is not None:
                    prev_len = len(prev_sent_messages)
                    if len(sent_messages) < prev_len:
                        prefix_preserved = False
                    else:
                        prefix_preserved = (
                            json.dumps(sent_messages[:prev_len], sort_keys=True, ensure_ascii=False, default=str)
                            == json.dumps(prev_sent_messages, sort_keys=True, ensure_ascii=False, default=str)
                        )
                    if not prefix_preserved:
                        cache_prefix_breaks += 1
                sent_canonical = json.dumps(sent_messages, sort_keys=True, ensure_ascii=False, default=str)
                prefix_hash = hashlib.sha256(sent_canonical.encode("utf-8")).hexdigest()[:16]
                prev_sent_messages = sent_messages
                with trace_span(
                    "llm.agent_round",
                    {
                        "round": round_idx + 1,
                        "grace": is_grace,
                        "model": self.model,
                        "prefix_preserved": prefix_preserved,
                        "prefix_hash": prefix_hash,
                    },
                ):
                    _emit({"stage": "round", "round": round_idx + 1, "grace": is_grace})
                    resp = self.backend.create_completion(
                        model=self.model,
                        messages=sent_messages,
                        tools=active_tools,
                    )
                    llm_calls += 1
                    _raise_if_cancelled(should_stop)
                    usage = getattr(resp, "usage", None)
                    if usage is not None:
                        round_prompt_tokens, round_completion_tokens, round_tokens, round_cached_tokens = _usage_details(usage)
                        prompt_tokens += round_prompt_tokens
                        completion_tokens += round_completion_tokens
                        cached_prompt_tokens += round_cached_tokens
                        total_tokens += round_tokens

                msg = resp.choices[0].message
                tool_calls = getattr(msg, "tool_calls", None) or []
                assistant_entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": msg.content or "",
                }
                if tool_calls:
                    serialized_calls: list[dict[str, Any]] = []
                    for tc in tool_calls:
                        extra = _extract_tool_call_extra_content(tc)
                        if hasattr(tc, "model_dump"):
                            entry = tc.model_dump(exclude_none=True)
                            if extra and "extra_content" not in entry:
                                entry["extra_content"] = extra
                            serialized_calls.append(entry)
                        else:
                            entry = {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.function.name,
                                    "arguments": tc.function.arguments,
                                },
                            }
                            if extra:
                                entry["extra_content"] = extra
                            serialized_calls.append(entry)
                    assistant_entry["tool_calls"] = serialized_calls
                messages.append(assistant_entry)

                round_dur_ms = round((time.perf_counter() - round_started) * 1000, 2)
                if not tool_calls:
                    last_valid_messages = _compact_messages(messages)
                    checkpoints.append(
                        TrajectoryStepCheckpoint(
                            step_index=next_step_idx,
                            kind="LLM",
                            name="llm.agent_round",
                            label=f"Round {round_idx + 1} response ({round_tokens} tokens)",
                            obs_count=len(ledger.all_records()),
                            candidate_count=len(candidates),
                            messages_snapshot=last_valid_messages,
                            tokens=round_tokens,
                            duration_ms=round_dur_ms,
                            attributes={
                                "round": round_idx + 1,
                                "next_round": round_idx + 1,
                                "tool_calls": 0,
                                "prompt_tokens": round_prompt_tokens,
                                "completion_tokens": round_completion_tokens,
                                "cached_tokens": round_cached_tokens,
                                "prefix_preserved": prefix_preserved,
                                "prefix_hash": prefix_hash,
                            },
                        )
                    )
                    next_step_idx += 1
                    if is_grace or msg.content:
                        summary_markdown = msg.content or summary_markdown
                        break
                    messages.append(
                        {"role": "user", "content": "Call a tool or invoke `task_done` when finished."}
                    )
                    continue

                # Add LLM round checkpoint first with pre-turn snapshot, then record tool checkpoints.
                checkpoints.append(
                    TrajectoryStepCheckpoint(
                        step_index=next_step_idx,
                        kind="LLM",
                        name="llm.agent_round",
                        label=f"Round {round_idx + 1} ({len(tool_calls)} tool call(s), {round_tokens} tok)",
                        obs_count=len(ledger.all_records()),
                        candidate_count=len(candidates),
                        messages_snapshot=_compact_messages(messages[:-1]),
                        tokens=round_tokens,
                        duration_ms=round_dur_ms,
                        attributes={
                            "round": round_idx + 1,
                            "next_round": round_idx + 1,
                            "tool_calls": len(tool_calls),
                            "prompt_tokens": round_prompt_tokens,
                            "completion_tokens": round_completion_tokens,
                            "cached_tokens": round_cached_tokens,
                            "prefix_preserved": prefix_preserved,
                            "prefix_hash": prefix_hash,
                        },
                    )
                )
                next_step_idx += 1

                tool_cp_indices: list[int] = []
                for tc in tool_calls:
                    name = tc.function.name
                    args = _parse_json_object(tc.function.arguments)
                    t_started = time.perf_counter()
                    obs_before = len(ledger.all_records())
                    with trace_span(f"tool.{name}", {"tool.name": name}):
                        target_arg = str(args.get("path") or args.get("query") or "")
                        _emit({"stage": "tool", "name": name, "target": target_arg})
                        if name == "inspect_diff_hunks":
                            out = toolchain.inspect_diff_hunks(str(args.get("path", "")))
                        elif name == "read_repo_file":
                            out = toolchain.read_repo_file(
                                str(args.get("path", "")),
                                int(args.get("start_line", 1) or 1),
                                int(args.get("end_line", 120) or 120),
                            )
                        elif name == "search_codebase":
                            out = toolchain.search_codebase(
                                str(args.get("query", "")),
                                args.get("glob"),
                            )
                        elif name == "inspect_python_symbols":
                            out = toolchain.inspect_python_symbols(str(args.get("path", "")))
                        elif name == "trace_symbol_impact":
                            out = toolchain.trace_symbol_impact(str(args.get("path", "")), str(args.get("symbol", "")))
                        elif name == "submit_finding":
                            f_path = str(args.get("path", "")).replace("\\", "/").lstrip("/")
                            f_title = str(args.get("title", "Issue")).strip() or "Issue"
                            f_existing = str(args.get("existing_code", ""))
                            dup_key = (f_path, f_existing.strip(), f_title.lower())
                            existing_match = next(
                                (
                                    c
                                    for c in candidates
                                    if (c.path, c.existing_code.strip(), c.title.strip().lower()) == dup_key
                                ),
                                None,
                            )
                            if existing_match is not None:
                                out = f"Duplicate finding skipped (already recorded as {existing_match.id})."
                            else:
                                fid = f"f-{len(candidates) + 1:03d}"
                                raw_cites = args.get("citations") or []
                                cites = _normalize_citation_ids(raw_cites)
                                raw_tier = str(args.get("evidence_tier") or "plausible_risk").strip().lower()
                                eff_tier = raw_tier if raw_tier in {"confirmed_bug", "plausible_risk", "speculative"} else "plausible_risk"
                                try:
                                    raw_conf = float(args.get("confidence", 0.65 if eff_tier == "confirmed_bug" else 0.45 if eff_tier == "plausible_risk" else 0.25))
                                except (TypeError, ValueError):
                                    raw_conf = 0.5
                                eff_conf = max(0.0, min(1.0, raw_conf))
                                try:
                                    finding = Finding(
                                        id=fid,
                                        path=f_path,
                                        title=f_title,
                                        content=str(args.get("content", "")),
                                        category=_normalize_category(args.get("category", "bug")),  # type: ignore[arg-type]
                                        severity=_normalize_severity(args.get("severity", "medium")),  # type: ignore[arg-type]
                                        rule_matched=rule_preset or rules_matched.get(f_path, rules_engine.default_rule_name),
                                        existing_code=f_existing,
                                        suggestion_code=str(args.get("suggestion_code", "")),
                                        citations=cites,
                                        behavioral_contract=str(args.get("behavioral_contract") or "")[:600],
                                        evidence_tier=eff_tier,  # type: ignore[arg-type]
                                        confidence=round(eff_conf, 4),
                                        regression_test_code=str(args.get("regression_test_code") or "")[:4000],
                                    )
                                    candidates.append(finding)
                                    out = f"Recorded candidate finding {fid} for verification."
                                except Exception as exc:
                                    out = f"Error recording finding: {exc}"
                        elif name == "task_done":
                            summary_markdown = str(args.get("summary_markdown", ""))
                            out = "Review finalized."
                            done = True
                        else:
                            out = f"Error: unknown tool {name}"
                    bounded_out = (
                        out
                        if len(out) <= 4800
                        else out[:4800] + "\n...[bounded at insertion; full excerpt retained in ledger]"
                    )
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": bounded_out})
                    obs_after = ledger.all_records()
                    new_obs_id = obs_after[-1].obs_id if len(obs_after) > obs_before else ""
                    new_obs_ok = obs_after[-1].ok if len(obs_after) > obs_before else True
                    cp_label = f"{name}({target_arg})" + (f" -> [[{new_obs_id}]]" if new_obs_id else "")
                    if name == "submit_finding" and candidates:
                        cp_label = f"submit_finding {candidates[-1].id}: {candidates[-1].title}"
                    elif name == "task_done":
                        cp_label = "task_done"
                    tool_cp_indices.append(len(checkpoints))
                    checkpoints.append(
                        TrajectoryStepCheckpoint(
                            step_index=next_step_idx,
                            kind="TOOL",
                            name=f"tool.{name}",
                            label=cp_label,
                            obs_count=len(obs_after),
                            candidate_count=len(candidates),
                            duration_ms=round((time.perf_counter() - t_started) * 1000, 2),
                            status="OK" if new_obs_ok else "ERROR",
                            attributes={
                                "tool_name": name,
                                "target": target_arg,
                                "obs_id": new_obs_id,
                                "summary": out[:180],
                                "next_round": round_idx + 1,
                            },
                        )
                    )
                    next_step_idx += 1

                # Round boundary completed: store valid message prefix once on final round tool step.
                last_valid_messages = _compact_messages(messages)
                if tool_cp_indices:
                    checkpoints[tool_cp_indices[-1]].messages_snapshot = last_valid_messages
                    checkpoints[tool_cp_indices[-1]].obs_count = len(ledger.all_records())
                    checkpoints[tool_cp_indices[-1]].candidate_count = len(candidates)

                if done:
                    break

            # Stage 3: Anti-hallucination verification pipeline on every candidate
            cal_profile = load_calibration_profile()
            diff_by_path = {df.display_path: df for df in diff_files}
            prepared_stage3: list[tuple[Finding, DiffFile | None, AnchorResult, bool, str]] = []
            for finding in candidates:
                # 3A: Observation Citation Verification
                cites_ok, merged_cites, cite_reason = ledger.validate_citations(
                    finding.citations,
                    f"{finding.title} {finding.content}",
                    existing_code=finding.existing_code,
                )
                finding.citations = merged_cites

                # 3B: Deterministic Quote Anchor + Cross-file Relocation + Overlap-Checked LLM Re-location fallback
                with trace_span("anchor.resolve", {"finding.id": finding.id, "finding.path": finding.path}):
                    anchor = anchor_or_relocate(finding.existing_code, finding.path, diff_files)
                    if not anchor.anchored:
                        df = diff_by_path.get(finding.path)
                        if df is not None:
                            reloc_snippet, used_p, used_c, used_tokens = self._relocate_quote_with_llm(finding, df)
                            llm_calls += 1 if reloc_snippet is not None else 0
                            prompt_tokens += used_p
                            completion_tokens += used_c
                            total_tokens += used_tokens
                            if reloc_snippet:
                                orig_toks = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", finding.existing_code or ""))
                                new_toks = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", reloc_snippet))
                                overlap_ok = bool(orig_toks) and (len(orig_toks & new_toks) / len(orig_toks)) >= 0.5
                                if overlap_ok:
                                    retry_anchor = anchor_or_relocate(reloc_snippet, finding.path, diff_files)
                                    retry_anchor.relocation_retried = True
                                    if retry_anchor.anchored:
                                        finding.existing_code = reloc_snippet
                                        anchor = retry_anchor
                    finding.anchor = anchor
                    if anchor.relocated and anchor.resolved_path:
                        finding.path = anchor.resolved_path
                        warnings.append(f"{finding.id}: relocated uniquely to {anchor.resolved_path}")

                # 3C: Generate unified patch & dry-run verify if suggestion_code exists (fail-closed on non-git dirs)
                df = diff_by_path.get(finding.anchor.resolved_path or finding.path)
                if anchor.anchored and df is not None and finding.suggestion_code.strip():
                    patch = build_unified_patch(
                        df, anchor.start_line, anchor.end_line, finding.suggestion_code
                    )
                    finding.patch_diff = patch
                    if patch and (repo_dir / ".git").exists():
                        p_ok, _ = validate_patch_with_git(repo_dir, patch)
                        finding.patch_valid = p_ok
                        finding.patch_verification_status = "verified" if p_ok else "failed"
                    elif patch:
                        finding.patch_valid = None
                        finding.patch_verification_status = "unavailable"
                        warnings.append(
                            f"{finding.id}: patch_verification_unavailable (non-git target; git apply --check skipped)"
                        )

                prepared_stage3.append((finding, df, anchor, cites_ok, cite_reason))

            # 3D: Parallel Future AGI ai-evaluation Gate (preserves deterministic order while overlapping cloud RTT)
            def _eval_one(item: tuple[Finding, DiffFile | None, AnchorResult, bool, str]):
                f_item, df_item, anc_item, c_ok, _ = item
                cite_ctx = ledger.context_for_citations(f_item.citations if c_ok else [])
                return evaluate_finding(
                    f_item,
                    df_item,
                    cite_ctx,
                    anc_item,
                    citation_valid=c_ok,
                    min_faithfulness=self.min_faithfulness,
                )

            if len(prepared_stage3) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(prepared_stage3))) as eval_pool:
                    verdicts = list(eval_pool.map(_eval_one, prepared_stage3))
            else:
                verdicts = [_eval_one(item) for item in prepared_stage3]

            for (finding, _, anchor, cites_ok, cite_reason), verdict in zip(prepared_stage3, verdicts):
                finding.eval_verdict = verdict

                # 3E: Assign strict status (hard quarantine on failures — never leak line-0 hallucinations)
                fp = self.memory.fingerprint(finding.path, finding.title, finding.existing_code)
                if fp in dismissed_fps:
                    finding.status = "suppressed_memory"
                    finding.filter_reason = "Previously dismissed as false positive in repository memory."
                elif not anchor.anchored:
                    finding.status = "quarantined_ungrounded"
                    finding.filter_reason = anchor.reason
                elif not cites_ok:
                    finding.status = "quarantined_citation"
                    finding.filter_reason = cite_reason
                elif not verdict.passed:
                    finding.status = "quarantined_eval"
                    finding.filter_reason = "; ".join(verdict.reasons)
                else:
                    finding.status = "verified"

                if finding.status == "verified" and finding.regression_test_code.strip():
                    if os.getenv("VERIPR_ENABLE_REGRESSION_TESTS", "1") != "0":
                        reg_res = verify_finding_regression_in_docker(repo_dir, finding)
                        finding.regression_verification_status = reg_res["status"]
                        finding.regression_verification_detail = str(reg_res.get("detail") or "")[:500]
                        if reg_res["status"] == "reproduced_fail_to_pass":
                            finding.evidence_tier = "reproduced_regression"
                            finding.confidence = max(finding.confidence, 0.9)

                finding.calibrated_confidence = calibrate_confidence(
                    finding.confidence, finding.evidence_tier, cal_profile
                )

                checkpoints.append(
                    TrajectoryStepCheckpoint(
                        step_index=next_step_idx,
                        kind="EVAL",
                        name=f"eval.{finding.id}",
                        label=(
                            f"Verified {finding.id} (faith={verdict.faithfulness_score:.2f})"
                            if finding.status == "verified"
                            else f"Quarantined {finding.id} ({finding.status}): {finding.filter_reason[:90]}"
                        ),
                        obs_count=len(ledger.all_records()),
                        candidate_count=len(candidates),
                        status="OK" if finding.status == "verified" else "ERROR",
                        attributes={
                            "finding_id": finding.id,
                            "eval_engine": verdict.engine,
                            "check_label": verdict.check_label,
                            "faithfulness": verdict.faithfulness_score,
                            "groundedness": verdict.groundedness_score,
                            "status": finding.status,
                        },
                    )
                )
                next_step_idx += 1

                _emit({
                    "stage": "eval",
                    "finding_id": finding.id,
                    "path": finding.path,
                    "status": finding.status,
                    "anchored": anchor.anchored,
                    "start_line": anchor.start_line,
                    "faithfulness": verdict.faithfulness_score,
                    "groundedness": verdict.groundedness_score,
                    "engine": verdict.engine,
                    "check_label": verdict.check_label,
                })

            # Stage 4: Conservative Diff-Proof Fact-Checker (OCR REVIEW_FILTER_TASK)
            verified_candidates = [f for f in candidates if f.status == "verified"]
            fact_check_status = "skipped"
            if self.enable_fact_check and verified_candidates:
                fc_started = time.perf_counter()
                drops, fc_p, fc_c, fc_tokens, fc_ok, fc_err = self._fact_check_findings(verified_candidates, diff_files)
                llm_calls += 1
                prompt_tokens += fc_p
                completion_tokens += fc_c
                total_tokens += fc_tokens
                if fc_ok:
                    fact_check_status = "verified"
                    for f in verified_candidates:
                        if f.id in drops:
                            f.status = "quarantined_fact_check"
                            f.filter_reason = drops[f.id]
                else:
                    fact_check_status = "unavailable"
                    warnings.append(f"fact_check_unavailable: {fc_err}")
                checkpoints.append(
                    TrajectoryStepCheckpoint(
                        step_index=next_step_idx,
                        kind="GUARDRAIL",
                        name="fact_check.execute",
                        label=(
                            f"Fact-checked {len(verified_candidates)} candidate(s), dropped {len(drops)}"
                            if fc_ok
                            else f"Fact-check unavailable ({fc_err[:80]})"
                        ),
                        obs_count=len(ledger.all_records()),
                        candidate_count=len(candidates),
                        tokens=fc_tokens,
                        duration_ms=round((time.perf_counter() - fc_started) * 1000, 2),
                        status="OK" if fc_ok else "ERROR",
                        attributes={"checked": len(verified_candidates), "dropped": len(drops), "status": fact_check_status},
                    )
                )
                next_step_idx += 1
                _emit({"stage": "fact_check", "checked": len(verified_candidates), "dropped": len(drops), "status": fact_check_status})

            # Validate summary citations
            if summary_markdown.strip():
                sum_ok, _, sum_reason = ledger.validate_citations([], summary_markdown)
                if not sum_ok:
                    warnings.append(f"summary_citation_warning: {sum_reason}")
            else:
                sum_ok = True
                verified = [f for f in candidates if f.status == "verified"]
                summary_markdown = (
                    f"Reviewed {len(diff_files)} file(s): {len(verified)} verified finding(s), "
                    f"{len(candidates) - len(verified)} quarantined."
                )

            # Metrics
            verified_list = [f for f in candidates if f.status == "verified"]
            avg_faith = (
                sum(f.eval_verdict.faithfulness_score for f in verified_list) / len(verified_list)
                if verified_list
                else 1.0
            )
            avg_ground = (
                sum(f.eval_verdict.groundedness_score for f in verified_list) / len(verified_list)
                if verified_list
                else 1.0
            )
            metrics = ReviewMetrics(
                files_changed=len(diff_files),
                rules_applied=len(set(rules_matched.values())),
                total_candidates=len(candidates),
                verified_count=len(verified_list),
                quarantined_ungrounded=sum(1 for f in candidates if f.status == "quarantined_ungrounded"),
                quarantined_citation=sum(1 for f in candidates if f.status == "quarantined_citation"),
                quarantined_fact_check=sum(1 for f in candidates if f.status == "quarantined_fact_check"),
                quarantined_eval=sum(1 for f in candidates if f.status == "quarantined_eval"),
                suppressed_memory=sum(1 for f in candidates if f.status == "suppressed_memory"),
                avg_faithfulness=round(avg_faith, 4),
                avg_groundedness=round(avg_ground, 4),
                turing_eval_count=sum(1 for f in candidates if f.eval_verdict.check_label == "turing"),
                local_fallback_eval_count=sum(
                    1 for f in candidates if f.eval_verdict.check_label == "local fallback"
                ),
                unavailable_eval_count=sum(
                    1 for f in candidates if f.eval_verdict.check_label == "unverified"
                ),
                llm_calls=llm_calls,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cached_prompt_tokens=cached_prompt_tokens,
                cache_prefix_breaks=cache_prefix_breaks,
                prompt_cache_hit_ratio=round(cached_prompt_tokens / prompt_tokens, 4) if prompt_tokens > 0 else 0.0,
                total_tokens=total_tokens,
                estimated_cost_usd=estimate_llm_cost_usd(
                    self.model,
                    prompt_tokens,
                    completion_tokens,
                    cached_prompt_tokens=cached_prompt_tokens,
                ),
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            root_span.set_attribute("veripr.verified_count", metrics.verified_count)
            root_span.set_attribute("veripr.quarantined_total", metrics.total_candidates - metrics.verified_count)
            root_span.set_attribute("veripr.turing_eval_count", metrics.turing_eval_count)
            root_span.set_attribute("veripr.fact_check_status", fact_check_status)
            root_span.set_attribute("veripr.prompt_tokens", metrics.prompt_tokens)
            root_span.set_attribute("veripr.completion_tokens", metrics.completion_tokens)
            root_span.set_attribute("veripr.cached_prompt_tokens", metrics.cached_prompt_tokens)
            root_span.set_attribute("veripr.cache_prefix_breaks", metrics.cache_prefix_breaks)
            root_span.set_attribute("veripr.prompt_cache_hit_ratio", metrics.prompt_cache_hit_ratio)
            root_span.set_attribute("veripr.total_tokens", metrics.total_tokens)
            root_span.set_attribute("veripr.estimated_cost_usd", metrics.estimated_cost_usd)

        if self.flush_traces:
            flush_telemetry()
        spans = get_recorder().spans_for_trace(trace_id)
        eval_engine = (
            verified_list[0].eval_verdict.engine
            if verified_list
            else (candidates[0].eval_verdict.engine if candidates else _select_eval_engine()[0])
        )
        override_desc = rule_preset or ("custom-rules" if rule_override_text else "")
        run = ReviewRun(
            run_id=run_id,
            owner_id=owner_id,
            repo_path=str(repo_dir),
            target_label=target_label,
            created_at=created_at,
            model=self.model,
            eval_engine=eval_engine,
            fact_check_status=fact_check_status,  # type: ignore[arg-type]
            trace_id=trace_id,
            parent_run_id=parent_run.run_id if parent_run else None,
            branch_name=branch_name,
            branch_from_step=from_step,
            branch_rule_override=override_desc or None,
            branch_prompt_override=prompt_override,
            rules_matched=rules_matched,
            diff_files=diff_files,
            findings=candidates,
            observations=ledger.all_records(),
            spans=spans,
            checkpoints=checkpoints,
            summary_markdown=summary_markdown,
            summary_citations_valid=sum_ok,
            warnings=warnings,
            metrics=metrics,
        )
        if replay_meta and replay_meta.get("checkpoint", {}).get("checkpoint_id"):
            cp_id = replay_meta["checkpoint"]["checkpoint_id"]
            run.warnings.append(f"trajectdb_replay_checkpoint:{cp_id}")

        from .trajectory import VeriPRTrajectLayer

        layer = self.traject_layer or VeriPRTrajectLayer()
        _raise_if_cancelled(should_stop)
        layer.record_run(run)
        self.memory.save_run(run)
        return run

    def _relocate_quote_with_llm(self, finding: Finding, diff_file: DiffFile) -> tuple[str | None, int, int, int]:
        try:
            with trace_span("anchor.llm_relocate", {"finding.id": finding.id}):
                resp = self.backend.create_completion(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": _RELOCATE_PROMPT},
                        {
                            "role": "user",
                            "content": (
                                f"File: {finding.path}\nFinding: {finding.content}\n"
                                f"Original snippet:\n{finding.existing_code}\n\n"
                                f"Diff:\n{diff_file.raw_diff[:6000]}"
                            ),
                        },
                    ],
                )
                p_tok, c_tok, tokens = _usage_counts(getattr(resp, "usage", None))
                block = _extract_code_block(resp.choices[0].message.content or "")
                return (block or None), p_tok, c_tok, tokens
        except Exception:
            return None, 0, 0, 0

    def _fact_check_findings(
        self, findings: list[Finding], diff_files: list[DiffFile]
    ) -> tuple[dict[str, str], int, int, int, bool, str]:
        try:
            with trace_span("fact_check.execute", {"candidates": len(findings)}):
                combined_diff = "\n\n".join(df.raw_diff for df in diff_files)[:16000]
                payload = [
                    {
                        "id": f.id,
                        "path": f.path,
                        "category": f.category,
                        "title": f.title,
                        "content": f.content,
                        "existing_code": f.existing_code,
                    }
                    for f in findings
                ]
                resp = self.backend.create_completion(
                    model=self.model,
                    messages=[
                        {"role": "system", "content": _FACT_CHECK_PROMPT},
                        {
                            "role": "user",
                            "content": f"<diff>\n{combined_diff}\n</diff>\n\n<findings>\n{json.dumps(payload, indent=2)}\n</findings>",
                        },
                    ],
                )
                p_tok, c_tok, tokens = _usage_counts(getattr(resp, "usage", None))
                raw_text = resp.choices[0].message.content or ""
                data = _parse_json_object(raw_text)
                if "drop" not in data or not isinstance(data.get("drop"), list):
                    return {}, p_tok, c_tok, tokens, False, "fact-checker response missing JSON 'drop' list"
                drops: dict[str, str] = {}
                for item in data.get("drop", []):
                    if isinstance(item, dict) and item.get("id") and item.get("reason"):
                        drops[str(item["id"])] = str(item["reason"])
                return drops, p_tok, c_tok, tokens, True, ""
        except Exception as exc:
            return {}, 0, 0, 0, False, f"{type(exc).__name__}: {exc}"
