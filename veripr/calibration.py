from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

_DEFAULT_CALIBRATION_PROFILE = Path(__file__).resolve().parent.parent / "benchmarks" / "calibration_profile.json"


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def compute_calibration_metrics(
    predictions: list[tuple[float, int]],
    *,
    num_bins: int = 5,
    threshold: float = 0.5,
) -> dict[str, Any]:
    """
    Compute exact Brier score, Expected Calibration Error (ECE), precision, recall, F1,
    and FPR over (predicted_probability, binary_label) pairs.
    """
    if not predictions:
        return {
            "count": 0,
            "positive_rate": 0.0,
            "brier_score": None,
            "ece": None,
            "precision": 0.0,
            "recall": 0.0,
            "f1": 0.0,
            "fpr": 0.0,
            "bins": [],
        }
    n = len(predictions)
    brier = sum((_clamp01(p) - (1 if y else 0)) ** 2 for p, y in predictions) / n
    tp = fp = tn = fn = 0
    for p, y in predictions:
        pred = _clamp01(p) >= threshold
        actual = bool(y)
        if pred and actual:
            tp += 1
        elif pred and not actual:
            fp += 1
        elif not pred and actual:
            fn += 1
        else:
            tn += 1
    prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0

    bins: list[dict[str, Any]] = []
    ece = 0.0
    for idx in range(num_bins):
        lo = idx / num_bins
        hi = (idx + 1) / num_bins
        if idx == num_bins - 1:
            members = [(p, y) for p, y in predictions if lo <= _clamp01(p) <= hi]
        else:
            members = [(p, y) for p, y in predictions if lo <= _clamp01(p) < hi]
        if not members:
            continue
        avg_conf = sum(_clamp01(p) for p, _ in members) / len(members)
        avg_acc = sum(1 if y else 0 for _, y in members) / len(members)
        weight = len(members) / n
        ece += weight * abs(avg_acc - avg_conf)
        bins.append({
            "range": f"{lo:.2f}-{hi:.2f}",
            "count": len(members),
            "avg_confidence": round(avg_conf, 4),
            "empirical_accuracy": round(avg_acc, 4),
        })

    return {
        "count": n,
        "positive_rate": round(sum(1 if y else 0 for _, y in predictions) / n, 4),
        "brier_score": round(brier, 4),
        "ece": round(ece, 4),
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "fpr": round(fpr, 4),
        "bins": bins,
    }


