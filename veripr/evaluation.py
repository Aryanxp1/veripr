from __future__ import annotations

import os
import re
import warnings
from typing import Any

from .models import AnchorResult, DiffFile, EvalVerdict, Finding
from .telemetry import trace_span

_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b")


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
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        from fi.evals import evaluate

        eval_kwargs: dict[str, Any] = {"engine": engine}
        if augment and model and engine == "local":
            eval_kwargs["augment"] = True
            eval_kwargs["model"] = model
        elif engine == "turing" and model:
            eval_kwargs["model"] = model
        res = evaluate(eval_name, **eval_kwargs, **kwargs)
        if getattr(res, "status", "completed") == "failed" and engine != "local":
            # Graceful fallback to local metric if Turing cloud template or request fails
            fallback = evaluate(eval_name, engine="local", **kwargs)
            score = float(fallback.score) if fallback.score is not None else 0.0
            passed = bool(fallback.passed) if fallback.passed is not None else score >= 0.5
            return score, passed, f"fallback(local) after cloud failure ({res.error}): {fallback.reason or ''}", "local"
        score = float(res.score) if res.score is not None else 0.0
        passed = bool(res.passed) if res.passed is not None else score >= 0.5
        return score, passed, str(res.reason or ""), engine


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
        query_text = f"Review {finding.path} against team rule {finding.rule_matched}"

        reasons: list[str] = []
        details: dict[str, Any] = {}

        # Run Future AGI ai-evaluation metrics:
        # - Local metric 'faithfulness' + 'contradiction_detection' always run reliably
        # - 'groundedness' routes to Turing cloud template ('groundedness') when FI keys are set, else local
        fi_faith = 0.0
        fi_ground = 0.0
        fi_contra = 1.0
        effective_engine = engine
        try:
            fi_faith, _, faith_reason, _ = _run_fi_metric(
                "faithfulness",
                engine="local",
                model=eval_model,
                augment=augment,
                output=claim_text,
                context=context_text,
            )
            fi_ground, _, ground_reason, effective_engine = _run_fi_metric(
                "groundedness",
                engine=engine,
                model=eval_model,
                augment=augment,
                input=query_text,
                output=claim_text,
                context=context_text,
            )
            if engine == "turing":
                fi_consistent, _, consist_reason, _ = _run_fi_metric(
                    "is_factually_consistent",
                    engine="turing",
                    model=eval_model,
                    augment=False,
                    output=claim_text,
                    context=context_text,
                )
                details["fi_turing_consistent"] = {"score": round(fi_consistent, 4), "reason": consist_reason}
            fi_contra, _, contra_reason, _ = _run_fi_metric(
                "contradiction_detection",
                engine="local",
                model=None,
                augment=False,
                output=claim_text,
                context=context_text,
            )
            details["fi_faithfulness"] = {"score": round(fi_faith, 4), "reason": faith_reason}
            details["fi_groundedness"] = {"score": round(fi_ground, 4), "reason": ground_reason}
            details["fi_contradiction"] = {"score": round(fi_contra, 4), "reason": contra_reason}
        except Exception as exc:
            reasons.append(f"ai-evaluation error: {exc}")
            details["eval_error"] = str(exc)

        # Deterministic code-symbol overlap check (compensates for prose-only NLI heuristics on code identifiers)
        claim_ids = _extract_code_identifiers(claim_text)
        ctx_ids = _extract_code_identifiers(context_text)
        # Check backticked code identifiers specifically
        backticked = set(re.findall(r"`([A-Za-z_][A-Za-z0-9_.]*)`", finding.content + " " + finding.title))
        missing_symbols = sorted(
            sym
            for sym in backticked
            if sym.split(".")[0] not in ctx_ids and sym not in context_text
        )
        symbol_ratio = (
            len(claim_ids & ctx_ids) / len(claim_ids) if claim_ids else 1.0
        )

        # Composite score combining Future AGI faithfulness/groundedness + verified anchor + symbol grounding
        composite_faith = max(fi_faith, 0.55 * symbol_ratio + (0.45 if anchor.anchored else 0.0))
        if missing_symbols:
            composite_faith = min(composite_faith, 0.35)
            reasons.append(f"backticked symbol(s) absent from observed context: {', '.join(missing_symbols[:5])}")

        # contradiction_detection returns 1.0 when NO contradictions are detected and 0.0 when contradicted.
        contradiction_detected = fi_contra < 0.5

        if not anchor.anchored:
            reasons.append("existing_code is not anchored in target diff/file")
        if not citation_valid:
            reasons.append("missing or invalid [[obs-xxxxxx]] citation")
        if contradiction_detected:
            reasons.append(f"contradiction detected against context (score={fi_contra:.2f})")
        if composite_faith < min_faithfulness:
            reasons.append(f"faithfulness {composite_faith:.2f} < threshold {min_faithfulness:.2f}")

        passed = (
            anchor.anchored
            and citation_valid
            and len(missing_symbols) == 0
            and not contradiction_detected
            and composite_faith >= min_faithfulness
        )
        if passed and not reasons:
            reasons.append(
                f"grounded at {anchor.resolved_path}:{anchor.start_line}-{anchor.end_line} "
                f"(fi_faith={fi_faith:.2f}, composite={composite_faith:.2f})"
            )

        details["symbol_overlap_ratio"] = round(symbol_ratio, 4)
        details["missing_backticked_symbols"] = missing_symbols

        span.set_attribute("eval.engine", effective_engine)
        span.set_attribute("eval.passed", passed)
        span.set_attribute("eval.faithfulness", round(composite_faith, 4))
        span.set_attribute("eval.fi_raw_faithfulness", round(fi_faith, 4))
        span.set_attribute("eval.groundedness", round(fi_ground, 4))

        return EvalVerdict(
            faithfulness_score=round(composite_faith, 4),
            groundedness_score=round(max(fi_ground, composite_faith if anchor.anchored else 0.0), 4),
            contradiction_score=round(fi_contra, 4),
            citation_valid=citation_valid,
            engine=f"{effective_engine}+llm_judge" if augment else effective_engine,
            passed=passed,
            reasons=reasons,
            details=details,
        )
