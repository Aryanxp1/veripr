from __future__ import annotations

import builtins
import keyword
import os
import re
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from .models import AnchorResult, DiffFile, EvalVerdict, Finding
from .telemetry import trace_span

_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b")
_OMISSION_CLAIM_RE = re.compile(
    r"(?:missing|without(?:\s+any)?|lacks?|never\s+(?:sets?|passes?))\s+(?:a\s+)?`?([A-Za-z_][A-Za-z0-9_]{2,})`?",
    re.IGNORECASE,
)
_RESET_AT_RE = re.compile(r'"reset_at"\s*:\s*"([^"]+)"')
_LOCAL_EVAL_LOCK = threading.Lock()
_TURING_RL_LOCK = threading.Lock()
_TURING_RL_UNTIL: float = 0.0
_TURING_RL_REASON: str = ""
_TURING_RL_COOLDOWN_S: float = 120.0


def _local_nli_model_available() -> bool:
    """Return True only when fi.evals' local transformer NLI model is actually available."""
    try:
        from fi.evals.metrics.hallucination import nli

        return bool(nli._get_nli_pipeline())
    except Exception:
        return False


def _reset_turing_rate_limit_cache() -> None:
    global _TURING_RL_UNTIL, _TURING_RL_REASON
    with _TURING_RL_LOCK:
        _TURING_RL_UNTIL = 0.0
        _TURING_RL_REASON = ""


def _compute_rate_limit_cooldown_s(raw: str) -> float:
    """Honor ISO reset_at from Future AGI 429 responses (bounded to [120s, 3600s])."""
    m = _RESET_AT_RE.search(raw or "")
    if not m:
        return _TURING_RL_COOLDOWN_S
    try:
        iso = m.group(1).replace("Z", "+00:00")
        reset_dt = datetime.fromisoformat(iso)
        if reset_dt.tzinfo is None:
            reset_dt = reset_dt.replace(tzinfo=timezone.utc)
        delta_s = (reset_dt - datetime.now(timezone.utc)).total_seconds()
        if delta_s > 0:
            return max(_TURING_RL_COOLDOWN_S, min(3600.0, delta_s))
    except Exception:
        pass
    return _TURING_RL_COOLDOWN_S


def _parse_turing_rate_limit_reason(raw: str) -> tuple[bool, str]:
    text = raw or ""
    low = text.lower()
    is_rl = ("rate_limit" in low) or ("rate limited" in low) or ("429" in low)
    if not is_rl:
        return False, text
    m = _RESET_AT_RE.search(text)
    if m:
        return True, f"Future AGI Turing rate limit reached (429, resets {m.group(1)}); evaluated with local fallback"
    return True, "Future AGI Turing rate limit reached (429); evaluated with local fallback"
_LANG_BUILTINS = (
    set(dir(builtins))
    | set(keyword.kwlist)
    | {
        "self", "cls",
        "Error", "TypeError", "SyntaxError", "ReferenceError", "Promise", "Response", "Request",
        "true", "false", "null", "undefined", "void", "string", "number", "boolean",
        "const", "let", "var", "function", "throw", "catch", "finally", "switch", "case",
        "defer", "func", "go", "chan", "struct", "interface", "package", "select",
    }
)


def _extract_claim_code_tokens(text: str, ctx_ids: set[str]) -> set[str]:
    """Extract code-shaped tokens and context-matched identifiers without penalizing ordinary English prose."""
    tokens: set[str] = set()
    for bt in re.findall(r"`([A-Za-z_][A-Za-z0-9_.]*)`", text or ""):
        base = bt.split(".")[0]
        if base not in _LANG_BUILTINS:
            tokens.add(base)
    for tok in _extract_code_identifiers(text):
        if tok in _LANG_BUILTINS:
            continue
        is_code_shaped = (
            "_" in tok
            or bool(re.search(r"[a-z][A-Z]", tok))
            or (len(tok) >= 3 and tok.isupper())
        )
        if is_code_shaped or tok in ctx_ids:
            tokens.add(tok)
    return tokens


def _extract_code_identifiers(text: str) -> set[str]:
    stop = {
        "the", "and", "for", "with", "that", "this", "from", "when", "into",
        "code", "line", "file", "diff", "check", "missing", "error", "return",
        "should", "could", "would", "value", "none", "true", "false", "function",
    }
    return {tok for tok in _IDENT_RE.findall(text or "") if tok.lower() not in stop}


def _select_eval_engine() -> tuple[str, str | None, bool]:
    """Choose Future AGI ai-evaluation engine based on configured credentials."""
    if os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY"):
        return "turing", "turing_flash", False
    eval_model = os.getenv("FI_EVAL_MODEL")
    if eval_model:
        return "local", eval_model, True
    return "local", None, False


