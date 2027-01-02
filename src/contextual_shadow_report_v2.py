"""Isolated report view-model and HTML renderer for contextual SHADOW v2."""

from __future__ import annotations

import base64
from datetime import datetime
from functools import lru_cache
import html
import json
import math
from pathlib import Path
from typing import Any, Mapping

from .contextual_shadow_handicap_v2 import build_market_review
from .contextual_shadow_moneyline_v1 import select_moneyline_history


CONTRACT_PATH = Path("data/models/contextual-shadow-report-v2.json")
PLAYER_IMAGES_PATH = Path("data/player_images.json")
MODEL_VERSION = "contextual-family-shadow-v2"


def load_report_contract(
    path: Path = CONTRACT_PATH,
    *,
    expected_model_version: str = MODEL_VERSION,
    expected_contract_version: str = "contextual-shadow-report-v2.2",
) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    rules = value.get("rules") or {}
    if (
        value.get("contract_version") != expected_contract_version
        or value.get("model_version") != expected_model_version
        or value.get("mode") != "SHADOW_PREVIEW_ONLY"
        or rules.get("market_must_not_enter_model_probability") is not True
        or rules.get("handicap_evidence_must_be_frozen_with_prediction") is not True
        or rules.get("handicap_requires_own_line_probability") is not True
        or rules.get("moneyline_evidence_must_be_frozen_with_prediction") is not True
        or rules.get("main_family_impact_must_use_probability_points") is not True
        or rules.get("technical_logits_must_remain_collapsed") is not True
        or rules.get("dependency_must_be_graded_not_binary") is not True
        or rules.get("market_divergence_is_diagnostic_only") is not True
        or rules.get("player_header_must_show_frozen_odds_when_available") is not True
        or (
            expected_contract_version in {
                "fenzobot-contextual-2026-11-report.5",
                "fenzobot-contextual-2026-11-report.6",
                "fenzobot-contextual-2026-11-report.7",
                "fenzobot-contextual-2026-11-report.8",
                "fenzobot-contextual-2026-11-report.9",
                "fenzobot-contextual-2026-11-report.10",
                "fenzobot-contextual-2026-11-report.11",
                "fenzobot-contextual-2026-11-report.12",
                "fenzobot-contextual-2026-11-report.13",
            }
            and (
                rules.get("latest_market_snapshot_must_be_used_for_display") is not True
                or rules.get("first_market_snapshot_must_be_used_for_evaluation") is not True
                or (
                    expected_contract_version not in {
                        "fenzobot-contextual-2026-11-report.7",
                        "fenzobot-contextual-2026-11-report.8",
                        "fenzobot-contextual-2026-11-report.9",
                        "fenzobot-contextual-2026-11-report.10",
                        "fenzobot-contextual-2026-11-report.11",
                        "fenzobot-contextual-2026-11-report.12",
                        "fenzobot-contextual-2026-11-report.13",
                    }
                    and rules.get("four_handicap_reference_lines_must_be_highlighted") is not True
                )
                or (
                    expected_contract_version in {
                        "fenzobot-contextual-2026-11-report.7",
                        "fenzobot-contextual-2026-11-report.8",
                        "fenzobot-contextual-2026-11-report.9",
                        "fenzobot-contextual-2026-11-report.10",
                        "fenzobot-contextual-2026-11-report.11",
                        "fenzobot-contextual-2026-11-report.12",
                        "fenzobot-contextual-2026-11-report.13",
                    }
                    and rules.get("five_handicap_reference_lines_must_be_consecutive") is not True
                )
            )
        )
        or (
            expected_contract_version in {
                "fenzobot-contextual-2026-11-report.6",
                "fenzobot-contextual-2026-11-report.7",
                "fenzobot-contextual-2026-11-report.8",
                "fenzobot-contextual-2026-11-report.9",
                "fenzobot-contextual-2026-11-report.10",
                "fenzobot-contextual-2026-11-report.11",
                "fenzobot-contextual-2026-11-report.12",
                "fenzobot-contextual-2026-11-report.13",
            }
            and (
                rules.get("handicap_references_must_follow_model_side") is not True
                or rules.get("public_family_details_must_use_human_labels") is not True
                or rules.get("public_report_must_hide_internal_identifiers") is not True
                or (
                    expected_contract_version in {
                        "fenzobot-contextual-2026-11-report.8",
                        "fenzobot-contextual-2026-11-report.9",
                        "fenzobot-contextual-2026-11-report.10",
                        "fenzobot-contextual-2026-11-report.11",
                        "fenzobot-contextual-2026-11-report.12",
                        "fenzobot-contextual-2026-11-report.13",
                    }
                    and rules.get("family_detail_must_offer_xray_toggle") is not True
                )
                or (
                    expected_contract_version in {
                        "fenzobot-contextual-2026-11-report.9",
                        "fenzobot-contextual-2026-11-report.10",
                        "fenzobot-contextual-2026-11-report.11",
                        "fenzobot-contextual-2026-11-report.12",
                        "fenzobot-contextual-2026-11-report.13",
                    }
                    and rules.get("h2h_family_must_show_factual_match_history") is not True
                )
                or (
                    expected_contract_version in {
                        "fenzobot-contextual-2026-11-report.10",
                        "fenzobot-contextual-2026-11-report.11",
                        "fenzobot-contextual-2026-11-report.12",
                        "fenzobot-contextual-2026-11-report.13",
                    }
                    and rules.get("h2h_facts_must_join_without_prediction_rewrite") is not True
                )
                or (
                    expected_contract_version in {
                        "fenzobot-contextual-2026-11-report.11",
                        "fenzobot-contextual-2026-11-report.12",
                        "fenzobot-contextual-2026-11-report.13",
                    }
                    and (
                        rules.get("markets_require_conservative_positive_edge") is not True
                        or rules.get("balanced_sensitive_must_suppress_markets") is not True
                    )
                )
                or (
                    expected_contract_version in {
                        "fenzobot-contextual-2026-11-report.12",
                        "fenzobot-contextual-2026-11-report.13",
                    }
                    and rules.get("family_detail_must_show_statistical_baseline")
                    is not True
                )
                or (
                    expected_contract_version == "fenzobot-contextual-2026-11-report.13"
                    and (
                        rules.get("contrarian_header_must_not_claim_value") is not True
                        or rules.get("complete_family_label_must_disclose_internal_gaps") is not True
                        or rules.get("finals_group_stage_must_be_resolved") is not True
                    )
                )
            )
        )
        or rules.get("no_betting_recommendation") is not True
        or rules.get("no_automatic_publication") is not True
    ):
        raise ValueError("invalid contextual SHADOW report contract")
    return value


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _display_name(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text.title() if text else "Jogador N/D"


@lru_cache(maxsize=1)
def _player_images() -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        rows = json.loads(PLAYER_IMAGES_PATH.read_text(encoding="utf-8"))["players"]
    except (OSError, ValueError, KeyError, TypeError):
        rows = {}
    by_name = {
        " ".join(str(item.get("name") or "").casefold().split()): item
        for item in rows.values() if isinstance(item, Mapping)
    }
    return rows, by_name


def _player_image_url(tour: Any, player_id: Any, name: Any) -> str | None:
    rows, by_name = _player_images()
    item = rows.get(f"{str(tour).casefold()}:{player_id}")
    if not isinstance(item, Mapping):
        item = by_name.get(" ".join(str(name or "").casefold().split()))
    path = str((item or {}).get("path") or "")
    marker = "assets/players/"
    if marker not in path:
        return None
    filename = path.split(marker, 1)[1]
    local = Path("docs/assets/players") / filename
    try:
        encoded = base64.b64encode(local.read_bytes()).decode("ascii")
    except OSError:
        return f"https://sharp-signals.github.io/Tennis/assets/players/{filename}"
    mime = "image/png" if local.suffix.casefold() == ".png" else "image/jpeg"
    return f"data:{mime};base64,{encoded}"


MARKET_REVIEW_GAP_PP = 10.0


def _recent_circuit(game: Mapping[str, Any]) -> str:
    level = str(game.get("competition_level") or "").lower()
    if "challenger" in level or level == "c":
        return "challenger"
    if level != "d" and (_number(game.get("category_points")) or 0) >= 250:
        return "main"
    return "other"


def _primary_comparison_available(families: list[dict[str, Any]]) -> bool:
    primary = {row["key"]: row for row in families}
    for key in ("recent_form", "structural_strength"):
        if primary.get(key, {}).get("data_state") != "OBSERVED":
            return False
    credit = primary["recent_form"]["context_audit"].get("tier_win_credit") or {}
    return all(
        any(
            _recent_circuit(game) == "main"
            for game in credit.get(f"{side}_ledger") or []
        )
        for side in ("a", "b")
    )


def _market_plausibility(
    *, model_probability_a: float, market_probability_a: float | None,
    interval_a: list[float], primary_comparable: bool = False,
) -> dict[str, Any]:
    """Audit market disagreement after prediction without changing pricing."""
    if market_probability_a is None:
        return {"status": "UNAVAILABLE", "requires_manual_review": False}
    lower, upper = interval_a
    if lower <= market_probability_a <= upper:
        return {
            "status": "WITHIN_MODEL_INTERVAL",
            "requires_manual_review": False,
            "distance_pp": 0.0,
        }
    distance = lower - market_probability_a if market_probability_a < lower else market_probability_a - upper
    market_side = "b" if market_probability_a < lower else "a"
    market_probability = (
        1.0 - market_probability_a if market_side == "b"
        else market_probability_a
    )
    model_probability = (
        1.0 - model_probability_a if market_side == "b"
        else model_probability_a
    )
    # Positive conservative EV at a bookmaker with margin already implies
    # the no-vig market lies outside the interval. Use a separate safety gate.
    gap_pp = 100.0 * abs(market_probability - model_probability)
    large_gap = round(gap_pp, 9) >= MARKET_REVIEW_GAP_PP
    return {
        "status": "OUTSIDE_MODEL_INTERVAL",
        "requires_manual_review": not primary_comparable or large_gap,
        "large_gap": large_gap,
        "primary_comparable": primary_comparable,
        "review_gap_pp": MARKET_REVIEW_GAP_PP,
        "market_side": market_side,
        "market_probability_pct": round(100.0 * market_probability, 2),
        "model_probability_pct": round(100.0 * model_probability, 2),
        "total_difference_pp": round(
            100.0 * abs(market_probability - model_probability), 2
        ),
        "interval_excess_pp": round(100.0 * distance, 2),
        # Compatibilidade com consumidores anteriores: este valor mede apenas
        # o excesso para lá do intervalo, não a divergência total.
        "distance_pp": round(100.0 * distance, 2),
        "rule": "OUTSIDE_INTERVAL_AND_LARGE_GAP_OR_WEAK_PRIMARY_EVIDENCE",
    }


def _display_time(value: Any) -> str:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return "Data N/D"
    return parsed.strftime("%d/%m/%Y · %H:%M UTC")


def _fair_odd(value: Mapping[str, Any] | None) -> dict[str, float | None]:
    source = value or {}
    return {
        "central": _number(source.get("central")),
        "lower": _number(source.get("lower_odd")),
        "upper": _number(source.get("upper_odd")),
    }


def _state_label(value: Any) -> str:
    return {
        "OBSERVED": "Observado",
        "OBSERVED_NONE": "Consultado · sem ocorrências",
        "INSUFFICIENT_SAMPLE": "Amostra insuficiente",
        "UNAVAILABLE": "Dados indisponíveis",
        "DIAGNOSTIC_ONLY": "Apenas diagnóstico",
        "NOT_APPLICABLE": "Não aplicável",
    }.get(str(value or "").upper(), str(value or "N/D"))


def _coverage_grade_label(value: Any) -> str:
    return {
        "SOLID": "Evidência sólida",
        "PARTIAL": "Evidência parcial",
        "OBSERVED_NEUTRAL": "Consultado · sem ocorrência",
        "UNAVAILABLE": "Indisponível",
    }.get(str(value or "").upper(), "Indisponível")


def _impact_label(value: Any) -> str:
    return {
        "MINIMAL": "residual", "VERY_SLIGHT": "muito ligeiro",
        "SLIGHT": "ligeiro", "MODERATE": "moderado",
        "STRONG": "forte", "DECISIVE": "muito forte",
    }.get(str(value or "").upper(), "neutro")


def _quality_label(value: Any) -> str:
    return {
        "PRIMARY_READY_COMPLETE": "5/5 famílias calculadas · podem existir lacunas internas",
        "PRIMARY_READY_SECONDARY_GAPS": "Principais prontas · lacunas secundárias",
        "PRIMARY_DEGRADED": "Família principal em falta",
    }.get(str(value or ""), str(value or "Qualidade N/D"))


def _surface_label(value: Any) -> str:
    key = str(value or "").strip().casefold()
    return {
        "i.hard": "Rápido indoor",
        "hard_indoor": "Rápido indoor",
        "hard_outdoor": "Rápido outdoor",
        "clay": "Terra batida",
        "grass": "Relva",
        "carpet": "Carpete",
    }.get(key, str(value or "Contexto N/D").replace("_", " ").title())


def _round_stage_label(value: Any) -> str:
    return {
        "QUALIFYING": "Qualificação",
        "EARLY_ROUNDS": "Primeiras rondas",
        "LATE_STAGES": "Fases finais",
        "ROUND_UNRESOLVED": "Ronda N/D",
    }.get(str(value or ""), str(value or "Ronda N/D"))


def _competition_round_label(competition: Mapping[str, Any]) -> str:
    """Translate special provider stages without changing model buckets."""
    stage = _round_stage_label(competition.get("round_stage"))
    if stage != "Ronda N/D":
        return stage
    tier = str(competition.get("tier") or "").strip().casefold()
    tournament = str(competition.get("tournament_name") or "").casefold()
    try:
        round_id = int(competition.get("round_id"))
    except (TypeError, ValueError):
        round_id = None
    if round_id == 8 and (
        tier in {"championships", "finals"} or "finals" in tournament
    ):
        return "Fase de grupos · inferida pelo torneio"
    return stage


def _status_label(value: Any) -> str:
    return {
        "READY_FOR_PROSPECTIVE_SHADOW": "Pronto para validação prospetiva",
        "NOT_OPERATIONALLY_READY": "Ainda não pronto para utilização operacional",
    }.get(str(value or ""), str(value or "Estado N/D"))


def _market_is_valid(
    observation: Mapping[str, Any], market: Mapping[str, Any] | None,
    *, expected_model_version: str = MODEL_VERSION,
) -> bool:
    if not isinstance(market, Mapping):
        return False
    return (
        market.get("observation_id") == observation.get("observation_id")
        and market.get("model_version") == expected_model_version
        and market.get("first_valid_quote_frozen") is True
        and market.get("production_effect") is False
    )


def _player_market(
    *, probability: float, interval_lower: float, odd: float | None,
    market_probability: float | None,
) -> dict[str, float | None]:
    if odd is None or market_probability is None:
        return {
            "odd": None,
            "probability": None,
            "probability_edge_pp": None,
            "expected_value_pct": None,
            "conservative_expected_value_pct": None,
        }
    return {
        "odd": odd,
        "probability": market_probability,
        "probability_edge_pp": 100.0 * (probability - market_probability),
        "expected_value_pct": 100.0 * (probability * odd - 1.0),
        "conservative_expected_value_pct": 100.0 * (
            interval_lower * odd - 1.0
        ),
    }


def build_report_view_model(
    observation: Mapping[str, Any],
    market: Mapping[str, Any] | None = None,
    outcome: Mapping[str, Any] | None = None,
    handicap_evidence: Mapping[str, Any] | None = None,
    moneyline_evidence: Mapping[str, Any] | None = None,
    h2h_evidence: Mapping[str, Any] | None = None,
    *,
    contract: Mapping[str, Any] | None = None,
    expected_model_version: str = MODEL_VERSION,
) -> dict[str, Any]:
    """Join frozen ledgers without changing or recalculating the prediction."""
    contract = dict(contract or load_report_contract())
    shadow = observation.get("contextual_shadow") or {}
    if (
        (
            shadow.get("model_version") or shadow.get("global_release_id")
        ) != expected_model_version
        or shadow.get("market_used") is not False
        or shadow.get("production_effect") is not False
        or observation.get("paper_eligible") is not False
        or observation.get("green_eligible") is not False
    ):
        raise ValueError("contextual SHADOW report isolation violated")
    probability_a = float(shadow["probability_model_a"])
    probability_b = float(shadow["probability_model_b"])
    fair_odd_a = _fair_odd(shadow.get("fair_odd_model_a"))
    fair_odd_b = _fair_odd(shadow.get("fair_odd_model_b"))
    interval_a = list(map(float, shadow["probability_interval_90_model_a"]))
    interval_b = [1.0 - interval_a[1], 1.0 - interval_a[0]]
    stress_interval_a = list(map(
        float,
        shadow.get("probability_stress_interval_model_a") or interval_a,
    ))
    stress_interval_b = [
        1.0 - stress_interval_a[1], 1.0 - stress_interval_a[0],
    ]
    stress_fair_odd_a = _fair_odd(
        shadow.get("fair_odd_stress_model_a") or shadow.get("fair_odd_model_a")
    )
    stress_fair_odd_b = _fair_odd(
        shadow.get("fair_odd_stress_model_b") or shadow.get("fair_odd_model_b")
    )
    valid_market = _market_is_valid(
        observation, market,
        expected_model_version=expected_model_version,
    )
    market = market if valid_market else None
    odds = (market or {}).get("odds") or {}
    market_probabilities = (market or {}).get("market_probability_devig") or {}
    player_a = (observation.get("players") or {}).get("a") or {}
    player_b = (observation.get("players") or {}).get("b") or {}
    competition = observation.get("competition") or {}
    valid_handicap_evidence = bool(
        isinstance(handicap_evidence, Mapping)
        and handicap_evidence.get("observation_id")
        == observation.get("observation_id")
        and handicap_evidence.get("model_version") == expected_model_version
        and handicap_evidence.get("configuration_fingerprint")
        == shadow.get("configuration_fingerprint")
        and handicap_evidence.get("production_effect") is False
    )
    valid_moneyline_evidence = bool(
        isinstance(moneyline_evidence, Mapping)
        and moneyline_evidence.get("observation_id")
        == observation.get("observation_id")
        and moneyline_evidence.get("model_version") == expected_model_version
        and moneyline_evidence.get("configuration_fingerprint")
        == shadow.get("configuration_fingerprint")
        and moneyline_evidence.get("production_effect") is False
    )
    valid_h2h_evidence = bool(
        isinstance(h2h_evidence, Mapping)
        and h2h_evidence.get("observation_id")
        == observation.get("observation_id")
        and h2h_evidence.get("model_version") == expected_model_version
        and h2h_evidence.get("configuration_fingerprint")
        == shadow.get("configuration_fingerprint")
        and h2h_evidence.get("production_effect") is False
    )

    family_rows = []
    absolute_total = sum(
        abs(float(item.get("impact_pp_model_a") or 0.0))
        for item in shadow.get("families") or []
    )
    for family in shadow.get("families") or []:
        contribution = float(family.get("impact_pp_model_a") or 0.0)
        if contribution > 1e-9:
            direction = "a"
        elif contribution < -1e-9:
            direction = "b"
        else:
            direction = "neutral"
        context_audit = dict(family.get("context_audit") or {})
        if family.get("key") == "matchup_h2h" and valid_h2h_evidence:
            context_audit = dict(h2h_evidence.get("h2h_evidence") or {})
        family_rows.append({
            "key": family.get("key"),
            "label": family.get("label") or family.get("key"),
            "data_state": family.get("data_state"),
            "data_state_label": _state_label(family.get("data_state")),
            "coverage_grade": family.get("coverage_grade") or "UNAVAILABLE",
            "coverage_grade_label": _coverage_grade_label(
                family.get("coverage_grade")
            ),
            "probability_a": _number(family.get("probability_model_a")),
            "impact_pp_model_a": contribution,
            "impact_intensity": family.get("impact_intensity") or "NEUTRAL",
            "impact_intensity_label": _impact_label(
                family.get("impact_intensity")
            ),
            "evidence_intensity": family.get("evidence_intensity"),
            "evidence_intensity_label": _impact_label(
                family.get("evidence_intensity")
            ) if family.get("evidence_intensity") else None,
            "direction": direction,
            "direction_name": (
                _display_name(player_a.get("name")) if direction == "a"
                else _display_name(player_b.get("name")) if direction == "b"
                else "Sem vantagem material"
            ),
            "relative_contribution_pct": (
                100.0 * abs(contribution) / absolute_total
                if absolute_total > 0.0 else 0.0
            ),
            "internal_trace": dict(family.get("internal_trace") or {}),
            "context_audit": context_audit,
        })

    market_a = _player_market(
        probability=probability_a,
        interval_lower=interval_a[0],
        odd=_number(odds.get("a")),
        market_probability=_number(market_probabilities.get("a")),
    )
    market_b = _player_market(
        probability=probability_b,
        interval_lower=interval_b[0],
        odd=_number(odds.get("b")),
        market_probability=_number(market_probabilities.get("b")),
    )
    comparisons = [("a", market_a), ("b", market_b)]
    comparisons = [
        item for item in comparisons
        if item[1]["probability_edge_pp"] is not None
    ]
    benchmark_side = max(
        comparisons,
        key=lambda item: float(item[1]["probability_edge_pp"]),
        default=(None, {}),
    )[0]
    winner_side = None
    plausibility = _market_plausibility(
        model_probability_a=probability_a,
        market_probability_a=_number(market_probabilities.get("a")),
        interval_a=interval_a,
        primary_comparable=_primary_comparison_available(family_rows),
    )
    if isinstance(outcome, Mapping) and (
        outcome.get("observation_id") == observation.get("observation_id")
    ):
        winner_side = outcome.get("winner_side")
    model_side = "a" if probability_a >= probability_b else "b"
    market_review_probe = build_market_review(
        probabilities={"a": probability_a, "b": probability_b},
        intervals={"a": interval_a, "b": interval_b},
        odds={
            side: float(value) for side, value in odds.items()
            if side in {"a", "b"} and _number(value) is not None
        },
        evidence_record=handicap_evidence if valid_handicap_evidence else None,
        fair_odds={
            "a": fair_odd_a.get("central"),
            "b": fair_odd_b.get("central"),
        },
    )
    candidate_side = market_review_probe.get("candidate_side")
    # A price edge only changes the handicap direction when it survives the
    # conservative probability bound.  A central-only discrepancy remains an
    # observation and keeps the handicap references on the model favourite.
    review_handicap_side = (
        candidate_side
        if (
            market_review_probe.get("status") == "CONSERVATIVE_POSITIVE"
            and candidate_side in {"a", "b"}
        )
        else model_side
    )
    market_review = build_market_review(
        probabilities={"a": probability_a, "b": probability_b},
        intervals={"a": interval_a, "b": interval_b},
        odds={
            side: float(value) for side, value in odds.items()
            if side in {"a", "b"} and _number(value) is not None
        },
        evidence_record=handicap_evidence if valid_handicap_evidence else None,
        handicap_side=review_handicap_side,
        fair_odds={
            "a": fair_odd_a.get("central"),
            "b": fair_odd_b.get("central"),
        },
    )
    market_review["model_side"] = model_side
    market_review["value_side_differs_from_model"] = bool(
        market_review.get("status") == "CONSERVATIVE_POSITIVE"
        and market_review.get("candidate_side") in {"a", "b"}
        and market_review.get("candidate_side") != model_side
    )
    directional_family_sides = {
        str(item.get("direction"))
        for item in family_rows
        if item.get("direction") in {"a", "b"}
    }
    contrarian_without_family_support = bool(
        market_review.get("status") == "CONSERVATIVE_POSITIVE"
        and market_review.get("candidate_side") in {"a", "b"}
        and market_review.get("candidate_side") != model_side
        and model_side in directional_family_sides
        and market_review.get("candidate_side") not in directional_family_sides
    )
    if contrarian_without_family_support:
        market_review.update({
            "status": "CONTRARIAN_PRICE_ONLY",
            "moneyline": None,
            "handicap": None,
            "contrarian_candidate_side": market_review.get("candidate_side"),
            "family_support_sides": sorted(directional_family_sides),
        })
    match_format = str(
        ((handicap_evidence or {}).get("handicap_evidence") or {}).get("format")
        or "bo3"
    )
    moneyline_history_a = select_moneyline_history(
        moneyline_evidence if valid_moneyline_evidence else None,
        side="a", observed_odd=_number(odds.get("a")),
        match_format=match_format,
    )
    moneyline_history_b = select_moneyline_history(
        moneyline_evidence if valid_moneyline_evidence else None,
        side="b", observed_odd=_number(odds.get("b")),
        match_format=match_format,
    )
    sensitivity = dict(shadow.get("family_sensitivity") or {})
    if sensitivity.get("dependency_grade") == "CRITICAL_DEPENDENCE":
        market_review = {
            "status": "FAVORITE_UNCONFIRMED",
            "candidate_side": None,
            "central_ev_pct": None,
            "conservative_ev_pct": None,
        }
    elif sensitivity.get("dependency_grade") == "BALANCED_SENSITIVE":
        # Uma inversão leave-one-family-out perto de 50/50 é normal num jogo
        # equilibrado. Mantemos o aviso para leitura humana, mas não anulamos
        # um edge que já sobreviveu ao limite conservador. Dependências
        # materiais/críticas continuam tratadas separadamente.
        market_review["balanced_sensitivity_advisory"] = True

    if (
        market_review.get("status") == "CONSERVATIVE_POSITIVE"
        and plausibility.get("requires_manual_review")
    ):
        market_review.update({
            "status": "PLAUSIBILITY_REVIEW",
            "moneyline": None,
            "handicap": None,
            "plausibility_status": plausibility.get("status"),
            "plausibility_interval_excess_pp": plausibility.get(
                "interval_excess_pp"
            ),
        })

    # A single competitive meeting still contributes to pricing. It cannot
    # independently confirm a signal against a strict model favourite.
    if (
        market_review.get("status") == "CONSERVATIVE_POSITIVE"
        and market_review["value_side_differs_from_model"]
        and probability_a != probability_b
    ):
        support = [item for item in family_rows if item["direction"] == candidate_side]
        if len(support) == 1 and support[0]["key"] == "matchup_h2h":
            count = support[0]["context_audit"].get("eligible_matches")
            if type(count) is not int or count < 2:
                market_review.update({
                    "status": "H2H_ONLY_UNCONFIRMED",
                    "single_competitive_meeting": type(count) is int and count == 1,
                    "value_side_differs_from_model": False,
                })

    # Só um edge que continua positivo no limite conservador pode originar
    # mercados a consultar. Os restantes relatórios preservam o pricing para
    # auditoria, mas não mostram sugestões de Moneyline nem de handicap.
    if market_review.get("status") != "CONSERVATIVE_POSITIVE":
        market_review["moneyline"] = None
        market_review["handicap"] = None

    arguments_a = sorted(
        (item for item in family_rows if item["impact_pp_model_a"] > 0),
        key=lambda item: item["impact_pp_model_a"], reverse=True,
    )[:2]
    arguments_b = sorted(
        (item for item in family_rows if item["impact_pp_model_a"] < 0),
        key=lambda item: item["impact_pp_model_a"],
    )[:2]

    return {
        "contract_version": contract["contract_version"],
        "mode": "SHADOW_PREVIEW_ONLY",
        "observation_id": observation.get("observation_id"),
        "canonical_match_instance_id": observation.get(
            "canonical_match_instance_id"
        ),
        "model_version": (
            shadow.get("model_version") or shadow.get("global_release_id")
        ),
        "global_release_id": shadow.get("global_release_id"),
        "component_versions": dict(shadow.get("component_versions") or {}),
        "configuration_fingerprint": shadow.get("configuration_fingerprint"),
        "tour": str(observation.get("tour") or "").upper(),
        "tier": observation.get("tier") or "Tier N/D",
        "tournament_name": competition.get("tournament_name") or "Torneio N/D",
        "round_stage": _competition_round_label({
            **competition, "tier": observation.get("tier"),
        }),
        "surface_context": _surface_label(
            shadow.get("surface_context") or competition.get("surface")
        ),
        "commence_time": _display_time(observation.get("commence_time_utc")),
        "analyzed_at": _display_time(observation.get("analyzed_at_utc")),
        "players": {
            "a": {
                "name": _display_name(player_a.get("name")),
                "id": player_a.get("id"),
                "image_url": _player_image_url(
                    observation.get("tour"), player_a.get("id"), player_a.get("name")
                ),
                "probability": probability_a,
                "interval": interval_a,
                "stress_interval": stress_interval_a,
                "fair_odd": fair_odd_a,
                "stress_fair_odd": stress_fair_odd_a,
                "market": market_a,
                "moneyline_history": moneyline_history_a,
            },
            "b": {
                "name": _display_name(player_b.get("name")),
                "id": player_b.get("id"),
                "image_url": _player_image_url(
                    observation.get("tour"), player_b.get("id"), player_b.get("name")
                ),
                "probability": probability_b,
                "interval": interval_b,
                "stress_interval": stress_interval_b,
                "fair_odd": fair_odd_b,
                "stress_fair_odd": stress_fair_odd_b,
                "market": market_b,
                "moneyline_history": moneyline_history_b,
            },
        },
        "families": family_rows,
        "handicap_evidence_available": valid_handicap_evidence,
        "h2h_evidence_available": valid_h2h_evidence,
        "top_arguments": {"a": arguments_a, "b": arguments_b},
        "family_sensitivity": sensitivity,
        "family_coverage": dict(shadow.get("family_coverage") or {}),
        "quality_group": shadow.get("quality_group"),
        "quality_label": _quality_label(shadow.get("quality_group")),
        "model_status": shadow.get("status"),
        "model_status_label": _status_label(shadow.get("status")),
        "reason_codes": list(shadow.get("reason_codes") or []),
        "calibration_bin_sample": shadow.get("calibration_bin_sample"),
        "interval_source": shadow.get("interval_source"),
        "extrapolation": bool(shadow.get("extrapolation")),
        "market": {
            "available": valid_market,
            "benchmark_side": benchmark_side,
            "bookmaker": (market or {}).get("bookmaker"),
            "source": (market or {}).get("source"),
            "captured_at": _display_time((market or {}).get("captured_at_utc")),
            "quote_snapshots": int((market or {}).get("quote_snapshots") or 0),
            "previous_quote": dict((market or {}).get("previous_quote") or {}),
            "overround_pct": (
                100.0 * float(market["overround"])
                if market and market.get("overround") is not None else None
            ),
            "used_for_prediction": False,
            "plausibility": plausibility,
        },
        "outcome": {
            "available": winner_side in {"a", "b"},
            "winner_side": winner_side,
        },
        "market_review": market_review,
        "isolation": {
            "production_effect": False,
            "paper_eligible": False,
            "green_eligible": False,
            "notification_eligible": False,
            "published_as_operational_report": False,
        },
    }


def _pct(value: Any, digits: int = 1) -> str:
    number = _number(value)
    return "N/D" if number is None else f"{100.0 * number:.{digits}f}%"


def _signed(value: Any, suffix: str = "") -> str:
    number = _number(value)
    return "N/D" if number is None else f"{number:+.1f}{suffix}"


def _odd(value: Any) -> str:
    number = _number(value)
    return "N/D" if number is None else f"{number:.2f}"


def _e(value: Any) -> str:
    return html.escape(str(value if value not in (None, "") else "N/D"))


_FEATURE_LABELS = {
    "contextual_recent_result_core_v1": "Resultados recentes",
    "contextual_recent_competitiveness_v1": "Competitividade recente",
    "contextual_recent_win_quality_v1": "Qualidade das vitórias",
    "contextual_recent_competitiveness_residual_v2": "Qualidade das derrotas",
    "contextual_recent_bad_loss_penalty_v2": "Penalização por derrotas inferiores",
    "contextual_recent_result_peer_higher_v5": "Resultados · nível igual/superior",
    "contextual_recent_competitiveness_peer_higher_v5": "Competitividade · nível igual/superior",
    "contextual_recent_win_quality_peer_higher_v5": "Vitórias de qualidade · nível igual/superior",
    "contextual_recent_result_lower_main_v5": "Resultados · nível ATP/WTA inferior",
    "contextual_recent_competitiveness_lower_main_v5": "Competitividade · nível ATP/WTA inferior",
    "contextual_recent_win_quality_lower_main_v5": "Vitórias de qualidade · nível ATP/WTA inferior",
    "contextual_recent_result_challenger_v5": "Resultados · Challenger",
    "contextual_recent_competitiveness_challenger_v5": "Competitividade · Challenger",
    "contextual_recent_win_quality_challenger_v5": "Vitórias de qualidade · Challenger",
    "contextual_recent_result_main_v7": "Resultados recentes · circuito principal",
    "contextual_recent_competitiveness_main_v7": "Competitividade · circuito principal",
    "contextual_recent_win_quality_main_v7": "Vitórias de qualidade · circuito principal",
    "contextual_recent_tier_win_credit_v7": "Crédito das vitórias pela categoria",
    "atp_transfer_v1": "Transição Challenger → ATP · nível e adversários",
    "atp_short_sample_v1": "Ajuste por poucos jogos comparáveis · ATP e Challenger",
    "contextual_recent_circuit_downshift_v8": "Mudança recente de nível competitivo",
    "contextual_structural_material_rank_core_v6": "Distância material de ranking",
    "contextual_structural_representative_rank_core_v6": "Ranking representativo",
    "contextual_structural_points_log_ratio_v6": "Diferença de pontos",
    "contextual_structural_return_rank_contraction_v7": "Ajuste do ranking durante o regresso",
    "contextual_structural_return_points_contraction_v7": "Ajuste dos pontos durante o regresso",
    "contextual_structural_return_friction_margin_v7": "Contexto de regresso após hiato",
    "contextual_structural_trajectory_margin_v3": "Trajetória do ranking",
    "contextual_structural_inactivity_margin_v3": "Inatividade",
    "contextual_structural_recovery_margin_v3": "Regresso / recuperação",
    "exact_surface_career_margin_shrunk": "Carreira neste piso",
    "exact_surface_previous_margin_shrunk": "Época anterior neste piso",
    "exact_surface_current_margin_shrunk": "Época atual neste piso",
    "exact_surface_tier_win_credit_career_v8": "Qualidade no piso · carreira",
    "exact_surface_tier_win_credit_previous_v8": "Qualidade no piso · época anterior",
    "exact_surface_tier_win_credit_current_v8": "Qualidade no piso · época atual",
    "contextual_h2h_global_shrunk_v1": "Confronto direto global",
    "service_points_won_surface_margin_shrunk_v1": "Serviço no piso",
    "return_points_won_surface_margin_shrunk_v1": "Resposta no piso",
    "service_points_won_recent_deviation_v1": "Serviço recente",
    "return_points_won_recent_deviation_v1": "Resposta recente",
}

_OPTIONAL_CONTEXT_FEATURES = {
    "contextual_recent_result_lower_main_v5",
    "contextual_recent_competitiveness_lower_main_v5",
    "contextual_recent_win_quality_lower_main_v5",
    "contextual_recent_result_challenger_v5",
    "contextual_recent_competitiveness_challenger_v5",
    "contextual_recent_win_quality_challenger_v5",
}


def _feature_label(value: Any) -> str:
    key = str(value or "")
    return _FEATURE_LABELS.get(key, key.replace("_", " ").strip().title())


def _factor_strength_label(share: float) -> str:
    if share >= 0.45:
        return "fator dominante nesta família"
    if share >= 0.25:
        return "impacto forte"
    if share >= 0.10:
        return "impacto moderado"
    if share > 0.0:
        return "impacto ligeiro"
    return "sem impacto material"


def _context_value(label: str, value: Any) -> str:
    number = _number(value)
    if number is None:
        return "N/D"
    if label in {"Ranking atual", "Melhor ranking observado"}:
        return f"#{int(round(number))}"
    if label in {"Pontos atuais", "Jogos desde o regresso"}:
        return str(int(round(number)))
    if label == "Representatividade do ranking atual":
        return f"{100.0 * number:.0f}%"
    if label == "Ranking típico (365 dias)":
        return f"~#{int(round(number))}"
    return f"{number:.1f}"


def _h2h_surface(value: Any) -> tuple[str, str]:
    text = str(value or "").strip().casefold().replace("_", " ")
    if "clay" in text or "terra" in text:
        return "Terra batida", "clay"
    if "grass" in text or "relva" in text:
        return "Relva", "grass"
    if "indoor" in text or "i.hard" in text or "carpet" in text:
        return "Rápido indoor", "hard-indoor"
    if "hard" in text or "duro" in text:
        return "Rápido outdoor", "hard-outdoor"
    return "Piso N/D", "unknown"


def _h2h_date(value: Any) -> str:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime(
            "%d/%m/%Y"
        )
    except (TypeError, ValueError):
        return "Data N/D"


def _h2h_history_html(
    context: Mapping[str, Any], players: Mapping[str, Mapping[str, Any]],
) -> str:
    rows = []
    wins = {"a": 0, "b": 0}
    for match in context.get("matches") or []:
        if not isinstance(match, Mapping):
            continue
        side = str(match.get("winner_side") or "").casefold()
        eligible_for_pricing = match.get("eligible_for_pricing") is not False
        if side in wins and eligible_for_pricing:
            wins[side] += 1
        winner = players.get(side, {}).get("name") if side in {"a", "b"} else None
        surface_label, surface_class = _h2h_surface(match.get("surface"))
        tournament = str(match.get("tournament") or "Torneio não identificado")
        score = str(match.get("score") or "Resultado N/D")
        round_name = str(match.get("round") or "").strip()
        excluded_note = (
            " · não entra no cálculo" if not eligible_for_pricing else ""
        )
        rows.append(
            f'<div class="h2h-match h2h-{_e(surface_class)}'
            f'{" h2h-excluded" if not eligible_for_pricing else ""}">'
            f'<span class="h2h-surface">{_e(surface_label)}</span>'
            f'<div><b>{_e(winner or "Vencedor N/D")}</b>'
            f'<small>{_e(_h2h_date(match.get("event_date")))} · {_e(tournament)}'
            f'{" · " + _e(round_name) if round_name else ""}'
            f'{_e(excluded_note)}</small></div>'
            f'<strong>{_e(score)}</strong></div>'
        )
    if not rows:
        return ""
    score = (
        f'{players["a"]["name"]} {wins["a"]}–{wins["b"]} '
        f'{players["b"]["name"]}'
    )
    return (
        '<div class="h2h-history"><div class="h2h-history-head">'
        f'<div><b>H2H competitivo usado no preço</b><strong>{_e(score)}</strong></div>'
        '<span>mais recente primeiro</span></div>'
        f'{"".join(rows)}</div>'
    )


def _tier_category_label(points: Any) -> str:
    value = int(_number(points) or 0)
    return {
        2000: "Grand Slam / Finals",
        1000: "Masters 1000",
        500: "ATP/WTA 500",
        250: "ATP/WTA 250",
        100: "Challenger",
    }.get(value, "Categoria não identificada")


def _tier_win_credit_html(
    context: Mapping[str, Any], players: Mapping[str, Mapping[str, Any]],
) -> str:
    audit = context.get("tier_win_credit") or {}
    if not isinstance(audit, Mapping) or not audit:
        return ""
    columns = []
    counts = {}
    for side in ("a", "b"):
        ledger = audit.get(f"{side}_ledger") or []
        counts[side] = {}
        circuits = []
        for key, label in (("main", "Circuito principal"), ("challenger", "Challenger"), ("other", "Outros")):
            games = [g for g in ledger if isinstance(g, Mapping) and _recent_circuit(g) == key]
            counts[side][key] = len(games)
            if not games and key == "other":
                continue
            won = sum(bool(g.get("won")) for g in games)
            record = f"{won} V · {len(games) - won} D" if games else "sem jogos registados"
            circuits.append(f"<small>{label} · {record}</small>")
        wins = [
            row for row in ledger
            if isinstance(row, Mapping) and bool(row.get("won"))
        ]
        rows = []
        for row in wins:
            points = int(_number(row.get("category_points")) or 0)
            base_credit = points / 2000.0 if points else 0.0
            recency = 100.0 * (_number(row.get("recency_weight")) or 0.0)
            contribution = _number(row.get("weighted_credit")) or 0.0
            tournament = str(row.get("tournament") or "Torneio não identificado")
            opponent = str(row.get("opponent") or "Adversário N/D")
            round_name = str(row.get("round") or "").strip()
            rows.append(
                '<div class="tier-credit-match">'
                f'<div><b>{_e(tournament)}</b><small>'
                f'{_e(_h2h_date(row.get("event_date")))}'
                f'{" · " + _e(round_name) if round_name else ""}'
                f' · vs {_e(opponent)}</small></div>'
                f'<span>{_e(_tier_category_label(points))}<small>'
                f'base {base_credit:.3f} · atualidade {recency:.0f}% · '
                f'crédito {contribution:.3f}</small></span></div>'
            )
        sample = int(_number(audit.get(f"{side}_sample")) or len(ledger))
        credit = 100.0 * (_number(audit.get(f"{side}_credit")) or 0.0)
        columns.append(
            '<div class="tier-credit-player">'
            f'<div class="tier-credit-player-head"><b>{_e(players[side]["name"])}</b>'
            f'<strong>{credit:.1f}/100</strong><small>'
            f'{len(wins)} vitórias · {sample} jogos no denominador</small>'
            f'{"".join(circuits)}</div>'
            f'{"".join(rows) if rows else "<p>Sem vitórias com crédito nesta janela.</p>"}'
            '</div>'
        )
    notes = []
    if (context.get("pricing_governance") or {}).get("short_sample"):
        notes.append(
            "Num dos níveis, só um jogador tem resultados ou margens de jogos disponíveis. "
            "Com menos de seis encontros, essa diferença recebe menos peso."
        )
    if audit.get("form_transfer"):
        notes.append(
            "Transição Challenger → ATP ativa. Nos últimos 90 dias, um jogador "
            "só tem experiência Challenger nos quadros principais analisados. "
            "O ajuste pondera os resultados pela categoria, pelo ranking dos "
            "adversários e pela data de cada jogo."
        )
    for key, label in (("main", "circuito principal"), ("challenger", "Challenger")):
        if bool(counts["a"][key]) != bool(counts["b"][key]):
            side = "a" if counts["a"][key] else "b"
            notes.append(
                f'Só há jogos de {_e(players[side]["name"])} no {label}. '
                'Nos resultados e na competitividade desse nível, o modelo usa uma referência neutra para o outro jogador.'
            )
    warning = f'<p class="tier-credit-note">{" ".join(notes)}</p>' if notes else ""
    return (
        '<div class="tier-credit-history"><div class="h2h-history-head">'
        '<div><b>Como foi calculado o crédito pela categoria</b>'
        '<strong>Vitórias dos últimos 90 dias</strong></div>'
        '<span>mais recente primeiro</span></div>'
        '<p class="tier-credit-note">Cada vitória recebe a categoria do torneio '
        'e perde peso com o tempo. As derrotas valem zero, mas continuam no '
        'denominador. A ronda e o adversário são mostrados para auditoria; não '
        'alteram este subpeso.</p>'
        f'{warning}<div class="tier-credit-grid">{"".join(columns)}</div></div>'
    )


def _family_detail_html(
    family: Mapping[str, Any], players: Mapping[str, Mapping[str, Any]],
) -> str:
    trace = family.get("internal_trace") or {}
    features = trace.get("features") or []
    if not features:
        return '<p class="family-detail-empty">Sem decomposição adicional disponível.</p>'
    active_totals = []
    intercept = _number(trace.get("intercept")) or 0.0
    if abs(intercept) > 1e-9:
        active_totals.append(abs(intercept))
    for feature in features:
        if feature.get("missing"):
            continue
        effective = _number(feature.get("effective_logit_contribution"))
        total = (
            effective if effective is not None else
            (_number(feature.get("logit_contribution")) or 0.0)
            + (_number(feature.get("missing_logit_contribution")) or 0.0)
        )
        active_totals.append(abs(total))
    absolute_total = sum(active_totals)
    rows = []
    xray_rows = []
    if abs(intercept) > 1e-9:
        side = "A" if intercept > 0 else "B"
        direction = side.casefold()
        player = players[direction]
        share = abs(intercept) / absolute_total if absolute_total else 0.0
        width = min(100.0, 100.0 * share)
        rows.append(
            f'<div class="factor-row factor-{direction} factor-baseline">'
            '<span class="factor-name">Base estatística da família</span>'
            '<div class="factor-visual"><span class="factor-fill" '
            f'style="--factor-width:{width:.1f}%"></span></div>'
            f'<b>{_e("Favorece " + player["name"])}</b>'
            '<small>ajuste histórico; não é um dado individual deste jogo</small></div>'
        )
        xray_rows.append(
            f'<div class="xray-row xray-{direction}" '
            f'data-impact-side="{direction}" data-impact-pct="{width:.1f}">'
            '<div class="xray-row-head"><span>Base estatística da família</span>'
            f'<b>{_e(player["name"])}</b></div>'
            f'<div class="xray-track"><span class="xray-axis"></span>'
            f'<span class="xray-fill {direction}" style="--xray-width:{width / 2.0:.2f}%"></span>'
            '<small>ajuste histórico do modelo</small></div></div>'
        )
    for feature in features:
        feature_key = str(feature.get("key") or "")
        missing = bool(feature.get("missing"))
        not_applicable = missing and feature_key in _OPTIONAL_CONTEXT_FEATURES
        contribution = _number(feature.get("logit_contribution")) or 0.0
        missing_contribution = _number(
            feature.get("missing_logit_contribution")
        ) or 0.0
        effective = _number(feature.get("effective_logit_contribution"))
        total = (
            effective if effective is not None
            else contribution + missing_contribution
        )
        side = "A" if total > 1e-9 else "B" if total < -1e-9 else "—"
        direction = side.casefold() if side != "—" else "neutral"
        if missing:
            result = (
                "Não aplicável · sem amostra neste contexto"
                if not_applicable else "Sem dados · sem leitura factual"
            )
            strength = "impacto zero"
            width = 0.0
            direction = "missing"
        elif side == "—":
            result = "Sem vantagem material"
            strength = "sem impacto material"
            width = 0.0
        else:
            player = players[side.casefold()]
            share = abs(total) / absolute_total if absolute_total else 0.0
            result = f"Favorece {player['name']}"
            strength = _factor_strength_label(share)
            width = min(100.0, 100.0 * share)
        rows.append(
            f'<div class="factor-row factor-{direction}">'
            f'<span class="factor-name">{_e(_feature_label(feature.get("key")))}</span>'
            f'<div class="factor-visual"><span class="factor-fill" style="--factor-width:{width:.1f}%"></span></div>'
            f'<b>{_e(result)}</b><small>{_e(strength)}</small></div>'
        )
        xray_side = direction if direction in {"a", "b"} else ""
        xray_player = (
            players[xray_side]["name"] if xray_side else
            "Não aplicável" if not_applicable else
            "Sem dados" if missing else "Neutro"
        )
        xray_strength = strength or (
            "sem leitura factual" if missing else "sem impacto material"
        )
        xray_rows.append(
            f'<div class="xray-row xray-{direction}" '
            f'data-impact-side="{_e(xray_side)}" data-impact-pct="{width:.1f}">'
            f'<div class="xray-row-head"><span>{_e(_feature_label(feature.get("key")))}</span>'
            f'<b>{_e(xray_player)}</b></div>'
            f'<div class="xray-track"><span class="xray-axis"></span>'
            f'<span class="xray-fill {xray_side}" style="--xray-width:{width / 2.0:.2f}%"></span>'
            f'<small>{_e(xray_strength)}</small></div></div>'
        )
    context = family.get("context_audit") or {}
    components = context.get("components") or {}
    structural = ""
    if components:
        fields = [
            ("Ranking atual", "current_rank_a", "current_rank_b"),
            ("Pontos atuais", "current_points_a", "current_points_b"),
            ("Melhor ranking observado", "observed_peak_rank_a", "observed_peak_rank_b"),
            ("Ranking típico (365 dias)", "typical_rank_365d_a", "typical_rank_365d_b"),
            ("Representatividade do ranking atual", "representativeness_a", "representativeness_b"),
        ]
        return_active = bool(components.get("return_contraction_active"))
        if return_active:
            fields.extend([
                ("Nível típico antes do hiato", "pre_layoff_typical_rank_a", "pre_layoff_typical_rank_b"),
                ("Jogos desde o regresso", "matches_since_return_a", "matches_since_return_b"),
            ])
        items = []
        for label, key_a, key_b in fields:
            if key_a in components or key_b in components:
                items.append(
                    f'<div><span>{_e(label)}</span><b>'
                    f'{_e(players["a"]["name"])} {_e(_context_value(label, components.get(key_a)))} · '
                    f'{_e(players["b"]["name"])} {_e(_context_value(label, components.get(key_b)))}</b></div>'
                )
        if items:
            structural = f'<div class="context-grid">{"".join(items)}</div>'
    if family.get("key") == "matchup_h2h" and context:
        surface_matches = int(_number(context.get("eligible_surface_matches")) or 0)
        surface_a_wins = int(_number(context.get("eligible_surface_a_wins")) or 0)
        surface_score = (
            f'{players["a"]["name"]} {surface_a_wins}–'
            f'{surface_matches - surface_a_wins} {players["b"]["name"]}'
            if surface_matches > 0 else "0"
        )
        h2h_items = (
            ("H2H factual encontrado", context.get("raw_matches")),
            ("H2H competitivo usado", context.get("eligible_matches")),
            ("No piso atual · contexto informativo", surface_score),
            ("Exibições excluídas do cálculo", context.get("excluded_non_competitive")),
        )
        structural += '<div class="context-grid">' + ''.join(
            f'<div><span>{_e(label)}</span><b>{_e(value)}</b></div>'
            for label, value in h2h_items if value is not None
        ) + '</div>'
        structural += _h2h_history_html(context, players)
    if family.get("key") == "recent_form" and context:
        structural += _tier_win_credit_html(context, players)
    return (
        '<div class="family-view-head"><span>Como quer ver os fatores?</span>'
        '<div class="family-view-toggle"><span>Leitura simples</span>'
        '<label class="family-view-switch"><input type="checkbox" '
        'aria-label="Alternar para Raio-X de impacto"><span></span></label>'
        '<span>Raio-X de impacto</span></div></div>'
        f'<div class="factor-table family-simple-view">{"".join(rows)}</div>'
        '<div class="family-xray-view" aria-hidden="true">'
        f'<div class="xray-players"><b>{_e(players["a"]["name"])}</b>'
        f'<span>força relativa dentro da família</span><b>{_e(players["b"]["name"])}</b></div>'
        f'<div class="xray-lines">{"".join(xray_rows)}'
        '<svg class="xray-trace" aria-hidden="true"><path></path><g></g></svg>'
        '</div></div>'
        f'{structural}'
    )


def _player_card(
    side: str, player: Mapping[str, Any], calibration_sample: Any,
) -> str:
    interval = player["interval"]
    stress_interval = player.get("stress_interval") or interval
    fair = player["fair_odd"]
    market = player["market"]
    edge = market.get("probability_edge_pp")
    edge_class = "positive" if edge is not None and edge > 0 else "negative"
    history = player.get("moneyline_history") or {}
    general = history.get("general") or {}
    band = history.get("current_band") or {}
    general_text = (
        f"{_e(general.get('win_rate_pct'))}% · "
        f"{_e(general.get('wins'))}/{_e(general.get('sample'))}"
        if general.get("sample") else "N/D · sem amostra histórica com odds"
    )
    band_text = (
        f"{_e(band.get('win_rate_pct'))}% · "
        f"{_e(band.get('wins'))}/{_e(band.get('sample'))}"
        if band.get("sample") else "N/D · amostra inexistente nesta faixa"
    )
    observed_odd = _number(market.get("odd"))
    break_even = 100.0 / observed_odd if observed_odd else None
    band_margin = (
        _number(band.get("win_rate_pct")) - break_even
        if _number(band.get("win_rate_pct")) is not None and break_even is not None
        else None
    )
    def sample_badge(sample: Any) -> str:
        count = int(sample or 0)
        if count <= 0:
            return '<em class="sample-badge unavailable">SEM AMOSTRA</em>'
        if count < 20:
            label, css = "AMOSTRA PEQUENA", "small"
        elif count < 40:
            label, css = "TENDÊNCIA", "trend"
        else:
            label, css = "AMOSTRA UTILIZÁVEL", "usable"
        return f'<em class="sample-badge {css}">{label} · n={count}</em>'
    stress_copy = ""
    if any(
        abs(float(value) - float(reference)) > 1e-6
        for value, reference in zip(stress_interval, interval)
    ):
        stress_fair = player.get("stress_fair_odd") or fair
        stress_copy = (
            '<div class="stress-interval">Stress ao retirar uma família · '
            f'{_pct(stress_interval[0])}–{_pct(stress_interval[1])} · fair '
            f'{_odd(stress_fair.get("lower"))}–'
            f'{_odd(stress_fair.get("upper"))}</div>'
        )
    return f"""
      <article class="player-card side-{side}">
        <div class="player-side">MODELO {side.upper()}</div>
        <h2>{_e(player['name'])}</h2>
        <div class="probability">{_pct(player['probability'])}</div>
        <div class="interval">Faixa histórica de calibração (90%) · {_pct(interval[0])}–{_pct(interval[1])} · {_e(calibration_sample)} casos comparáveis</div>
        {stress_copy}
        <div class="player-grid">
          <div><span>Fair odd</span><strong>{_odd(fair['central'])}</strong></div>
          <div><span>Faixa justa</span><strong>{_odd(fair['lower'])}–{_odd(fair['upper'])}</strong></div>
          <div><span>Odd observada</span><strong>{_odd(market.get('odd'))}</strong></div>
          <div class="{edge_class}"><span>Diferença vs prob. de-vig</span><strong>{_signed(edge, ' p.p.')}</strong></div>
        </div>
        <div class="ev-row">
          <span>EV central <b>{_signed(market.get('expected_value_pct'), '%')}</b></span>
          <span>EV no limite conservador <b>{_signed(market.get('conservative_expected_value_pct'), '%')}</b></span>
        </div>
        <div class="ml-history">
          <div><span>WIN RATE MONEYLINE · {_e(history.get('format'))}</span><b>{general_text}</b>{sample_badge(general.get('sample'))}<small>Histórico geral com odds observadas</small></div>
          <div><span>HISTÓRICO NESTA FAIXA DE ODD · {_e(history.get('current_band_label'))}</span><b>{band_text}</b>{sample_badge(band.get('sample'))}<small>Dado descritivo · break-even {_e(None if break_even is None else round(break_even, 1))}% · margem {_signed(band_margin, ' p.p.')}</small></div>
        </div>
      </article>"""


def _sensitivity_flip_family_names(view: Mapping[str, Any]) -> list[str]:
    players = view.get("players") or {}
    probability_a = _number((players.get("a") or {}).get("probability"))
    if probability_a is None or probability_a == 0.5:
        return []
    central_a = probability_a > 0.5
    labels = {
        "recent_form": "Forma recente ajustada",
        "structural_strength": "Força estrutural",
        "surface_conditions": "Superfície e condições",
        "matchup_h2h": "Matchup e confronto direto",
        "serve_return": "Serviço e resposta",
        **{
            str(item.get("key")): str(item.get("label") or item.get("key"))
            for item in view.get("families") or []
        },
    }
    flipped: list[str] = []
    for scenario in (view.get("family_sensitivity") or {}).get("scenarios") or []:
        without = _number(scenario.get("probability_model_a_without_family"))
        if without is None or without == 0.5:
            continue
        if (without > 0.5) != central_a:
            key = str(scenario.get("family"))
            flipped.append(labels.get(key, key))
    return flipped


def _natural_list(items: list[str]) -> str:
    if len(items) < 2:
        return items[0] if items else "nenhuma família identificada"
    return ", ".join(items[:-1]) + " e " + items[-1]


def _market_review_html(view: Mapping[str, Any]) -> str:
    review = view.get("market_review") or {}
    status = review.get("status")
    confirmed = status == "CONSERVATIVE_POSITIVE"
    if status == "MARKET_UNAVAILABLE":
        body = (
            '<div class="review-empty"><b>Mercado ainda indisponível.</b> '
            "A previsão permanece guardada; não é formulado qualquer mercado."
            "</div>"
        )
    elif status == "FAVORITE_UNCONFIRMED":
        body = (
            '<div class="review-empty"><b>Mercados não formulados.</b> '
            "O lado favorito muda quando se retira uma única família. A estimativa central permanece visível para auditoria, mas não é robusta o suficiente para gerar uma seleção Moneyline ou handicap.</div>"
        )
    elif status == "H2H_ONLY_UNCONFIRMED":
        explanation = (
            "Só o confronto direto favorece este jogador e há apenas um jogo competitivo."
            if review.get("single_competitive_meeting") else
            "Só o confronto direto favorece este jogador. Não foi possível confirmar pelo menos dois jogos competitivos."

        )
        body = (
            '<div class="review-empty"><b>Apoio insuficiente.</b> '
            f'{explanation} O valor esperado no cenário conservador é '
            f'{_signed(review.get("conservative_ev_pct"), "%")}. '
            'A odd justa mantém-se, sem sugestão de entrada.</div>'
        )
    elif status == "CONTRARIAN_PRICE_ONLY":
        candidate_side = str(
            review.get("contrarian_candidate_side")
            or review.get("candidate_side")
            or ""
        )
        candidate = (view.get("players") or {}).get(candidate_side) or {}
        body = (
            '<div class="review-empty"><b>Preço contrarian não confirmado.</b> '
            f'A odd de {_e(candidate.get("name"))} produz edge matemático '
            f'({_signed(review.get("conservative_ev_pct"), "%")} no limite '
            'conservador), mas nenhuma família analisada favorece esse lado. '
            'O dado fica visível para auditoria, sem Moneyline formulada e sem '
            'handicaps sugeridos.</div>'
        )
    elif status == "SENSITIVE_EDGE_UNCONFIRMED":
        flip_names = _sensitivity_flip_family_names(view)
        flip_copy = (
            f'{len(flip_names)} famílias ({_natural_list(flip_names)}) conseguem'
            if len(flip_names) > 1
            else f'{flip_names[0]} consegue' if flip_names
            else 'Uma família consegue'
        )
        body = (
            '<div class="review-empty"><b>Edge não confirmado num jogo sensível.</b> '
            f'{_e(flip_copy)} mudar o lado favorito numa zona próxima de '
            '50/50. O pricing fica visível, mas não são sugeridos Moneyline nem '
            'handicaps.</div>'
        )
    elif status == "PLAUSIBILITY_REVIEW":
        check = (view.get("market") or {}).get("plausibility") or {}
        reasons = []
        if check.get("large_gap"):
            reasons.append(
                f'diferença de {check["total_difference_pp"]:.1f} p.p. '
                f'(limite de revisão de {MARKET_REVIEW_GAP_PP:g} p.p.)'
            )
        if check.get("primary_comparable") is False:
            reasons.append("dados principais insuficientes para comparar os jogadores")
        reason = " e ".join(reasons) or "comparação por confirmar"
        body = (
            '<div class="review-empty"><b>Edge retido para revisão de '
            'plausibilidade.</b> O mercado está fora do intervalo de 90% '
            f'com {_e(reason)}. A fair odd não é alterada pelo mercado, mas o '
            'sinal não fica verde e não são sugeridos Moneyline nem handicaps '
            'até serem revistos identidade, cobertura e calibração.</div>'
        )
    elif status == "NO_POSITIVE_EDGE":
        body = (
            '<div class="review-empty"><b>Sem edge central positivo.</b> '
            "O relatório mantém a leitura factual, mas não destaca um mercado."
            "</div>"
        )
    elif not confirmed:
        body = (
            '<div class="review-empty"><b>Edge central não confirmado.</b> '
            'A diferença positiva não resiste ao limite conservador. O pricing '
            'permanece visível para análise, sem sugestão de Moneyline ou '
            'handicap.</div>'
        )
    else:
        side = str(review.get("candidate_side") or "")
        model_side = str(review.get("model_side") or "")
        opposite_central_only = bool(
            status == "CENTRAL_ONLY"
            and side in {"a", "b"}
            and model_side in {"a", "b"}
            and side != model_side
        )
        player = (view.get("players") or {}).get(side) or {}
        model_player = (view.get("players") or {}).get(model_side) or {}
        confidence = (
            "Edge também positivo no limite conservador"
            if status == "CONSERVATIVE_POSITIVE"
            else "Edge positivo apenas na estimativa central"
        )
        cards = []
        moneyline = review.get("moneyline")
        if isinstance(moneyline, Mapping) and not opposite_central_only:
            minimum = moneyline.get("minimum_odd")
            zone = (
                f"{float(minimum):.2f}–{float(moneyline['maximum_odd']):.2f}"
                if minimum is not None else "Fora da janela operacional"
            )
            cards.append(f"""
              <article class="review-card moneyline-card">
                <div class="review-type">MONEYLINE</div>
                <h3>{_e(player.get('name'))}</h3>
                <div class="review-big">{_odd(moneyline.get('observed_odd'))}</div>
                <p>Odd observada · fair odd {_odd(moneyline.get('fair_odd'))}</p>
                <div class="price-zone"><span>FAIXA PARA CONSIDERAR</span><b>{_e(zone)}</b></div>
              </article>""")
        handicap = review.get("handicap")
        if isinstance(handicap, Mapping):
            handicap_side = str(handicap.get("side") or side)
            handicap_player = (view.get("players") or {}).get(handicap_side) or {}
            positive = handicap.get("type") == "positive"
            # The Moneyline reference table defines exactly five consecutive
            # half-game lines.  Never fill a missing reference with an
            # unrelated line merely because it is the next available record.
            visible_lines = [
                item for item in (handicap.get("lines") or [])
                if item.get("highlighted")
            ][:5]
            visible_lines.sort(
                key=lambda item: abs(float(item.get("line") or 0.0))
            )
            visible_cards = []
            for line in visible_lines:
                price = line.get("price") or {}
                central = price.get("central") or {}
                conservative = price.get("conservative") or {}
                if not price.get("reference_available"):
                    zone = "Sem referência · faltam jogos em ambos os estados"
                    reference_note = "Não foi possível calcular uma referência contextual."
                else:
                    zone = (
                        f"Central {_odd(central.get('minimum_odd'))} · "
                        f"conservadora {_odd(conservative.get('minimum_odd'))}"
                    )
                    if price.get("status") == "REFERENCE_LOW_SAMPLE":
                        reference_note = (
                            "Referência indicativa · amostra relevante curta · "
                            "não é preço de mercado validado."
                        )
                    else:
                        reference_note = (
                            "Referência contextual · não é preço de mercado validado."
                        )
                    if not central.get("inside_operational_window"):
                        reference_note += " Central acima da janela 1.70–2.50."
                    if not conservative.get("inside_operational_window"):
                        reference_note += " Conservadora acima da janela 1.70–2.50."
                    reference_note += (
                        f" Cobertura central {_e(central.get('cover_probability_pct'))}%"
                        f" · conservadora {_e(conservative.get('cover_probability_pct'))}%."
                    )
                if positive:
                    primary = f"{_e(line.get('cover_pct'))}% cobre no total"
                    secondary = (
                        f"Quando vence: {_e(line.get('win_cover_pct'))}% "
                        f"({_e(line.get('win_cover'))}/{_e(line.get('win_total'))})"
                    )
                else:
                    primary = f"{_e(line.get('win_cover_pct'))}% cobre quando vence"
                    secondary = (
                        f"Total: {_e(line.get('cover_pct'))}% "
                        f"({_e(line.get('cover'))}/{_e(line.get('total'))})"
                    )
                losses = (
                    f"Nas derrotas: {_e(line.get('loss_cover_pct'))}% "
                    f"({_e(line.get('loss_cover'))}/{_e(line.get('loss_total'))})"
                    if line.get("loss_total") else "Nas derrotas: sem amostra"
                )
                push_copy = (
                    f"Push: {_e(line.get('push'))} em "
                    f"{_e(line.get('total'))} jogos"
                    if line.get("push") else ""
                )
                line_card = f"""
                  <div class="line-card">
                    <div class="line-name">{_e(line.get('line'))}</div>
                    <strong>{primary}</strong><small>{secondary}</small>
                    <small>{losses}</small>{f'<small>{push_copy}</small>' if push_copy else ''}<small>Amostra total: {_e(line.get('total'))} jogos</small>
                    <div class="line-zone"><span>Preço mínimo de referência</span><b>{_e(zone)}</b><small>{_e(reference_note)}</small></div>
                  </div>"""
                visible_cards.append(line_card)
            cards.append(f"""
              <article class="review-card handicap-card">
                <div class="review-type">HANDICAPS DE {_e(handicap_player.get('name')).upper()} · {'POSITIVOS' if positive else 'NEGATIVOS'} · {_e(handicap.get('format'))}</div>
                <p class="line-intro">Linhas principais para leitura imediata · janela máxima 2.50. Cobertura total, em vitórias e em derrotas usam apenas evidência congelada antes do jogo.</p>
                <div class="line-grid">{''.join(visible_cards)}</div>
              </article>""")
        if not cards:
            cards.append(
                '<div class="review-empty">Edge identificado, mas a odd não '
                "está na janela Moneyline e não existe evidência de handicap "
                "congelada para esta observação.</div>"
            )
        if opposite_central_only:
            lead = (
                '<div class="review-no-ml"><b>Direção principal: handicaps de '
                f'{_e(model_player.get("name"))}</b><span>O preço de '
                f'{_e(player.get("name"))} parece alto apenas na estimativa '
                'central, mas não resiste ao limite conservador; não é '
                'apresentado como valor Moneyline.</span></div>'
            )
        elif review.get("value_side_differs_from_model"):
            lead = (
                f'<div><b>Valor de preço: {_e(player.get("name"))}</b>'
                f'<span>Favorito do modelo: {_e(model_player.get("name"))}. '
                'A odd está acima da fair odd mesmo no limite conservador; '
                'valor não significa favoritismo.</span></div>'
                f'<div><strong>{_signed(review.get("central_ev_pct"), "%")}</strong><span>EV central</span></div>'
                f'<div><strong>{_signed(review.get("conservative_ev_pct"), "%")}</strong><span>EV conservador</span></div>'
            )
        else:
            lead = (
                f'<div><b>Valor Moneyline: {_e(player.get("name"))}</b><span>{_e(confidence)}</span></div>'
                f'<div><strong>{_signed(review.get("central_ev_pct"), "%")}</strong><span>EV central</span></div>'
                f'<div><strong>{_signed(review.get("conservative_ev_pct"), "%")}</strong><span>EV conservador</span></div>'
                if side else
                '<div class="review-no-ml"><b>Sem edge Moneyline positivo</b><span>Os handicaps abaixo pertencem ao lado indicado pelo modelo.</span></div>'
            )
        body = f"""
          <div class="review-lead">{lead}</div>
          <div class="review-grid">{''.join(cards)}</div>"""
    section_title = "Mercados a consultar" if confirmed else "Sem valor confirmado"
    market_note = (
        "A Moneyline usa a fair odd independente. Cada handicap tem probabilidade própria calculada com a cobertura condicional congelada antes do jogo. A odd da linha deve ser confirmada na casa de apostas."
        if confirmed else
        "O pricing permanece disponível para auditoria. Sem edge conservador confirmado, este relatório não apresenta sugestões de Moneyline nem de handicap."
    )
    if status == "H2H_ONLY_UNCONFIRMED":
        section_title = "Preço favorável, sinal não confirmado"
        market_note = "Um único confronto pode influenciar a previsão, mas não basta para confirmar o sinal contra o favorito."
    return f"""
      <section class="section market-review">
        <div class="section-head"><div><div class="eyebrow">VALIDAÇÃO HUMANA</div>
          <h2>{_e(section_title)}</h2></div><div class="shadow-badge">SEM ENTRADA AUTOMÁTICA</div></div>
        {body}
        <div class="market-note">{_e(market_note)}</div>
      </section>"""


def _family_xray_script() -> str:
    return """<script>
(() => {
  const svgNs = "http://www.w3.org/2000/svg";
  function drawFamilyTrace(detail) {
    if (!detail.classList.contains("xray-mode") || !detail.open) return;
    const box = detail.querySelector(".xray-lines");
    const svg = detail.querySelector(".xray-trace");
    if (!box || !svg) return;
    const rect = box.getBoundingClientRect();
    const rows = [...box.querySelectorAll(".xray-row[data-impact-side]")]
      .filter(row => row.dataset.impactSide && Number(row.dataset.impactPct) > 0);
    const points = rows.map(row => {
      const rowRect = row.getBoundingClientRect();
      const direction = row.dataset.impactSide === "a" ? -1 : 1;
      return {
        x: rect.width * (.5 + direction * .45 * Number(row.dataset.impactPct) / 100),
        y: rowRect.top - rect.top + rowRect.height - 15
      };
    });
    svg.setAttribute("viewBox", `0 0 ${rect.width} ${rect.height}`);
    const path = svg.querySelector("path");
    const dots = svg.querySelector("g");
    if (!points.length) {
      path.setAttribute("d", "");
      dots.replaceChildren();
      return;
    }
    let d = `M ${points[0].x} ${points[0].y}`;
    for (let index = 1; index < points.length; index += 1) {
      const previous = points[index - 1];
      const current = points[index];
      const middleY = (previous.y + current.y) / 2;
      d += ` C ${previous.x} ${middleY}, ${current.x} ${middleY}, ${current.x} ${current.y}`;
    }
    path.setAttribute("d", d);
    dots.replaceChildren(...points.map(point => {
      const dot = document.createElementNS(svgNs, "circle");
      dot.setAttribute("cx", point.x);
      dot.setAttribute("cy", point.y);
      dot.setAttribute("r", 3.5);
      return dot;
    }));
  }
  document.querySelectorAll(".family-detail").forEach(detail => {
    const toggle = detail.querySelector(".family-view-switch input");
    const xray = detail.querySelector(".family-xray-view");
    if (!toggle || !xray) return;
    toggle.addEventListener("change", () => {
      detail.classList.toggle("xray-mode", toggle.checked);
      xray.setAttribute("aria-hidden", toggle.checked ? "false" : "true");
      requestAnimationFrame(() => drawFamilyTrace(detail));
    });
    detail.addEventListener("toggle", () => {
      if (detail.open) requestAnimationFrame(() => drawFamilyTrace(detail));
    });
  });
  window.addEventListener("resize", () => {
    document.querySelectorAll(".family-detail.xray-mode").forEach(drawFamilyTrace);
  });
})();
</script>"""


def render_report_html(view: Mapping[str, Any]) -> str:
    """Render a standalone, responsive preview with no operational actions."""
    release_label = (
        view.get("global_release_id") or "CONTEXTUAL V2"
    )
    players = view["players"]
    families = []
    for family in view["families"]:
        contribution = float(family["impact_pp_model_a"])
        width = min(100.0, float(family["relative_contribution_pct"]))
        direction = family["direction"]
        advantage = family.get("direction_name") or "Sem vantagem material"
        intensity = {
            "forte": "forte",
            "muito forte": "muito forte",
            "moderado": "moderada",
            "ligeiro": "ligeira",
            "muito ligeiro": "muito ligeira",
            "residual": "residual",
            "neutro": "neutra",
        }.get(
            str(family.get("impact_intensity_label") or "").casefold(),
            str(family.get("impact_intensity_label") or "N/D"),
        )
        intensity_copy = f"vantagem {_e(intensity)}"
        if (
            family.get("key") == "matchup_h2h"
            and family.get("evidence_intensity_label")
        ):
            price_impact = str(
                family.get("impact_intensity_label") or "N/D"
            ).casefold()
            intensity_copy = (
                f"H2H factual {_e(family['evidence_intensity_label'])} · "
                f"impacto no preço {_e(price_impact)}"
            )
        families.append(f"""
          <div class="family-row grade-{_e(family['coverage_grade']).lower()}">
            <div class="family-copy">
              <strong>{_e(family['label'])}</strong>
              <small>{_e(family['coverage_grade_label'])}</small>
            </div>
            <div class="family-scale" aria-label="Contributo relativo da família">
              <span class="axis"></span>
              <span class="bar {direction}" style="--strength:{width:.2f}%"></span>
            </div>
            <div class="family-result {direction}">
              {_e(advantage)}
              <small>{intensity_copy}</small>
            </div>
          </div>
          <details class="family-detail"><summary>Ver o que entrou nesta família</summary>
            {_family_detail_html(family, players)}
          </details>""")
    market = view["market"]
    if market["available"]:
        market_copy = (
            f"Cotação mais recente desta execução · {_e(market['bookmaker'])} · "
            f"{_e(market['source'])} · {_e(market['captured_at'])}"
        )
        previous_quote = market.get("previous_quote") or {}
        previous_odds = previous_quote.get("odds") or {}
        if previous_odds:
            movement = []
            for side in ("a", "b"):
                old = _number(previous_odds.get(side))
                current = _number((players[side].get("market") or {}).get("odd"))
                if old is not None and current is not None:
                    movement.append(
                        f"{players[side]['name']}: {old:.2f} → {current:.2f}"
                    )
            if movement:
                market_copy += " · Movimento desde a leitura anterior: " + " | ".join(movement)
        benchmark_badge = "ODD DE MERCADO CAPTURADA"
        benchmark_meta = f"{_e(market['bookmaker'])} · {_e(market['captured_at'])}"
    else:
        market_copy = "Cotação pós-previsão ainda indisponível. A previsão mantém-se válida e imutável."
        benchmark_badge = "MERCADO N/D"
        benchmark_meta = "Sem cotação válida nesta execução"
    plausibility = market.get("plausibility") or {}
    plausibility_html = ""
    if plausibility.get("requires_manual_review"):
        reasons = []
        if not plausibility.get("primary_comparable"):
            reasons.append("Falta evidência numa família principal ou um dos jogadores não tem jogos recentes no circuito principal.")
        if plausibility.get("large_gap"):
            reasons.append(f"A diferença atingiu o limite de revisão de {MARKET_REVIEW_GAP_PP:g} p.p.")
        reason = " ".join(reasons)
        market_side = plausibility.get("market_side")
        market_name = players.get(str(market_side), {}).get("name")
        plausibility_html = f"""
        <div class="plausibility-alert"><b>REVISÃO DE PLAUSIBILIDADE</b>
          <span>O mercado atribui {_e(plausibility.get('market_probability_pct'))}%
          a {_e(market_name)}, contra {_e(plausibility.get('model_probability_pct'))}%
          no modelo: diferença total de {_e(plausibility.get('total_difference_pp'))}
          p.p. A cotação está {_e(plausibility.get('interval_excess_pp'))} p.p.
          para lá do intervalo estatístico de 90%. {_e(reason)} Esta divergência não altera
          a fair odd, mas exige rever identidade, dados em falta e calibração
          antes de qualquer decisão.</span></div>"""
    coverage = view.get("family_coverage") or {}
    solid = coverage.get("solid", coverage.get("observed", 0))
    partial = coverage.get("partial", 0)
    neutral = coverage.get("observed_neutral", 0)
    unavailable = coverage.get("unavailable", 0)
    usable = coverage.get("usable", solid + partial)
    measured = coverage.get("measured", usable + neutral)
    total = coverage.get("total", 5)
    coverage_pct = coverage.get("pct", 0)
    preferred = max(players, key=lambda side: players[side]["probability"])
    preferred_name = players[preferred]["name"]
    sensitivity = view.get("family_sensitivity") or {}
    dependency_grade = sensitivity.get("dependency_grade") or "ROBUST"
    lead_authority = sensitivity.get("lead_authority") or {}
    authorised_lead = bool(lead_authority.get("authorised"))
    favorite_confirmed = dependency_grade == "ROBUST"
    dominant_family = sensitivity.get("dominant_family_if_unstable")
    family_labels = {
        str(item.get("key")): str(item.get("label") or item.get("key"))
        for item in view.get("families") or []
    }
    flip_names = _sensitivity_flip_family_names(view)
    flip_subject = (
        f'{len(flip_names)} famílias ({_natural_list(flip_names)})'
        if len(flip_names) != 1 else flip_names[0]
    ) if flip_names else family_labels.get(
        str(dominant_family), str(dominant_family)
    )
    flip_verb = "podem" if len(flip_names) > 1 else "pode"
    influence_verb = "têm" if len(flip_names) > 1 else "tem"
    if dependency_grade == "CRITICAL_DEPENDENCE":
        direct_read = (
            f"Estimativa central: {preferred_name} {_pct(players[preferred]['probability'])}. "
            f"Favoritismo não confirmado: ao retirar {family_labels.get(str(dominant_family), dominant_family)}, "
            "o lado favorito muda de forma crítica. Não formular decisão operacional."
        )
    elif authorised_lead:
        direct_read = (
            f"Estimativa central: {preferred_name} {_pct(players[preferred]['probability'])}. "
            f"A direção é liderada por {family_labels.get(str(dominant_family), dominant_family)}, "
            "uma família principal com evidência sólida e componentes internos coerentes."
        )
    elif dependency_grade in {"BALANCED_SENSITIVE", "MATERIAL_DEPENDENCE"}:
        direct_read = (
            f"Estimativa central: {preferred_name} {_pct(players[preferred]['probability'])}. "
            f"Leitura {_e('sensível em jogo equilibrado' if dependency_grade == 'BALANCED_SENSITIVE' else 'com dependência material')}: "
            f"{flip_subject} {flip_verb} mudar o lado, mas a previsão permanece visível com incerteza reforçada."
        )
    elif view["model_status"] == "READY_FOR_PROSPECTIVE_SHADOW":
        direct_read = (
            f"O modelo inclina-se para {preferred_name}, mantendo a incerteza "
            "explicitamente visível. A comparação de mercado é posterior e não altera esta leitura."
        )
    else:
        direct_read = (
            "A previsão foi preservada, mas a qualidade disponível ainda não permite "
            "tratá-la como operacionalmente pronta."
        )
    title = f"{players['a']['name']} vs {players['b']['name']}"
    robustness_class = "confirmed" if favorite_confirmed else "unstable"
    robustness_title = {
        "ROBUST": "LEITURA ESTÁVEL",
        "BALANCED_SENSITIVE": "JOGO EQUILIBRADO · LEITURA SENSÍVEL",
        "MATERIAL_DEPENDENCE": "DEPENDÊNCIA MATERIAL DE UMA FAMÍLIA",
        "CRITICAL_DEPENDENCE": "DEPENDÊNCIA CRÍTICA · BLOQUEADO",
    }.get(dependency_grade, "ROBUSTEZ N/D")
    if authorised_lead:
        robustness_title = (
            "LIDERANÇA PRINCIPAL VÁLIDA · "
            + family_labels.get(str(dominant_family), str(dominant_family)).upper()
        )
    robustness_copy = {
        "ROBUST": "Nenhuma família isolada muda o lado favorito.",
        "BALANCED_SENSITIVE": f"{flip_subject} {flip_verb} mudar o lado apenas dentro de uma zona próxima de 50/50.",
        "MATERIAL_DEPENDENCE": f"{flip_subject} {influence_verb} influência material; a faixa de fair odd incorpora essa sensibilidade.",
        "CRITICAL_DEPENDENCE": "Uma família isolada sustenta uma vantagem forte; o jogo fica bloqueado para decisão.",
    }.get(dependency_grade, "Robustez não classificada.")
    if authorised_lead:
        robustness_copy = (
            "A retirada desta família muda o lado favorito, mas a liderança é "
            "aceite porque a evidência é sólida e não depende de um único componente."
        )
    direction_counts = {
        "a": sum(1 for item in view["families"] if item.get("direction") == "a"),
        "b": sum(1 for item in view["families"] if item.get("direction") == "b"),
        "neutral": sum(
            1 for item in view["families"] if item.get("direction") == "neutral"
        ),
    }
    favorite_margin = abs(float(players[preferred]["probability"]) - 0.5)
    global_intensity = (
        "forte" if favorite_margin >= 0.12
        else "moderada" if favorite_margin >= 0.07
        else "ligeira" if favorite_margin >= 0.03
        else "equilibrada"
    )
    preferred_fair = players[preferred]["fair_odd"]
    market_review = view.get("market_review") or {}
    value_side = market_review.get("candidate_side")
    model_side = market_review.get("model_side") or preferred
    central_only_opposite = bool(
        market_review.get("status") == "CENTRAL_ONLY"
        and value_side in {"a", "b"}
        and model_side in {"a", "b"}
        and value_side != model_side
    )
    market_status = market_review.get("status")
    market_heading = (
        "Divergência de mercado"
        if market_status in {"SENSITIVE_EDGE_UNCONFIRMED", "H2H_ONLY_UNCONFIRMED"}
        else "Valor Moneyline"
    )
    if market_status == "SENSITIVE_EDGE_UNCONFIRMED":
        value_copy = (
            f"{players[value_side]['name']} · preço acima da fair, por auditar"
            if value_side in {"a", "b"}
            else "Preço divergente, por auditar"
        )
    elif market_status == "H2H_ONLY_UNCONFIRMED":
        value_copy = f"{players[value_side]['name']} · apoio insuficiente no confronto direto"
    elif market_status == "CONTRARIAN_PRICE_ONLY":
        value_copy = (
            f"Sinal contrarian não confirmado · preço em "
            f"{players[value_side]['name']} sem apoio das famílias"
            if value_side in {"a", "b"}
            else "Sinal contrarian não confirmado"
        )
    elif central_only_opposite:
        value_copy = "Sem valor confirmado no cenário conservador"
    elif value_side in {"a", "b"}:
        conservative_value = _number(market_review.get("conservative_ev_pct"))
        value_measure = (
            f"EV conservador {_signed(conservative_value, '%')}"
            if conservative_value is not None and conservative_value > 0
            else f"apenas EV central {_signed(market_review.get('central_ev_pct'), '%')}"
        )
        value_copy = f"{players[value_side]['name']} · {value_measure}"
    else:
        value_copy = "Sem valor Moneyline confirmado"
    sensitivity_rows = sensitivity.get("scenarios") or []
    sensitive_row = min(
        (
            item for item in sensitivity_rows
            if _number(item.get("probability_model_a_without_family")) is not None
        ),
        key=lambda item: abs(
            float(item["probability_model_a_without_family"]) - 0.5
        ),
        default=None,
    )
    sensitive_copy = robustness_copy
    if favorite_confirmed and sensitive_row:
        family_name = family_labels.get(
            str(sensitive_row.get("family")), str(sensitive_row.get("family"))
        )
        remaining_probability_a = float(
            sensitive_row["probability_model_a_without_family"]
        )
        remaining_probability = (
            remaining_probability_a if preferred == "a"
            else 1.0 - remaining_probability_a
        )
        if remaining_probability < 0.53:
            robustness_class = "unstable"
            robustness_title = "LADO MANTIDO · MARGEM FRÁGIL"
            sensitive_copy = (
                f"Teste de robustez: ao retirar apenas {family_name}, "
                f"{preferred_name} continua à frente, mas por margem curta "
                f"({_pct(remaining_probability)})."
            )
        else:
            sensitive_copy = (
                f"Teste de robustez: ao retirar apenas {family_name}, "
                f"{preferred_name} continua à frente "
                f"({_pct(remaining_probability)})."
            )
    consensus_items = []
    for side in ("a", "b"):
        if direction_counts[side]:
            consensus_items.append(
                f'<div class="consensus-side side-{side}"><strong>{direction_counts[side]}</strong>'
                f'<span>família(s) favorecem<br>{_e(players[side]["name"])}</span></div>'
            )
    if direction_counts["neutral"]:
        consensus_items.append(
            f'<div class="consensus-side neutral"><strong>{direction_counts["neutral"]}</strong>'
            '<span>família(s)<br>neutras</span></div>'
        )
    def hero_player(side: str) -> str:
        player = players[side]
        image = player.get("image_url")
        initials = "".join(
            part[:1] for part in str(player.get("name") or "?").split()[:2]
        ).upper()
        portrait = (
            f'<img src="{_e(image)}" alt="{_e(player.get("name"))}">'
            if image else f'<span>{_e(initials)}</span>'
        )
        odd = _odd((player.get("market") or {}).get("odd"))
        fair = _odd((player.get("fair_odd") or {}).get("central"))
        central_ev = _number((player.get("market") or {}).get("expected_value_pct"))
        conservative_ev = _number(
            (player.get("market") or {}).get("conservative_expected_value_pct")
        )
        review = view.get("market_review") or {}
        review_status = review.get("status")
        review_side = str(review.get("candidate_side") or "")
        components = next((
            (row.get("context_audit") or {}).get("components") or {}
            for row in view["families"] if row.get("key") == "structural_strength"
        ), {})
        rank = _number(components.get(f"current_rank_{side}"))
        position = f"n.º {int(rank)}" if rank and rank > 0 and rank.is_integer() else "N/D"
        value_label = (
            "SEM COTAÇÃO"
            if central_ev is None
            else "EV CONSERVADOR POSITIVO · EM REVISÃO"
            if review_status == "PLAUSIBILITY_REVIEW" and review_side == side
            else "VALOR CONSERVADOR CONFIRMADO"
            if (
                review_status == "CONSERVATIVE_POSITIVE"
                and review_side == side
                and conservative_ev is not None
                and conservative_ev > 0
            )
            else "H2H INSUFICIENTE · NÃO CONFIRMADO"
            if review_status == "H2H_ONLY_UNCONFIRMED" and review_side == side
            else "DIVERGÊNCIA CONTRARIAN · NÃO VALIDADA"
            if (
                review_status == "CONTRARIAN_PRICE_ONLY"
                and str(review.get("contrarian_candidate_side") or review_side)
                == side
            )
            else "EDGE CENTRAL NÃO CONFIRMADO"
            if central_ev is not None and central_ev > 0
            else "SEM EDGE POSITIVO"
        )
        return f'''<div class="hero-player side-{side}"><div class="portrait">{portrait}</div>
          <div><h1>{_e(player['name'])}</h1><small>Ranking {_e(view['tour'])} · {position}</small>
          <b>{_pct(player['probability'])} Fenzobot</b>
          <small>Fair {fair} · Mercado {odd}</small><em>{value_label}</em></div></div>'''
    return f"""<!doctype html>
<html lang="pt-PT">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>{_e(title)} · {_e(release_label)}</title>
  <style>
    :root{{--ink:#eef7ff;--muted:#8ba9c4;--panel:#0c2035;--panel2:#102a45;--line:#244866;
      --cyan:#43d9d0;--blue:#55a7ff;--orange:#ff9b55;--red:#ff6475;--navy:#061522;--gold:#ffc857}}
    *{{box-sizing:border-box}} body{{margin:0;background:radial-gradient(circle at 15% 0,#113354 0,#061522 42%);
      color:var(--ink);font:15px/1.45 Inter,Segoe UI,Arial,sans-serif}}
    .shell{{max-width:1180px;margin:auto;padding:28px 18px 70px}} .topline{{display:flex;gap:12px;align-items:center;
      justify-content:space-between;margin-bottom:18px}} .brand{{font-weight:900;letter-spacing:.16em;color:var(--cyan)}}
    .shadow-badge,.market-badge{{border:1px solid var(--gold);color:var(--gold);border-radius:14px;padding:7px 11px;
      font-size:11px;font-weight:800;letter-spacing:.09em}} .hero,.section{{background:linear-gradient(145deg,rgba(16,42,69,.96),rgba(8,27,45,.96));
      border:1px solid var(--line);border-radius:22px;box-shadow:0 18px 50px #0005}}
    .hero{{padding:26px}} .context{{text-align:center;color:var(--muted);text-transform:uppercase;letter-spacing:.09em;font-size:12px}}
    .versus{{display:grid;grid-template-columns:1fr auto 1fr;gap:18px;align-items:center;margin-top:8px}}
    .versus h1{{font-size:clamp(23px,4vw,40px);line-height:1.05;margin:8px 0}} .versus .right{{text-align:right}}
    .hero-player{{display:flex;gap:15px;align-items:center}}.hero-player.side-b{{flex-direction:row-reverse;text-align:right}}
    .hero-player small,.hero-player b{{display:block}}.hero-player small{{color:var(--muted)}}
    .hero-player em{{display:inline-block;margin-top:5px;padding:4px 7px;border-radius:999px;background:#173956;color:var(--cyan);font-size:9px;font-style:normal;font-weight:900;letter-spacing:.06em}}
    .portrait{{width:76px;height:76px;flex:0 0 76px;border-radius:50%;overflow:hidden;border:3px solid var(--blue);display:grid;place-items:center;background:#173956;font-weight:900;font-size:22px}}
    .side-b .portrait{{border-color:var(--orange)}}.portrait img{{width:100%;height:100%;object-fit:cover}}
    .vs{{color:var(--muted);font-weight:900;font-size:20px}} .summary{{margin:18px 0 0;border-top:1px solid var(--line);
      padding-top:17px;display:flex;gap:14px;justify-content:space-between;align-items:center}}
    .summary strong{{font-size:18px}} .summary span{{color:var(--muted)}} .section{{margin-top:18px;padding:24px}}
    .section-head{{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:18px}}
    .eyebrow{{color:var(--cyan);font-weight:900;letter-spacing:.12em;font-size:12px}} h2,h3,p{{margin-top:0}}
    .pricing-grid{{display:grid;grid-template-columns:1fr 1fr;gap:16px}} .player-card{{border:1px solid var(--line);
      border-top:4px solid var(--blue);border-radius:16px;padding:20px;background:#0b2137}} .player-card.side-b{{border-top-color:var(--orange)}}
    .player-side{{font-size:10px;letter-spacing:.14em;color:var(--muted);font-weight:900}} .player-card h2{{margin:6px 0}}
    .probability{{font-size:42px;font-weight:950;letter-spacing:-.04em}} .interval{{color:var(--muted);margin-bottom:18px}}
    .stress-interval{{color:#d7b56d;font-size:11px;margin:-11px 0 17px;padding:7px 9px;border-left:2px solid var(--gold);background:#2b271b}}
    .player-grid{{display:grid;grid-template-columns:1fr 1fr;gap:8px}} .player-grid div{{padding:12px;background:#132f4d;border-radius:10px}}
    .player-grid span,.ev-row span{{display:block;color:var(--muted);font-size:11px}} .player-grid strong{{font-size:18px}}
    .positive strong{{color:var(--cyan)}} .negative strong{{color:#b8c9d8}} .ev-row{{display:flex;gap:18px;margin-top:12px}}
    .ml-history{{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:14px}}.ml-history>div{{padding:12px;background:#091b2c;border-radius:10px}}
    .ml-history span,.ml-history small{{display:block;color:var(--muted);font-size:10px}}.ml-history b{{display:block;margin:3px 0;font-size:16px}}
    .sample-badge{{display:inline-block;margin:3px 0 5px;padding:3px 7px;border-radius:999px;font-size:9px;font-style:normal;font-weight:900;letter-spacing:.06em}}
    .sample-badge.small{{background:#452936;color:#ffb3bd}}.sample-badge.trend{{background:#463b1e;color:#ffd875}}
    .sample-badge.usable{{background:#123d39;color:#69e4d6}}.sample-badge.unavailable{{background:#25384a;color:#9eb2c5}}
    .market-badge small{{display:block;color:var(--muted);font-size:9px;letter-spacing:0;margin-top:2px}}
    .decision-strip{{display:grid;grid-template-columns:repeat(3,1fr);gap:9px;margin-top:15px}}.decision-strip>div{{padding:12px 14px;border-radius:12px;background:#102a45;border:1px solid var(--line)}}
    .decision-strip span,.decision-strip b{{display:block}}.decision-strip span{{color:var(--muted);font-size:10px;text-transform:uppercase;letter-spacing:.08em}}.decision-strip b{{font-size:16px;margin-top:3px}}
    .robustness{{margin-top:9px;padding:10px 13px;border-radius:10px;border:1px solid var(--cyan);background:#0a2b35;font-size:12px}}
    .robustness.unstable{{border-color:var(--gold);background:#322914}}.robustness b{{display:block;letter-spacing:.08em}}.robustness span{{color:#c8d8e7}}
    .consensus{{display:grid;grid-template-columns:minmax(220px,1.4fr) repeat(3,minmax(130px,1fr));gap:9px;margin-top:13px}}
    .consensus-summary,.consensus-side{{padding:12px 14px;border-radius:12px;background:#102a45;border:1px solid var(--line)}}
    .consensus-summary b,.consensus-summary span,.consensus-side strong,.consensus-side span{{display:block}}
    .consensus-summary span,.consensus-side span{{color:var(--muted);font-size:11px}}.consensus-side strong{{font-size:24px}}
    .consensus-side.side-a{{border-color:var(--blue)}}.consensus-side.side-b{{border-color:var(--orange)}}
    .market-note{{margin-top:14px;padding:13px 15px;border-left:3px solid var(--gold);background:#152a3d;color:#c8d8e7}}
    .plausibility-alert{{margin-top:14px;padding:15px 18px;border:1px solid var(--red);border-radius:12px;background:#361c2a}}
    .plausibility-alert b,.plausibility-alert span{{display:block}}.plausibility-alert b{{color:#ff9aa6;letter-spacing:.08em}}
    .review-lead{{display:grid;grid-template-columns:2fr 1fr 1fr;gap:10px;margin-bottom:14px}}.review-lead>div{{padding:14px;background:#132f4d;border-radius:11px}}
    .review-lead .review-no-ml{{grid-column:1/-1}}
    .review-lead b,.review-lead strong{{display:block;font-size:21px}}.review-lead span{{color:var(--muted);font-size:11px}}
    .review-grid{{display:grid;grid-template-columns:minmax(250px,.8fr) minmax(0,2fr);gap:14px}}.review-card{{background:#0b2137;border:1px solid var(--line);border-radius:16px;padding:18px}}
    .handicap-card{{grid-column:1/-1}}
    .review-type{{color:var(--cyan);font-size:10px;font-weight:900;letter-spacing:.12em}}.review-big{{font-size:38px;font-weight:950}}
    .review-card p,.line-card small{{color:var(--muted)}}.price-zone,.line-zone{{margin-top:12px;padding:10px;background:#132f4d;border-radius:9px}}
    .price-zone span,.line-zone span{{display:block;color:var(--muted);font-size:9px;letter-spacing:.08em}}.price-zone b,.line-zone b{{font-size:16px}}
    .line-grid{{display:grid;grid-template-columns:repeat(4,minmax(175px,1fr));gap:9px;margin-top:12px}}.line-card{{padding:13px;background:#102a45;border:1px solid #285171;border-radius:11px}}
    .line-card strong,.line-card small{{display:block}}.line-card strong{{font-size:17px;line-height:1.2}}.line-name{{font-weight:950;font-size:23px;margin-bottom:7px;color:var(--cyan)}}.line-intro{{color:var(--muted);margin:8px 0 0}}
    .all-lines{{margin-top:14px}}.all-lines summary,.family-detail summary{{color:var(--cyan);font-weight:800}}.full-lines{{grid-template-columns:repeat(4,minmax(0,1fr))}}
    .review-empty{{padding:20px;border:1px dashed #54718a;border-radius:14px;color:var(--muted)}}
    .quality{{display:grid;grid-template-columns:160px 1fr;gap:20px;align-items:center}} .ring{{width:140px;height:140px;border-radius:50%;
      display:grid;place-content:center;text-align:center;background:conic-gradient(var(--cyan) {float(coverage_pct):.1f}%,#16334d 0);
      position:relative}} .ring:after{{content:"";position:absolute;inset:12px;border-radius:50%;background:#0b2137}}
    .ring strong,.ring small{{position:relative;z-index:1}} .ring strong{{font-size:30px}} .quality-copy p{{color:var(--muted)}}
    .family-row{{display:grid;grid-template-columns:minmax(210px,1fr) minmax(240px,2fr) 88px;gap:16px;align-items:center;
      padding:14px 0;border-bottom:1px solid #1b3a55}} .family-row:last-child{{border-bottom:0}} .family-copy small,
    .family-result small{{display:block;color:var(--muted);font-size:11px}} .family-scale{{height:18px;position:relative;background:#091b2c;border-radius:9px}}
    .axis{{position:absolute;left:50%;top:0;bottom:0;width:1px;background:#66829b}} .bar{{position:absolute;top:4px;height:10px;width:calc(var(--strength)/2);border-radius:6px}}
    .bar.a{{right:50%;background:var(--blue)}} .bar.b{{left:50%;background:var(--orange)}} .bar.neutral{{left:50%;width:2px;background:#66829b}}
    .grade-partial .bar{{background-image:repeating-linear-gradient(45deg,#ffffff22 0 4px,transparent 4px 8px)}}
    .grade-unavailable{{opacity:.55}} .grade-observed_neutral .family-scale{{opacity:.6}}
    .family-result{{text-align:right;font-weight:900}} .family-result.a{{color:var(--blue)}} .family-result.b{{color:var(--orange)}}
    .family-detail{{margin:0 0 8px;padding:10px 0 13px;border-top:0;border-bottom:1px solid #1b3a55}}.factor-table{{display:grid;gap:6px;margin-top:10px}}
    .factor-row{{display:grid;grid-template-columns:minmax(210px,1.4fr) minmax(150px,1fr) minmax(180px,1fr) 130px;gap:12px;padding:10px;background:#091b2c;border-radius:8px;align-items:center}}
    .factor-row b{{font-size:12px}}.factor-row small{{color:var(--muted);font-size:10px}}.factor-visual{{height:9px;border-radius:8px;background:#173956;overflow:hidden}}
    .factor-fill{{display:block;height:100%;width:var(--factor-width);background:var(--blue);border-radius:8px}}.factor-b .factor-fill{{background:var(--orange)}}
    .factor-a b{{color:var(--blue)}}.factor-b b{{color:var(--orange)}}.factor-missing{{opacity:.62}}
    .context-grid{{display:grid;grid-template-columns:repeat(2,1fr);gap:7px;margin-top:9px}}.context-grid div{{padding:9px;background:#132f4d;border-radius:8px}}
    .context-grid span,.context-grid b{{display:block;font-size:11px}}.context-grid span{{color:var(--muted)}}.family-detail-empty{{color:var(--muted)}}
    .h2h-history{{margin-top:10px;border:1px solid #213f58;border-radius:12px;overflow:hidden;background:#091927}}
    .h2h-history-head{{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:11px 13px;border-bottom:1px solid #213f58}}
    .h2h-history-head div b,.h2h-history-head div strong{{display:block}}.h2h-history-head div b{{font-size:12px}}.h2h-history-head div strong{{margin-top:3px;color:#fff;font-size:16px}}.h2h-history-head span{{color:var(--muted);font-size:10px}}
    .tier-credit-history{{margin-top:10px;border:1px solid #213f58;border-radius:12px;overflow:hidden;background:#091927}}
    .tier-credit-note{{margin:0;padding:10px 13px;color:var(--muted);font-size:11px;border-bottom:1px solid #19354d}}
    .tier-credit-grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1px;background:#19354d}}
    .tier-credit-player{{padding:12px;background:#091927}}.tier-credit-player-head{{display:grid;grid-template-columns:1fr auto;gap:2px 10px;margin-bottom:9px}}
    .tier-credit-player-head b{{font-size:14px}}.tier-credit-player-head strong{{color:var(--cyan);font-size:16px}}.tier-credit-player-head small{{grid-column:1/-1;color:var(--muted)}}
    .tier-credit-match{{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:10px;padding:8px 0;border-top:1px solid #173249}}
    .tier-credit-match b,.tier-credit-match small{{display:block}}.tier-credit-match b{{font-size:11px}}.tier-credit-match small{{margin-top:2px;color:var(--muted);font-size:9px}}
    .tier-credit-match>span{{text-align:right;color:#fff;font-size:10px}}.tier-credit-match>span small{{white-space:nowrap}}
    .h2h-match{{display:grid;grid-template-columns:110px 1fr auto;align-items:center;gap:12px;padding:10px 13px;border-bottom:1px solid #173048;border-left:4px solid var(--muted)}}
    .h2h-match:last-child{{border-bottom:0}}.h2h-match div b,.h2h-match div small{{display:block}}.h2h-match div b{{font-size:12px}}.h2h-match div small{{margin-top:2px;color:var(--muted);font-size:10px}}
    .h2h-match strong{{font-size:12px;text-align:right}}.h2h-surface{{padding:4px 7px;border-radius:999px;text-align:center;font-size:9px;font-weight:800;letter-spacing:.04em}}
    .h2h-match.h2h-excluded{{opacity:.58;border-left-style:dashed}}
    .h2h-hard-outdoor{{border-left-color:#3f9cff}}.h2h-hard-outdoor .h2h-surface{{color:#b9ddff;background:#174c75}}
    .h2h-hard-indoor{{border-left-color:#9b7cff}}.h2h-hard-indoor .h2h-surface{{color:#ded2ff;background:#463679}}
    .h2h-clay{{border-left-color:#e88248}}.h2h-clay .h2h-surface{{color:#ffd5bd;background:#713a20}}
    .h2h-grass{{border-left-color:#64c97b}}.h2h-grass .h2h-surface{{color:#d5ffde;background:#245d32}}
    .h2h-unknown{{border-left-color:#73879a}}.h2h-unknown .h2h-surface{{color:#d5e0e8;background:#354451}}
    .family-view-head{{display:flex;align-items:center;justify-content:space-between;gap:14px;margin:12px 0 8px;color:var(--muted);font-size:11px}}
    .family-view-toggle{{display:flex;align-items:center;gap:8px}}.family-view-switch{{position:relative;width:44px;height:24px;flex:0 0 auto}}
    .family-view-switch input{{position:absolute;opacity:0;pointer-events:none}}.family-view-switch>span{{position:absolute;inset:0;border:1px solid var(--line);border-radius:999px;background:#132f4d;cursor:pointer;transition:.2s}}
    .family-view-switch>span:before{{content:"";position:absolute;width:18px;height:18px;left:2px;top:2px;border-radius:50%;background:#fff;transition:.2s;box-shadow:0 2px 5px #0008}}
    .family-view-switch input:checked+span{{background:#205f89;border-color:var(--cyan)}}.family-view-switch input:checked+span:before{{transform:translateX(20px)}}
    .family-view-switch input:focus-visible+span{{outline:2px solid var(--cyan);outline-offset:2px}}
    .family-xray-view{{display:none;margin-top:10px;padding:14px;border:1px solid #213f58;border-radius:12px;background:#07121c}}
    .family-detail.xray-mode .family-simple-view{{display:none}}.family-detail.xray-mode .family-xray-view{{display:block}}
    .xray-players{{display:grid;grid-template-columns:1fr auto 1fr;gap:12px;margin-bottom:12px;color:var(--muted);font-size:10px;text-align:center}}
    .xray-players b:first-child{{color:var(--blue);text-align:left}}.xray-players b:last-child{{color:var(--orange);text-align:right}}
    .xray-lines{{position:relative}}.xray-row{{position:relative;padding:8px 0 11px;border-bottom:1px solid #173048}}.xray-row:last-of-type{{border-bottom:0}}
    .xray-row-head{{display:flex;justify-content:space-between;gap:10px;margin-bottom:6px;font-size:12px}}.xray-row-head b{{font-size:11px}}
    .xray-a .xray-row-head b{{color:var(--blue)}}.xray-b .xray-row-head b{{color:var(--orange)}}.xray-missing{{opacity:.42}}
    .xray-track{{height:22px;position:relative;border-radius:6px;background:#101f2b;overflow:hidden}}.xray-axis{{position:absolute;left:50%;top:0;bottom:0;width:1px;background:#ffffff55;z-index:2}}
    .xray-fill{{position:absolute;top:0;bottom:0;width:var(--xray-width)}}.xray-fill.a{{right:50%;background:var(--blue)}}.xray-fill.b{{left:50%;background:var(--orange)}}
    .xray-track small{{position:absolute;z-index:4;left:50%;top:50%;transform:translate(-50%,-50%);padding:2px 6px;border-radius:5px;background:#06111bd9;color:#dcecff;font-size:9px;white-space:nowrap}}
    .xray-trace{{position:absolute;inset:0;width:100%;height:100%;overflow:visible;pointer-events:none;z-index:5}}.xray-trace path{{fill:none;stroke:#d9f7ff;stroke-width:2;stroke-linecap:round;filter:drop-shadow(0 0 4px #78cfff)}}
    .xray-trace circle{{fill:#f6fdff;stroke:#20394a;stroke-width:1.5}}
    details{{margin-top:18px;border-top:1px solid var(--line);padding-top:14px}} summary{{cursor:pointer;color:var(--muted)}}
    .foot{{color:var(--muted);text-align:center;margin-top:18px;font-size:12px}}
    @media(max-width:980px){{.line-grid{{grid-template-columns:repeat(2,minmax(0,1fr))}}.review-grid{{grid-template-columns:1fr}}
      .handicap-card{{grid-column:auto}}.factor-row{{grid-template-columns:minmax(180px,1.3fr) minmax(130px,1fr) minmax(150px,1fr)}}.factor-row>:last-child{{grid-column:2/-1}}}}
    @media(max-width:760px){{.pricing-grid{{grid-template-columns:1fr}}.quality{{grid-template-columns:1fr}}.ring{{margin:auto}}
      .family-row{{grid-template-columns:1fr}}.family-result{{text-align:left}}.versus{{grid-template-columns:1fr;text-align:center}}
      .versus .right{{text-align:center}}.hero-player,.hero-player.side-b{{flex-direction:column;text-align:center}}.vs{{display:none}}.summary{{display:block}}.player-grid{{grid-template-columns:1fr}}
      .consensus,.decision-strip,.review-lead,.review-grid,.line-grid,.ml-history,.context-grid,.factor-row,.tier-credit-grid{{grid-template-columns:1fr}}.family-view-head{{align-items:flex-start;flex-direction:column}}.family-view-toggle{{align-self:flex-end}}.h2h-match,.tier-credit-match{{grid-template-columns:1fr}}.h2h-match strong,.tier-credit-match>span{{text-align:left}}}}
  </style>
</head>
<body><main class="shell">
  <div class="topline"><div class="brand">FENZOBOT · {_e(release_label)}</div><div class="shadow-badge">SHADOW · SEM DECISÃO</div></div>
  <section class="hero">
    <div class="context">{_e(view['tour'])} · {_e(view['tier'])} · {_e(view['tournament_name'])} · {_e(view['round_stage'])} · {_e(view['surface_context'])} · {_e(view['commence_time'])}</div>
    <div class="versus">{hero_player('a')}<div class="vs">VS</div>{hero_player('b')}</div>
    <div class="summary"><div><strong>LEITURA DIRETA</strong><br><span>{_e(direct_read)}</span></div>
      <div class="market-badge">{benchmark_badge}<small>{benchmark_meta}</small></div></div>
    <div class="decision-strip">
      <div><span>Favorito do modelo</span><b>{_e(preferred_name)} · {_pct(players[preferred]['probability'])}</b></div>
      <div><span>Faixa justa do favorito</span><b>{_odd(preferred_fair['lower'])}–{_odd(preferred_fair['upper'])}</b></div>
      <div><span>{_e(market_heading)}</span><b>{_e(value_copy)}</b></div>
    </div>
    <div class="robustness {robustness_class}"><b>{robustness_title}</b><span>{_e(sensitive_copy)}</span></div>
    <div class="consensus"><div class="consensus-summary"><b>Vantagem global {_e(global_intensity)}</b>
      <span>A direção conta; a intensidade de cada família determina quanto pesa.</span></div>{''.join(consensus_items)}</div>
  </section>
  <section class="section">
    <div class="section-head"><div><div class="eyebrow">NÚCLEO DE PRICING</div><h2>Probabilidade e fair odd independentes</h2></div></div>
    <div class="pricing-grid">{_player_card('a', players['a'], view.get('calibration_bin_sample'))}{_player_card('b', players['b'], view.get('calibration_bin_sample'))}</div>
    <div class="market-note"><b>Mercado observado apenas depois da previsão.</b> {_e(market_copy)}</div>
    {plausibility_html}
  </section>
  {_market_review_html(view)}
  <section class="section">
    <div class="section-head"><div><div class="eyebrow">QUALIDADE DA EVIDÊNCIA</div><h2>O que foi realmente medido</h2></div></div>
    <div class="quality"><div class="ring"><strong>{float(coverage_pct):.0f}%</strong><small>{measured}/{total} avaliadas</small></div>
      <div class="quality-copy"><h3>{_e(view['quality_label'])}</h3><p>{_e(view['model_status_label'])}</p>
      <p><b>{solid} sólida(s)</b> · <b>{partial} parcial(is)</b> · {neutral} consultada(s) sem ocorrência · {unavailable} indisponível(is). Uma consulta sem ocorrência conta como cobertura, mas vale zero no índice.</p>
      <p>Bin histórico de calibração: <b>{_e(view['calibration_bin_sample'])} casos</b>. Evidência parcial alarga a incerteza; dados em falta nunca são tratados como empate.</p></div></div>
  </section>
  <section class="section">
    <div class="section-head"><div><div class="eyebrow">MAPA DAS FAMÍLIAS</div><h2>Direção e contributo para a previsão</h2></div></div>
    {''.join(families)}
    <div class="market-note">As barras mostram a força relativa dentro de cada família. Ao abrir uma família, o relatório identifica em linguagem simples que fator favorece cada jogador e com que intensidade.</div>
  </section>
  <p class="foot">Modelo em validação prospetiva · o mercado nunca entra na probabilidade Fenzobot · sem entrada automática.</p>
</main>{_family_xray_script()}</body></html>"""


def render_index_html(views: list[Mapping[str, Any]]) -> str:
    release_label = (
        views[0].get("global_release_id") if views else None
    ) or "CONTEXTUAL V2"
    cards = []
    for view in views:
        a = view["players"]["a"]
        b = view["players"]["b"]
        filename = f"report-{view['observation_id']}.html"
        cards.append(f"""
        <a class="card" href="{_e(filename)}"><small>{_e(view['tour'])} · {_e(view['tier'])}</small>
          <h2>{_e(a['name'])}<span>vs</span>{_e(b['name'])}</h2>
          <div><b>{_pct(a['probability'])}</b><i>{'mercado congelado' if view['market']['available'] else 'mercado N/D'}</i><b>{_pct(b['probability'])}</b></div>
          <p>{_e(view['quality_label'])}</p></a>""")
    return f"""<!doctype html><html lang="pt-PT"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>Fenzobot · {_e(release_label)}</title><style>
    body{{margin:0;background:#061522;color:#eef7ff;font:15px Inter,Segoe UI,Arial,sans-serif}}main{{max-width:1120px;margin:auto;padding:35px 18px}}
    h1{{font-size:38px}}header p,.card p,.card small{{color:#8ba9c4}}.notice{{padding:14px 16px;border:1px solid #ffc857;border-radius:12px;color:#ffc857}}
    .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));gap:14px;margin-top:22px}}.card{{display:block;color:inherit;text-decoration:none;
    background:#0c2035;border:1px solid #244866;border-radius:16px;padding:18px;transition:.15s}}.card:hover{{transform:translateY(-2px);border-color:#43d9d0}}
    .card h2{{font-size:19px;display:flex;flex-direction:column;gap:3px}}.card h2 span{{color:#8ba9c4;font-size:11px;text-transform:uppercase}}
    .card div{{display:flex;justify-content:space-between;align-items:center}}.card b{{font-size:23px}}.card i{{font-size:10px;color:#43d9d0}}
    </style></head><body><main><header><small>FENZOBOT · {_e(release_label)}</small><h1>Novo relatório contextual</h1>
    <p>Previews construídos exclusivamente a partir das previsões congeladas. Nenhuma página abaixo cria PAPER, GREEN ou decisão.</p></header>
    <div class="notice">SHADOW PREVIEW ONLY · mercado observado posteriormente e nunca usado para formar a fair odd.</div>
    <section class="grid">{''.join(cards) or '<p>Sem observações disponíveis.</p>'}</section></main></body></html>"""
