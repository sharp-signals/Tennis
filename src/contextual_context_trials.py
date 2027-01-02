"""Paired pre-match trials. No market input, publication or production override."""

import math

from .contextual_family_combination_v18 import (
    govern_recent_form_signal,
    govern_v18_family_contributions,
    predict_contextual_combination_v18,
)
from .fenzobot_contextual_runtime import _apply_calibrator, _sigmoid


def gradual(raw, governed, tour):
    """Keep the original consensus and the combined secondary budget."""
    a, b = raw["recent_form"], raw["structural_strength"]
    if (min(raw.values()) >= 0 or max(raw.values()) <= 0) and (
        a * b > 0 or (tour == "wta" and a + b != 0)
    ):
        return governed
    budget = abs(a) + abs(b)
    caps = {
        "surface_conditions": max(abs(a), abs(b)) if tour == "wta" else budget / 2,
        "matchup_h2h": budget / 2,
        "serve_return": budget * 0.375,
    }
    terms = {k: max(-v, min(v, raw[k])) for k, v in caps.items()}
    total = sum(map(abs, terms.values()))
    scale = budget / total if total > budget else 1.0
    return {**raw, **{k: v * scale for k, v in terms.items()}}


def mixed_row(row):
    """Shrink unilateral Challenger evidence only when both sides play ATP."""
    audit = row.get("candidate_equation_audit") or {}
    buckets = (audit.get("recent_form_tier_reliable_v5") or {}).get("buckets") or {}
    main = buckets.get("main", {}).get("result", {})
    if not all((main.get(side) or 0) > 0 for side in ("a_sample", "b_sample")):
        return None
    features = dict(row["features"])
    changed = False
    for metric in ("result", "competitiveness"):
        sample = buckets.get("challenger", {}).get(metric) or {}
        a, b = sample.get("a_sample"), sample.get("b_sample")
        key = f"contextual_recent_{metric}_challenger_v5"
        if a is None or b is None or min(a, b) != 0 or features.get(key) is None:
            continue
        if 0 < max(a, b) < 6:
            features[key] *= max(a, b) / 6
            changed = True
    return {**row, "features": features} if changed else None


def compare(row, working, universe_contract, tour, baseline):
    model = universe_contract["combination"]
    hierarchy = model["realized_hierarchy"]
    slope = hierarchy["post_hierarchy_calibration"]["slope"]
    calibrator = universe_contract["calibration"]["central_calibrator"]
    raw = working["pre_hierarchy_family_contributions"]
    current = working["realized_family_contributions"]
    trace = working["realized_hierarchy_audit"]["recent_form_governance"]

    def price(terms):
        p = _apply_calibrator(_sigmoid(slope * sum(terms.values())), calibrator)
        if not math.isfinite(p) or not 0 < p < 1:
            raise ValueError("Invalid trial probability")
        return round(p, 8)

    if abs(price(current) - baseline) > 1e-6:
        raise ValueError("Trial baseline mismatch")
    result = {"baseline": baseline, "gradual": price(gradual(raw, current, tour))}
    if tour != "atp":
        return result
    policy = hierarchy["recent_form_governance"]
    signals = {}
    mixed = mixed_row(row)
    if mixed and trace.get("status") != "UNAVAILABLE":
        value, _ = govern_recent_form_signal(
            mixed, model["runtime_family_models"]["recent_form"],
            result_weight_floor=policy["result_weight_floor"],
            opposing_modifier_cap=policy["opposing_modifier_cap"],
        )
        if value is not None:
            signals["mixed"] = value
    if "unlimited_transfer" in trace:
        start = trace["before_transfer"]
        delta = trace["unlimited_transfer"]
        # Midpoint between the approved caps and removing both restrictions.
        limit = (1 + policy["opposing_modifier_cap"]) / 2 * abs(start)
        bounded = max(-limit, min(limit, delta)) if start * delta < 0 else delta
        signals["intermediate"] = start + max(-0.20, min(0.20, bounded))
        signals["unlimited"] = start + delta
    for name, value in signals.items():
        terms = {**raw, "recent_form": model["family_coefficients"]["recent_form"] * value}
        adjusted, _ = govern_v18_family_contributions(
            terms, unanimous_policy=hierarchy["unanimous_policy"],
        )
        result[name] = price(adjusted)
    return result


def pre_match_trial(row, contract, tour, baseline):
    universe = contract["universes"][tour]
    comparison = {
        "model_version": contract["components"]["family_combination"],
        "mode": "SHADOW_ONLY", "market_used": False, "production_effect": False,
        "promotion_authorized": False, "universes": {tour: universe["combination"]},
    }
    working = predict_contextual_combination_v18(
        [dict(row)], universe=tour, contract=comparison,
    )["rows"][0]
    return compare(row, working, universe, tour, baseline)