def _run_fi_metric(eval_name: str, *, engine: str, model: str | None, augment: bool, **kwargs: Any) -> tuple[float, bool, str, str]:
    def _run_local(fallback_note: str = "") -> tuple[float, bool, str, str]:
        with _LOCAL_EVAL_LOCK:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                from fi.evals import evaluate

                local_metric = "faithfulness" if eval_name == "is_factually_consistent" else eval_name
                local_kwargs = dict(kwargs)
                if local_metric == "faithfulness":
                    local_kwargs.pop("input", None)
                fallback = evaluate(local_metric, engine="local", **local_kwargs)
                score = float(fallback.score) if fallback.score is not None else 0.0
                passed = bool(fallback.passed) if fallback.passed is not None else score >= 0.5
                prefix = f"fallback(local) {fallback_note}: " if fallback_note else ""
                return score, passed, f"{prefix}{fallback.reason or ''}".strip(), "local"

    def _exec() -> tuple[float, bool, str, str]:
        global _TURING_RL_UNTIL, _TURING_RL_REASON
        if engine == "turing":
            with _TURING_RL_LOCK:
                if time.monotonic() < _TURING_RL_UNTIL and _TURING_RL_REASON:
                    return _run_local(_TURING_RL_REASON)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            from fi.evals import evaluate

            eval_kwargs: dict[str, Any] = {"engine": engine}
            if augment and model and engine == "local":
                eval_kwargs["augment"] = True
                eval_kwargs["model"] = model
            elif engine == "turing" and model:
                eval_kwargs["model"] = model
            try:
                res = evaluate(eval_name, **eval_kwargs, **kwargs)
            except Exception as exc:
                if engine != "local":
                    is_rl, clean_note = _parse_turing_rate_limit_reason(str(exc))
                    if is_rl:
                        with _TURING_RL_LOCK:
                            _TURING_RL_UNTIL = time.monotonic() + _compute_rate_limit_cooldown_s(str(exc))
                            _TURING_RL_REASON = clean_note
                        return _run_local(clean_note)
                    raise RuntimeError(f"Turing evaluator error: {clean_note}") from exc
                raise

            res_err = getattr(res, "error", None)
            res_status = str(getattr(res, "status", "completed") or "completed").lower()
            res_reason = str(getattr(res, "reason", "") or "")
            failed_cloud = engine != "local" and (
                res_status == "failed"
                or res.score is None
                or bool(res_err)
                or "rate_limit" in res_reason.lower()
                or "failed to evaluate" in res_reason.lower()
            )
            if failed_cloud:
                err_note = str(res_err or res_reason or f"status={res_status}, score=None")
                is_rl, clean_note = _parse_turing_rate_limit_reason(err_note)
                if is_rl:
                    with _TURING_RL_LOCK:
                        _TURING_RL_UNTIL = time.monotonic() + _compute_rate_limit_cooldown_s(err_note)
                        _TURING_RL_REASON = clean_note
                    return _run_local(clean_note)
                raise RuntimeError(f"Turing evaluator error: {clean_note}")

            score = float(res.score) if res.score is not None else 0.0
            passed = bool(res.passed) if res.passed is not None else score >= 0.5
            return score, passed, res_reason, engine

    if engine == "local":
        with _LOCAL_EVAL_LOCK:
            return _exec()
    return _exec()


