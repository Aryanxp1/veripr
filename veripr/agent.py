from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

from openai import APIStatusError, OpenAI, RateLimitError

from .anchor import anchor_or_relocate, build_unified_patch, validate_patch_with_git
from .diff_parser import load_git_diff
from .evaluation import _select_eval_engine, evaluate_finding
from .github_bridge import fetch_github_pr_diff, resolve_target_input
from .memory import VeriPRMemoryStore
from .models import AnchorResult, DiffFile, Finding, ReviewMetrics, ReviewRun
from .rules import TeamRuleEngine
from .telemetry import current_trace_id, flush_telemetry, get_recorder, init_telemetry, trace_span
from .tools import ObservationLedger, RepoToolchain, openai_tool_definitions


class ChatBackend(Protocol):
    def create_completion(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.1,
    ) -> Any: ...


class OpenAIChatBackend:
    """OpenAI-compatible client automatically traced by traceai-openai, with cross-provider failover."""

    def __init__(self, api_key: str | None = None, base_url: str | None = None) -> None:
        init_telemetry()
        key = api_key or os.getenv("VERIPR_API_KEY") or os.getenv("OPENAI_API_KEY")
        url = base_url or os.getenv("VERIPR_BASE_URL") or os.getenv("OPENAI_BASE_URL")
        if not key:
            raise RuntimeError(
                "No LLM API key found. Set VERIPR_API_KEY (or OPENAI_API_KEY) in .env or environment."
            )
        kwargs: dict[str, Any] = {"api_key": key, "timeout": 90.0}
        if url:
            kwargs["base_url"] = url
        self._client = OpenAI(**kwargs)
        self._base_url = url or ""

        fb_key = os.getenv("VERIPR_FALLBACK_API_KEY")
        fb_url = os.getenv("VERIPR_FALLBACK_BASE_URL")
        fb_model = os.getenv("VERIPR_FALLBACK_MODEL")
        self._fallback_model = fb_model or ""
        if fb_key and (fb_key != key or fb_url != url):
            fb_kwargs: dict[str, Any] = {"api_key": fb_key, "timeout": 90.0}
            if fb_url:
                fb_kwargs["base_url"] = fb_url
            self._fallback_client: OpenAI | None = OpenAI(**fb_kwargs)
        else:
            self._fallback_client = None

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

        def _is_transient(exc: Exception) -> bool:
            if isinstance(exc, RateLimitError):
                return True
            if isinstance(exc, APIStatusError):
                return int(getattr(exc, "status_code", 0) or 0) in {429, 502, 503, 504}
            return False

        last_err: Exception | None = None
        try:
            return self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            if not _is_transient(exc):
                raise
            last_err = exc
            time.sleep(1.2)
            try:
                return self._client.chat.completions.create(**kwargs)
            except Exception as retry_exc:
                if not _is_transient(retry_exc):
                    raise
                last_err = retry_exc

        if model.endswith(":free") and model != "openrouter/free":
            try:
                free_kwargs = dict(kwargs, model="openrouter/free")
                return self._client.chat.completions.create(**free_kwargs)
            except Exception as free_exc:
                if not _is_transient(free_exc):
                    raise
                last_err = free_exc

        if self._fallback_client is not None:
            fb_kwargs = dict(kwargs, model=self._fallback_model or model)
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