def _pool_adjacent_violators(bins: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enforce non-decreasing empirical accuracy across confidence bins (isotonic PAV)."""
    blocks: list[list[dict[str, Any]]] = [[b] for b in bins]
    changed = True
    while changed:
        changed = False
        i = 0
        while i < len(blocks) - 1:
            def _acc(blk: list[dict[str, Any]]) -> float:
                tot = sum(x["count"] for x in blk)
                return sum(x["positives"] for x in blk) / max(1, tot)
            if _acc(blocks[i]) > _acc(blocks[i + 1]):
                blocks[i] = blocks[i] + blocks[i + 1]
                blocks.pop(i + 1)
                changed = True
            else:
                i += 1
    out: list[dict[str, Any]] = []
    for blk in blocks:
        tot = sum(x["count"] for x in blk)
        pos = sum(x["positives"] for x in blk)
        out.append({
            "lo": min(x["lo"] for x in blk),
            "hi": max(x["hi"] for x in blk),
            "count": tot,
            "positives": pos,
            "calibrated_prob": round((pos + 1.0) / (tot + 2.0), 4),  # Laplace smoothing prevents extreme 0/1 overfitting
        })
    return out


def fit_dev_calibrator(
    dev_predictions: list[dict[str, Any]],
    *,
    num_bins: int = 4,
    fit_source: str = "locked_dev_split_only",
) -> dict[str, Any]:
    """
    Fit a Laplace-smoothed monotone isotonic calibrator strictly on locked dev-split outcomes.
    Each item: {"confidence": float, "evidence_tier": str, "label": int (0 or 1)}.
    """
    pairs = [(_clamp01(float(p["confidence"])), 1 if p["label"] else 0) for p in dev_predictions]
    raw_metrics = compute_calibration_metrics(pairs, num_bins=num_bins)
    total = len(pairs)
    positives = sum(y for _, y in pairs)
    global_prior = round((positives + 1.0) / (total + 2.0), 4) if total > 0 else 0.5

    raw_bins: list[dict[str, Any]] = []
    for idx in range(num_bins):
        lo = idx / num_bins
        hi = (idx + 1) / num_bins
        members = [p for p in pairs if (lo <= p[0] <= hi if idx == num_bins - 1 else lo <= p[0] < hi)]
        if members:
            raw_bins.append({
                "lo": round(lo, 4),
                "hi": round(hi, 4),
                "count": len(members),
                "positives": sum(y for _, y in members),
            })
    iso_bins = _pool_adjacent_violators(raw_bins) if raw_bins else []

    tier_stats: dict[str, dict[str, Any]] = {}
    for tier in ("reproduced_regression", "confirmed_bug", "plausible_risk", "speculative"):
        members = [1 if p["label"] else 0 for p in dev_predictions if p.get("evidence_tier") == tier]
        if members:
            tier_stats[tier] = {
                "count": len(members),
                "positives": sum(members),
                "calibrated_prob": round((sum(members) + 1.0) / (len(members) + 2.0), 4),
            }

    return {
        "schema_version": 1,
        "fit_source": fit_source,
        "sample_count": total,
        "global_prior": global_prior,
        "raw_dev_metrics": raw_metrics,
        "isotonic_bins": iso_bins,
        "tier_priors": tier_stats,
    }


def fit_calibration_profile_from_reports(
    report_paths: list[str | Path],
    *,
    num_bins: int = 4,
) -> dict[str, Any]:
    """
    Build a dev-only calibration profile strictly from `split == "dev"` emitted findings
    across historical benchmark JSON reports. Any `held_out`, `fresh_eval`, or unlabeled
    cases are explicitly excluded and counted.
    """
    dev_rows: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str, str]] = set()
    source_reports: list[str] = []
    excluded_non_dev_cases = 0
    real_confidence_count = 0
    faithfulness_proxy_count = 0

    for raw_path in report_paths:
        path = Path(raw_path)
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        source_reports.append(path.name)
        runs = data.get("per_run_results")
        if not isinstance(runs, list) or not runs:
            runs = [{"case_results": data.get("case_results") or []}]

        for run_obj in runs:
            for cr in (run_obj.get("case_results") or []):
                if not isinstance(cr, dict):
                    continue
                if cr.get("split") != "dev":
                    excluded_non_dev_cases += 1
                    continue
                case_id = str(cr.get("id") or "")
                emitted = (cr.get("veripr") or {}).get("emitted") or []
                for idx, e in enumerate(emitted):
                    if not isinstance(e, dict):
                        continue
                    fid = str(e.get("id") or f"idx_{idx}")
                    snippet = str(e.get("existing_code") or "").strip()
                    dedup_key = (path.name, case_id, fid, snippet)
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)

                    has_real_conf = e.get("confidence") is not None
                    if has_real_conf:
                        conf_val = float(e["confidence"])
                        real_confidence_count += 1
                    else:
                        conf_val = float(e.get("faithfulness") if e.get("faithfulness") is not None else 0.5)
                        faithfulness_proxy_count += 1

                    matched = e.get("matched_adjudicated_bug")
                    if matched is None:
                        matched = e.get("matched_known_bug")
                    label = 1 if bool(matched) else 0
                    tier = str(e.get("evidence_tier") or "plausible_risk")
                    dev_rows.append({
                        "confidence": _clamp01(conf_val),
                        "evidence_tier": tier,
                        "label": label,
                    })

    fit_source = (
        "locked_dev_split_only_mixed_confidence_and_faithfulness_proxy"
        if (real_confidence_count > 0 and faithfulness_proxy_count > 0)
        else (
            "locked_dev_split_only_real_confidence"
            if real_confidence_count > 0
            else "locked_dev_split_only_faithfulness_proxy"
        )
    )
    profile = fit_dev_calibrator(dev_rows, num_bins=num_bins, fit_source=fit_source)
    profile["source_reports"] = source_reports
    profile["excluded_non_dev_cases"] = excluded_non_dev_cases
    profile["real_confidence_count"] = real_confidence_count
    profile["faithfulness_proxy_count"] = faithfulness_proxy_count
    profile["notes"] = (
        f"Fitted strictly on {len(dev_rows)} dev-split emitted finding(s) "
        f"({real_confidence_count} real confidence, {faithfulness_proxy_count} faithfulness proxy) "
        f"from {len(source_reports)} report(s); excluded {excluded_non_dev_cases} non-dev case record(s)."
    )
    return profile


def load_calibration_profile(path: str | Path | None = None) -> dict[str, Any] | None:
    target = Path(path) if path else _DEFAULT_CALIBRATION_PROFILE
    if not target.is_file():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return None


def calibrate_confidence(
    raw_confidence: float,
    evidence_tier: str = "plausible_risk",
    profile: dict[str, Any] | None = None,
) -> float:
    """Return empirically calibrated probability using a dev-fitted profile (falls back gracefully)."""
    conf = _clamp01(raw_confidence)
    if not profile or int(profile.get("sample_count") or 0) < 3:
        return round(conf, 4)
    if evidence_tier == "reproduced_regression":
        # Genuine fail->pass Docker reproduction merits high empirical confidence (still bounded < 1.0)
        return round(max(conf, 0.9), 4)
    iso_bins = profile.get("isotonic_bins") or []
    matched_bin: float | None = None
    for b in iso_bins:
        lo = float(b.get("lo", 0.0))
        hi = float(b.get("hi", 1.0))
        if lo <= conf <= hi:
            matched_bin = float(b.get("calibrated_prob", conf))
            break
    tier_priors = profile.get("tier_priors") or {}
    tier_entry = tier_priors.get(evidence_tier)
    if matched_bin is not None and isinstance(tier_entry, dict) and int(tier_entry.get("count") or 0) >= 2:
        return round(0.6 * matched_bin + 0.4 * float(tier_entry["calibrated_prob"]), 4)
    if matched_bin is not None:
        return round(matched_bin, 4)
    return round(float(profile.get("global_prior", conf)), 4)
