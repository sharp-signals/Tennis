"""Replay frozen observations offline. No market input or ledger writes.

Run with python -m scripts.audit_contextual_paired_form LEDGER ID [ID ...].
"""
import argparse
import json
from pathlib import Path

from src import fenzobot_contextual_runtime as runtime
from src.contextual_family_replay import _competition_strength


def paired_features(features, credit):
    """Test withholding direct margins when a circuit has no bilateral sample."""
    candidate = dict(features)
    for suffix, challenger in (("main_v7", False), ("challenger_v5", True)):
        if not all(
            any(
                (_competition_strength(game["competition_level"]) == 0) == challenger
                for game in credit[side + "_ledger"]
            )
            for side in ("a", "b")
        ):
            for metric in ("result", "competitiveness"):
                candidate[f"contextual_recent_{metric}_{suffix}"] = None
    return candidate


def replay(record, contract):
    shadow = record["contextual_shadow"]
    if shadow["configuration_fingerprint"] != contract["configuration_fingerprint"]:
        raise ValueError("Different release fingerprint")
    tour = record["tour"]
    model = contract["universes"][tour]
    con = dict(
        model_version=contract["components"]["family_combination"],
        mode="SHADOW_ONLY", market_used=False, production_effect=False,
        promotion_authorized=False, universes={tour: model["combination"]},
    )
    families = shadow["families"]
    features = {
        item["key"]: item["raw_value"]
        for family in families
        for item in (family.get("internal_trace") or {}).get("features", [])
    }
    recent = next(f for f in families if f["key"] == "recent_form")
    credit = recent["context_audit"]["tier_win_credit"]
    rows = [
        # Placeholder required by the matrix transformer, never an outcome.
        dict(target_a_win=False, universe=tour, features=values,
             diagnostics={"surface_context": shadow["surface_context"]})
        for values in (features, paired_features(features, credit))
    ]
    raw = runtime.predict_contextual_combination_v18(rows, universe=tour, contract=con)
    base, candidate = [
        runtime._apply_calibrator(value, model["calibration"]["central_calibrator"])
        for value in raw["probabilities"]
    ]
    if abs(base - shadow["probability_model_a"]) > 0.000001:
        raise ValueError("Could not reproduce frozen probability")
    return dict(observation_id=record["observation_id"], baseline_a=base,
                paired_a=candidate, delta_pp_a=100 * (candidate - base))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("ids", nargs="+")
    args = parser.parse_args()
    wanted = set(args.ids)
    contract = runtime.load_contract()
    with args.ledger.open(encoding="utf-8") as stream:
        results = [replay(row, contract) for line in stream if line.strip()
                   if (row := json.loads(line))["observation_id"] in wanted]
    if len(results) != len(wanted) or {r["observation_id"] for r in results} != wanted:
        raise ValueError("Missing or duplicated observation")
    print(json.dumps(results, allow_nan=False))