def evaluate_finding(
    finding: Finding,
    diff_file: DiffFile | None,
    citation_context: str,
    anchor: AnchorResult,
    *,
    citation_valid: bool,
    min_faithfulness: float = 0.45,
) -> EvalVerdict:
    """Evaluate a review finding with Future AGI ai-evaluation + deterministic code grounding."""
    with trace_span(
        "eval.finding",
        {"finding.id": finding.id, "finding.path": finding.path, "anchor.anchored": anchor.anchored},
    ) as span:
        engine, eval_model, augment = _select_eval_engine()

        # Build concise grounded context: anchored hunk + diff excerpt + cited observations
        hunk_excerpt = diff_file.raw_diff[:4000] if diff_file else ""
        context_text = "\n".join(
            part
            for part in (
                f"Target file: {anchor.resolved_path or finding.path} (lines {anchor.start_line}-{anchor.end_line})",
                f"Quoted code:\n{finding.existing_code}",
                f"Diff excerpt:\n{hunk_excerpt}",
                f"Cited tool observations:\n{citation_context[:3000]}",
            )
            if part.strip()
        )
        claim_text = f"{finding.title}. {finding.content}"
        target_path_label = anchor.resolved_path or finding.path
        query_text = f"Review {target_path_label} against team rule {finding.rule_matched}"

        reasons: list[str] = []
        details: dict[str, Any] = {}

        # Deterministic code-symbol existence checks use full observed file/citation corpus
        # while keeping context_text compact for Turing/local NLI calls.
        symbol_corpus = "\n".join(
            part
            for part in (
                context_text,
                citation_context,
                diff_file.new_content if diff_file and diff_file.new_content else "",
            )
            if part
        )
        ctx_ids = _extract_code_identifiers(symbol_corpus)
        rule_tokens = {r.strip() for r in (finding.rule_matched or "").split("+") if r.strip()}
        rule_tokens |= {r.removesuffix(".md") for r in rule_tokens}
        allowed_doc_refs = rule_tokens | {target_path_label, os.path.basename(target_path_label)}
        backticked = set(re.findall(r"`([A-Za-z_][A-Za-z0-9_.]*)`", finding.content + " " + finding.title))
        missing_symbols = sorted(
            sym
            for sym in backticked
            if sym not in _LANG_BUILTINS
            and sym not in allowed_doc_refs
            and sym.split(".")[0] not in _LANG_BUILTINS
            and sym.split(".")[0] not in ctx_ids
            and sym not in symbol_corpus
        )
        claim_code_tokens = _extract_claim_code_tokens(claim_text, ctx_ids)
        symbol_ratio = (
            len(claim_code_tokens & ctx_ids) / len(claim_code_tokens)
            if claim_code_tokens
            else 0.5
        )

        # Run Future AGI ai-evaluation metrics; skip remote Turing cloud calls if deterministic gates already failed
        deterministic_ready = anchor.anchored and citation_valid and len(missing_symbols) == 0
        fi_faith = 0.0
        fi_ground = 0.0
        fi_contra = 1.0
        fi_consistent: float | None = None
        effective_engine = engine if deterministic_ready else "local"
        eval_errored = False
        fallback_reason = ""
        try:
            fi_faith, _, faith_reason, _ = _run_fi_metric(
                "faithfulness",
                engine="local",
                model=eval_model,
                augment=augment,
                output=claim_text,
                context=context_text,
            )
            fi_contra, _, contra_reason, _ = _run_fi_metric(
                "contradiction_detection",
                engine="local",
                model=None,
                augment=False,
                output=claim_text,
                context=context_text,
            )
            if deterministic_ready and engine == "turing":
                with ThreadPoolExecutor(max_workers=2) as pool:
                    fut_ground = pool.submit(
                        _run_fi_metric,
                        "groundedness",
                        engine="turing",
                        model=eval_model,
                        augment=False,
                        input=query_text,
                        output=claim_text,
                        context=context_text,
                    )
                    fut_consist = pool.submit(
                        _run_fi_metric,
                        "is_factually_consistent",
                        engine="turing",
                        model=eval_model,
                        augment=False,
                        output=claim_text,
                        context=context_text,
                    )
                    fi_ground, _, ground_reason, effective_engine = fut_ground.result()
                    fi_consistent, _, consist_reason, consist_engine = fut_consist.result()
                details["fi_turing_consistent"] = {
                    "score": round(fi_consistent, 4),
                    "engine": consist_engine,
                    "reason": consist_reason,
                }
                if consist_engine != "turing":
                    fi_consistent = None
                    fallback_reason = consist_reason or ground_reason or "turing fallback to local"
                elif effective_engine != "turing":
                    fallback_reason = ground_reason or "turing groundedness fallback to local"
            else:
                if deterministic_ready and engine != "turing":
                    fallback_reason = "FI_API_KEY/FI_SECRET_KEY not configured; evaluated with local heuristics"
                fi_ground, _, ground_reason, effective_engine = _run_fi_metric(
                    "groundedness",
                    engine="local",
                    model=eval_model if engine == "local" else None,
                    augment=augment and engine == "local",
                    input=query_text,
                    output=claim_text,
                    context=context_text,
                )
            details["fi_faithfulness"] = {"score": round(fi_faith, 4), "reason": faith_reason}
            details["fi_groundedness"] = {"score": round(fi_ground, 4), "reason": ground_reason}
            nli_model_available = _local_nli_model_available()
            details["fi_contradiction"] = {
                "score": round(fi_contra, 4),
                "reason": contra_reason,
                "nli_model_available": nli_model_available,
                "heuristic_advisory": not nli_model_available,
            }
        except Exception as exc:
            eval_errored = True
            nli_model_available = False
            fallback_reason = f"ai-evaluation unavailable: {exc}"
            reasons.append(f"ai-evaluation unavailable (fail-closed): {exc}")
            details["eval_error"] = str(exc)

        # Combine Future AGI metrics + deterministic code grounding without letting invalid claims pass
        fi_signal = (
            max(fi_faith, 0.5 * fi_ground + 0.5 * fi_consistent)
            if fi_consistent is not None
            else max(fi_faith, fi_ground)
        )
        composite_faith = round(
            0.45 * fi_signal + 0.30 * symbol_ratio + (0.25 if anchor.anchored else 0.0),
            4,
        )
        if missing_symbols:
            composite_faith = min(composite_faith, 0.35)
            reasons.append(f"backticked symbol(s) absent from observed context: {', '.join(missing_symbols[:5])}")

        # contradiction_detection returns 1.0 when NO contradictions are detected and 0.0 when contradicted.
        omission_conflict = ""
        if anchor.anchored and anchor.anchor_side != "old_hunk" and finding.existing_code:
            for m in _OMISSION_CLAIM_RE.finditer(claim_text):
                kw = m.group(1)
                if re.search(rf"\b{re.escape(kw)}\s*=", finding.existing_code):
                    omission_conflict = f"claim asserts missing `{kw}`, which is explicitly assigned in quoted code"
                    break

        turing_rejected = (not eval_errored) and (
            (fi_consistent < 0.35)
            if fi_consistent is not None
            else (effective_engine == "turing" and fi_ground < 0.35)
        )
        local_contra_block = (fi_contra < 0.5) and nli_model_available
        contradiction_detected = local_contra_block or turing_rejected or bool(omission_conflict)

        if not anchor.anchored:
            reasons.append("existing_code is not anchored in target diff/file")
        if not citation_valid:
            reasons.append("missing or invalid [[obs-xxxxxx]] citation")
        if contradiction_detected:
            if omission_conflict:
                reasons.append(omission_conflict)
            elif turing_rejected and fi_contra >= 0.5:
                reasons.append(
                    f"Future AGI Turing flagged factual contradiction/ungrounded claim "
                    f"(grounded={fi_ground:.2f}, consistent={fi_consistent if fi_consistent is not None else fi_ground:.2f})"
                )
            else:
                reasons.append(f"contradiction detected against context (score={fi_contra:.2f})")
        if composite_faith < min_faithfulness:
            reasons.append(f"faithfulness {composite_faith:.2f} < threshold {min_faithfulness:.2f}")

        passed = (
            not eval_errored
            and anchor.anchored
            and citation_valid
            and len(missing_symbols) == 0
            and not contradiction_detected
            and composite_faith >= min_faithfulness
        )
        turing_used = effective_engine == "turing" and fi_consistent is not None
        if eval_errored:
            verification_status = "unavailable"
            check_label = "unverified"
        elif turing_used:
            verification_status = "verified" if passed else "failed"
            check_label = "turing"
        else:
            verification_status = "partially_verified" if passed else "failed"
            check_label = "local fallback"

        if passed and not reasons:
            reasons.append(
                f"grounded at {anchor.resolved_path}:{anchor.start_line}-{anchor.end_line} "
                f"(fi={fi_signal:.2f}, composite={composite_faith:.2f}, status={verification_status})"
            )

        turing_rate_limited = ("rate limit" in fallback_reason.lower()) or ("429" in fallback_reason)
        details["symbol_overlap_ratio"] = round(symbol_ratio, 4)
        details["missing_backticked_symbols"] = missing_symbols
        details["verification_status"] = verification_status
        details["check_label"] = check_label
        details["turing_used"] = turing_used
        details["turing_rate_limited"] = turing_rate_limited
        if fallback_reason:
            details["fallback_reason"] = fallback_reason

        span.set_attribute("eval.engine", effective_engine)
        span.set_attribute("eval.verification_status", verification_status)
        span.set_attribute("eval.check_label", check_label)
        span.set_attribute("eval.turing_used", turing_used)
        span.set_attribute("eval.passed", passed)
        span.set_attribute("eval.faithfulness", round(composite_faith, 4))
        span.set_attribute("eval.fi_raw_faithfulness", round(fi_faith, 4))
        span.set_attribute("eval.groundedness", round(fi_ground, 4))
        span.set_attribute("fi.eval.check_label", check_label)
        span.set_attribute("fi.eval.turing_used", turing_used)
        span.set_attribute("fi.eval.rate_limited", turing_rate_limited)
        span.set_attribute("fi.eval.fallback_reason", fallback_reason[:300])
        span.set_attribute("fi.eval.faithfulness", round(composite_faith, 4))
        span.set_attribute("fi.eval.groundedness", round(fi_ground, 4))

        grounded_score = round(
            max(
                fi_ground,
                composite_faith if (not eval_errored and anchor.anchored and len(missing_symbols) == 0 and not contradiction_detected) else fi_ground,
            ),
            4,
        )
        return EvalVerdict(
            faithfulness_score=round(composite_faith, 4),
            groundedness_score=grounded_score,
            contradiction_score=round(fi_contra, 4),
            citation_valid=citation_valid,
            engine=f"{effective_engine}+llm_judge" if augment else effective_engine,
            passed=passed,
            verification_status=verification_status,
            check_label=check_label,
            turing_used=turing_used,
            fallback_reason=fallback_reason,
            reasons=reasons,
            details=details,
        )