_SYSTEM_PROMPT = """You are VeriPR, an enterprise code-review agent designed to avoid hallucinations.

Strict rules:
1. You MUST inspect changed files with `inspect_diff_hunks` and gather supporting code context with `read_repo_file`, `search_codebase`, or `inspect_python_symbols` before reporting issues.
2. Every tool call returns an observation tag `[[obs-xxxxxx]]`. Every finding you submit via `submit_finding` MUST cite real observation IDs from this run in `citations`, and your `existing_code` MUST be copied verbatim from the diff or file.
3. Follow the team-specific rules provided for each file path — do not give generic style advice when concrete bug, security, concurrency, error-handling, or contract issues exist.
4. Respect repository memory: avoid repeating patterns previously dismissed by the team unless genuinely new broken behavior is introduced.
5. When done inspecting all changed files, call `task_done` with a concise markdown summary where every factual claim cites `[[obs-xxxxxx]]`."""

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
    ) -> None:
        init_telemetry()
        self.model = model or os.getenv("VERIPR_MODEL") or "gpt-4o-mini"
        self.backend = backend or OpenAIChatBackend()
        self.memory = memory or VeriPRMemoryStore()
        self.max_rounds = max_rounds
        self.min_faithfulness = min_faithfulness
        self.enable_fact_check = enable_fact_check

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
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> ReviewRun:
        resolved_dir, resolved_pr, is_remote = resolve_target_input(str(repo_path), pr_ref=pr_ref)
        if resolved_pr:
            diff_files, label = fetch_github_pr_diff(resolved_pr)
            return self.review_diff_files(resolved_dir, diff_files, target_label=label, on_event=on_event)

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
        return self.review_diff_files(resolved_dir, diff_files, target_label=target_label, on_event=on_event)

    def review_diff_files(
        self,
        repo_path: str | Path,
        diff_files: list[DiffFile],
        *,
        target_label: str = "diff",
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> ReviewRun:
        def _emit(event: dict[str, Any]) -> None:
            if on_event is not None:
                try:
                    on_event(event)
                except Exception:
                    pass
        started = time.perf_counter()
        repo_dir = Path(repo_path).resolve()
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        created_at = datetime.now(timezone.utc).isoformat()
        ledger = ObservationLedger()
        rules_engine = TeamRuleEngine(repo_dir)
        toolchain = RepoToolchain(repo_dir, diff_files, rules_engine, ledger)
        warnings: list[str] = []
        llm_calls = 0
        total_tokens = 0

        with trace_span(
            "veripr.review",
            {"veripr.run_id": run_id, "veripr.repo": str(repo_dir), "veripr.files": len(diff_files)},
        ) as root_span:
            trace_id = current_trace_id()
            if not diff_files:
                run = ReviewRun(
                    run_id=run_id,
                    repo_path=str(repo_dir),
                    target_label=target_label,
                    created_at=created_at,
                    model=self.model,
                    trace_id=trace_id,
                    summary_markdown="No changes detected in target diff.",
                    metrics=ReviewMetrics(duration_ms=round((time.perf_counter() - started) * 1000, 2)),
                )
                self.memory.save_run(run)
                return run

            # Stage 1: Deterministic rule matching
            rules_matched: dict[str, str] = {}
            rule_prompt_blocks: list[str] = []
            with trace_span("rules.match", {"files.count": len(diff_files)}):
                seen_rules: set[str] = set()
                for df in diff_files:
                    if df.is_binary:
                        continue
                    rname, rtext = rules_engine.resolve_for_file(df)
                    rules_matched[df.display_path] = rname
                    if rname not in seen_rules:
                        seen_rules.add(rname)
                        rule_prompt_blocks.append(f"### Team Rule `{rname}`\n{rtext}")
                _emit({"stage": "rules", "files": len(diff_files), "rules": len(seen_rules)})

            # Repo memory context
            dismissed_fps = self.memory.dismissed_fingerprints(str(repo_dir))
            feedback_notes = self.memory.recent_feedback_notes(str(repo_dir))
            memory_block = "\n".join(feedback_notes) if feedback_notes else "(no prior feedback in this repository)"

            file_overview = "\n".join(
                f"- `{df.display_path}` ({df.status}, {len(df.hunks)} hunk(s), rule=`{rules_matched.get(df.display_path, 'default.md')}`)"
                for df in diff_files
                if not df.is_binary
            )

            messages: list[dict[str, Any]] = [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"Repository: `{repo_dir}`\nTarget: {target_label}\n\n"
                        f"### Changed Files\n{file_overview}\n\n"
                        f"### Matched Team Rules\n" + "\n\n".join(rule_prompt_blocks) + "\n\n"
                        f"### Repository Memory (Recent Human Feedback)\n{memory_block}\n\n"
                        f"You have {self.max_rounds} tool-calling rounds. In round 1, batch `inspect_diff_hunks` calls for ALL listed changed files together in parallel, submit any confirmed issues via `submit_finding` citing `[[obs-xxxxxx]]`, and call `task_done` as soon as done (aim for 2-4 rounds total)."
                    ),
                },
            ]

            candidates: list[Finding] = []
            summary_markdown = ""
            tools = openai_tool_definitions()
            done = False

            # Stage 2: Tool-calling agent loop (+ grace round)
            for round_idx in range(self.max_rounds + 1):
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

                with trace_span("llm.agent_round", {"round": round_idx + 1, "grace": is_grace}):
                    _emit({"stage": "round", "round": round_idx + 1, "grace": is_grace})
                    resp = self.backend.create_completion(
                        model=self.model, messages=messages, tools=active_tools
                    )
                    llm_calls += 1
                    usage = getattr(resp, "usage", None)
                    if usage is not None:
                        total_tokens += int(getattr(usage, "total_tokens", 0) or 0)

                msg = resp.choices[0].message
                tool_calls = getattr(msg, "tool_calls", None) or []
                assistant_entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": msg.content or "",
                }
                if tool_calls:
                    serialized_calls: list[dict[str, Any]] = []
                    for tc in tool_calls:
                        if hasattr(tc, "model_dump"):
                            serialized_calls.append(tc.model_dump(exclude_none=True))
                        else:
                            entry: dict[str, Any] = {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.function.name,
                                    "arguments": tc.function.arguments,
                                },
                            }
                            extra = getattr(tc, "extra_content", None) or getattr(tc, "model_extra", None)
                            if extra:
                                entry["extra_content"] = extra
                            serialized_calls.append(entry)
                    assistant_entry["tool_calls"] = serialized_calls
                messages.append(assistant_entry)

                if not tool_calls:
                    if is_grace or msg.content:
                        summary_markdown = msg.content or summary_markdown
                        break
                    messages.append(
                        {"role": "user", "content": "Call a tool or invoke `task_done` when finished."}
                    )
                    continue

                for tc in tool_calls:
                    name = tc.function.name
                    args = _parse_json_object(tc.function.arguments)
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
                        elif name == "submit_finding":
                            fid = f"f-{len(candidates) + 1:03d}"
                            f_path = str(args.get("path", "")).replace("\\", "/").lstrip("/")
                            raw_cites = args.get("citations") or []
                            cites = [str(c).strip("[]") for c in raw_cites if str(c).strip()]
                            finding = Finding(
                                id=fid,
                                path=f_path,
                                title=str(args.get("title", "Issue")),
                                content=str(args.get("content", "")),
                                category=str(args.get("category", "bug")),  # type: ignore[arg-type]
                                severity=str(args.get("severity", "medium")),  # type: ignore[arg-type]
                                rule_matched=rules_matched.get(f_path, rules_engine.default_rule_name),
                                existing_code=str(args.get("existing_code", "")),
                                suggestion_code=str(args.get("suggestion_code", "")),
                                citations=cites,
                            )
                            candidates.append(finding)
                            out = f"Recorded candidate finding {fid} for verification."
                        elif name == "task_done":
                            summary_markdown = str(args.get("summary_markdown", ""))
                            out = "Review finalized."
                            done = True
                        else:
                            out = f"Error: unknown tool {name}"
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": out})

                if done:
                    break

            # Stage 3: Anti-hallucination verification pipeline on every candidate
            diff_by_path = {df.display_path: df for df in diff_files}
            for finding in candidates:
                # 3A: Observation Citation Verification
                cites_ok, merged_cites, cite_reason = ledger.validate_citations(
                    finding.citations, f"{finding.title} {finding.content}"
                )
                finding.citations = merged_cites

                # 3B: Deterministic Quote Anchor + Cross-file Relocation + LLM Re-location fallback
                with trace_span("anchor.resolve", {"finding.id": finding.id, "finding.path": finding.path}):
                    anchor = anchor_or_relocate(finding.existing_code, finding.path, diff_files)
                    if not anchor.anchored:
                        df = diff_by_path.get(finding.path)
                        if df is not None:
                            reloc_snippet, used_tokens = self._relocate_quote_with_llm(finding, df)
                            llm_calls += 1 if reloc_snippet is not None else 0
                            total_tokens += used_tokens
                            if reloc_snippet:
                                retry_anchor = anchor_or_relocate(reloc_snippet, finding.path, diff_files)
                                retry_anchor.relocation_retried = True
                                if retry_anchor.anchored:
                                    finding.existing_code = reloc_snippet
                                    anchor = retry_anchor
                    finding.anchor = anchor
                    if anchor.relocated and anchor.resolved_path:
                        finding.path = anchor.resolved_path
                        warnings.append(f"{finding.id}: relocated uniquely to {anchor.resolved_path}")

                # 3C: Generate unified patch & dry-run verify if suggestion_code exists
                df = diff_by_path.get(finding.anchor.resolved_path or finding.path)
                if anchor.anchored and df is not None and finding.suggestion_code.strip():
                    patch = build_unified_patch(
                        df, anchor.start_line, anchor.end_line, finding.suggestion_code
                    )
                    finding.patch_diff = patch
                    if patch and (repo_dir / ".git").exists():
                        p_ok, _ = validate_patch_with_git(repo_dir, patch)
                        finding.patch_valid = p_ok
                    elif patch:
                        finding.patch_valid = True

                # 3D: Future AGI ai-evaluation Gate
                cite_ctx = ledger.context_for_citations(finding.citations)
                verdict = evaluate_finding(
                    finding,
                    df,
                    cite_ctx,
                    anchor,
                    citation_valid=cites_ok,
                    min_faithfulness=self.min_faithfulness,
                )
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
                })

            # Stage 4: Conservative Diff-Proof Fact-Checker (OCR REVIEW_FILTER_TASK)
            verified_candidates = [f for f in candidates if f.status == "verified"]
            if self.enable_fact_check and verified_candidates:
                drops, fc_tokens = self._fact_check_findings(verified_candidates, diff_files)
                llm_calls += 1
                total_tokens += fc_tokens
                for f in verified_candidates:
                    if f.id in drops:
                        f.status = "quarantined_fact_check"
                        f.filter_reason = drops[f.id]
                _emit({"stage": "fact_check", "checked": len(verified_candidates), "dropped": len(drops)})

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
                llm_calls=llm_calls,
                total_tokens=total_tokens,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            root_span.set_attribute("veripr.verified_count", metrics.verified_count)
            root_span.set_attribute("veripr.quarantined_total", metrics.total_candidates - metrics.verified_count)

        flush_telemetry()
        spans = get_recorder().spans_for_trace(trace_id)
        eval_engine = (
            verified_list[0].eval_verdict.engine
            if verified_list
            else (candidates[0].eval_verdict.engine if candidates else _select_eval_engine()[0])
        )
        run = ReviewRun(
            run_id=run_id,
            repo_path=str(repo_dir),
            target_label=target_label,
            created_at=created_at,
            model=self.model,
            eval_engine=eval_engine,
            trace_id=trace_id,
            rules_matched=rules_matched,
            diff_files=diff_files,
            findings=candidates,
            observations=ledger.all_records(),
            spans=spans,
            summary_markdown=summary_markdown,
            summary_citations_valid=sum_ok,
            warnings=warnings,
            metrics=metrics,
        )
        self.memory.save_run(run)
        return run

    def _relocate_quote_with_llm(self, finding: Finding, diff_file: DiffFile) -> tuple[str | None, int]:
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
                tokens = int(getattr(getattr(resp, "usage", None), "total_tokens", 0) or 0)
                block = _extract_code_block(resp.choices[0].message.content or "")
                return (block or None), tokens
        except Exception:
            return None, 0

    def _fact_check_findings(self, findings: list[Finding], diff_files: list[DiffFile]) -> tuple[dict[str, str], int]:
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
                tokens = int(getattr(getattr(resp, "usage", None), "total_tokens", 0) or 0)
                data = _parse_json_object(resp.choices[0].message.content or "")
                drops: dict[str, str] = {}
                for item in data.get("drop", []):
                    if isinstance(item, dict) and item.get("id") and item.get("reason"):
                        drops[str(item["id"])] = str(item["reason"])
                return drops, tokens
        except Exception:
            return {}, 0
