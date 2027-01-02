import json
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import build_contextual_shadow_report_preview_v2 as runner
from src import contextual_shadow_report_v2 as report


def test_family_impact_labels_expose_the_new_low_intensity_grades():
    assert report._impact_label("MINIMAL") == "residual"
    assert report._impact_label("VERY_SLIGHT") == "muito ligeiro"
    assert report._impact_label("SLIGHT") == "ligeiro"


def test_h2h_card_separates_factual_strength_from_price_impact():
    prediction = observation()
    h2h = prediction["contextual_shadow"]["families"][1]
    h2h.update({
        "probability_model_a": 0.69,
        "impact_pp_model_a": 2.4,
        "impact_intensity": "SLIGHT",
        "evidence_intensity": "STRONG",
        "data_state": "OBSERVED",
    })
    html = report.render_report_html(report.build_report_view_model(prediction))
    assert "H2H factual forte · impacto no preço ligeiro" in html


def test_recent_tier_credit_is_named_plainly_and_lists_contributing_wins():
    prediction = observation()
    recent = prediction["contextual_shadow"]["families"][0]
    recent["internal_trace"] = {
        "intercept": 0.0,
        "features": [{
            "key": "contextual_recent_tier_win_credit_v7",
            "logit_contribution": -0.25,
            "missing_logit_contribution": 0.0,
            "missing": False,
        }],
    }
    recent["context_audit"] = {"tier_win_credit": {
        "a_sample": 2, "b_sample": 3,
        "a_credit": 0.25, "b_credit": 0.40,
        "a_ledger": [{
            "event_date": "2026-11-10", "tournament": "Paris Masters",
            "round": "QF", "opponent": "Player B", "won": True,
            "competition_level": "M", "category_points": 1000,
            "recency_weight": 0.8, "weighted_credit": 0.4,
        }],
        "b_ledger": [{
            "event_date": "2026-11-18", "tournament": "ATP Finals",
            "round": "RR", "opponent": "Player A", "won": True,
            "competition_level": "F", "category_points": 2000,
            "recency_weight": 0.95, "weighted_credit": 0.95,
        }],
    }}
    html = report.render_report_html(report.build_report_view_model(prediction))
    assert "Crédito das vitórias pela categoria" in html
    assert "Qualidade das vitórias ajustada ao nível" not in html
    assert "Paris Masters" in html
    assert "ATP Finals" in html
    assert "vs Player B" in html
    assert "derrotas valem zero" in html
    assert "2 jogos no denominador" in html


def observation():
    return {
        "schema_version": 2,
        "observation_id": "obs-1",
        "canonical_match_instance_id": "match-1",
        "tour": "atp",
        "tier": "ATP 500",
        "commence_time_utc": "2026-11-05T10:00:00+00:00",
        "analyzed_at_utc": "2026-11-04T10:00:00+00:00",
        "players": {
            "a": {"id": 1, "name": "alpha player"},
            "b": {"id": 2, "name": "beta player"},
        },
        "competition": {
            "tournament_name": "Test Open",
            "round_stage": "LATE_STAGES",
            "surface": "Hard",
        },
        "contextual_shadow": {
            "model_version": "contextual-family-shadow-v2",
            "configuration_fingerprint": "fingerprint",
            "probability_model_a": 0.62,
            "probability_model_b": 0.38,
            "probability_interval_90_model_a": [0.54, 0.69],
            "fair_odd_model_a": {
                "central": 1.6129, "lower_odd": 1.4493, "upper_odd": 1.8519,
            },
            "fair_odd_model_b": {
                "central": 2.6316, "lower_odd": 2.1739, "upper_odd": 3.2258,
            },
            "families": [
                {
                    "key": "recent_form", "label": "Forma recente ajustada",
                    "probability_model_a": 0.66, "logit_contribution": 0.21,
                    "data_state": "OBSERVED",
                },
                {
                    "key": "matchup_h2h", "label": "Matchup e confronto direto",
                    "probability_model_a": None, "logit_contribution": 0.0,
                    "data_state": "OBSERVED_NONE",
                },
            ],
            "family_coverage": {"observed": 4, "total": 5, "pct": 80.0},
            "surface_context": "hard_indoor",
            "quality_group": "PRIMARY_READY_SECONDARY_GAPS",
            "status": "READY_FOR_PROSPECTIVE_SHADOW",
            "reason_codes": [],
            "calibration_bin_sample": 150,
            "interval_source": "PRIMARY_READY_SECONDARY_GAPS",
            "extrapolation": False,
            "market_used": False,
            "production_effect": False,
        },
        "paper_eligible": False,
        "green_eligible": False,
    }


def market():
    return {
        "observation_id": "obs-1",
        "model_version": "contextual-family-shadow-v2",
        "first_valid_quote_frozen": True,
        "production_effect": False,
        "odds": {"a": 1.9, "b": 2.0},
        "market_probability_devig": {"a": 0.51282051, "b": 0.48717949},
        "overround": 0.02631579,
        "bookmaker": "Test Book",
        "source": "Independent Test Market",
        "captured_at_utc": "2026-11-04T11:00:00+00:00",
    }


def handicap_evidence():
    def line(value):
        return {
            "line": value,
            "total": {"cover": 45, "push": 0, "miss": 35},
            "wins": {"cover": 36, "push": 0, "miss": 4},
            "losses": {"cover": 9, "push": 0, "miss": 31},
        }

    return {
        "observation_id": "obs-1",
        "model_version": "contextual-family-shadow-v2",
        "configuration_fingerprint": "fingerprint",
        "production_effect": False,
        "evidence_version": "contextual-shadow-handicap-evidence-v2.0",
        "handicap_evidence": {
            "format": "bo3",
            "players": {
                "a": {
                    "lines": {
                        "-2": line(-2.0),
                        "-2.5": line(-2.5),
                        "-3": line(-3.0),
                        "-3.5": line(-3.5),
                    },
                },
                "b": {"lines": {}},
            },
        },
    }


def moneyline_evidence():
    player = {
        "general": {
            "all": {"sample": 30, "wins": 19, "win_rate_pct": 63.3},
            "bo3": {"sample": 25, "wins": 16, "win_rate_pct": 64.0},
            "bo5": {"sample": 5, "wins": 3, "win_rate_pct": 60.0},
        },
        "buckets": {
            "1.81-2.00": {
                "all": {"sample": 8, "wins": 5, "win_rate_pct": 62.5},
                "bo3": {"sample": 7, "wins": 5, "win_rate_pct": 71.4},
                "bo5": {"sample": 1, "wins": 0, "win_rate_pct": 0.0},
            },
        },
        "source": "frozen-test",
        "odds_basis": "provider_pair",
    }
    return {
        "observation_id": "obs-1",
        "model_version": "contextual-family-shadow-v2",
        "configuration_fingerprint": "fingerprint",
        "production_effect": False,
        "moneyline_evidence": {
            "players": {"a": player, "b": player},
        },
    }


class ContextualShadowReportTests(unittest.TestCase):
    def test_isolated_h2h_is_not_enough_to_confirm_opposing_price(self):
        prediction = observation()
        shadow = prediction["contextual_shadow"]
        shadow.update(probability_model_a=.571, probability_model_b=.429,
                      probability_interval_90_model_a=[.518, .609])
        recent, h2h = shadow["families"]
        recent["impact_pp_model_a"] = 5.4
        h2h.update(impact_pp_model_a=-1.2, data_state="OBSERVED")
        quote = {**market(), "odds": {"a": 1.48, "b": 2.62},
                 "market_probability_devig": {"a": .60, "b": .40}}
        for n in (1, 0, None, True):
            with self.subTest(competitive=n):
                h2h["context_audit"] = {"raw_matches": 6, "eligible_matches": n}
                original = copy.deepcopy(prediction)
                view = report.build_report_view_model(prediction, quote)
                review = view["market_review"]
                self.assertEqual(review["status"], "H2H_ONLY_UNCONFIRMED")
                self.assertGreater(review["conservative_ev_pct"], 0)
                self.assertIsNone(review["handicap"])
                self.assertIsNone(review["moneyline"])
                html = report.render_report_html(view)
                self.assertIn("H2H INSUFICIENTE", html)
                self.assertNotIn("VALOR CONSERVADOR CONFIRMADO", html)
                self.assertEqual(prediction, original)
        h2h["context_audit"]["eligible_matches"] = 2
        self.assertEqual(report.build_report_view_model(prediction, quote)
                         ["market_review"]["status"], "CONSERVATIVE_POSITIVE")
        h2h["context_audit"]["eligible_matches"] = 1
        recent["impact_pp_model_a"] = -2.0
        self.assertEqual(report.build_report_view_model(prediction, quote)
                         ["market_review"]["status"], "CONSERVATIVE_POSITIVE")

    def test_contract_is_explicitly_non_operational(self):
        contract = report.load_report_contract()
        self.assertEqual(contract["mode"], "SHADOW_PREVIEW_ONLY")
        self.assertTrue(contract["rules"]["market_must_not_enter_model_probability"])
        self.assertTrue(contract["rules"]["handicap_requires_own_line_probability"])
        self.assertTrue(contract["rules"]["no_betting_recommendation"])

    def test_view_model_joins_market_without_recalculating_prediction(self):
        view = report.build_report_view_model(observation(), market())
        self.assertEqual(view["players"]["a"]["probability"], 0.62)
        self.assertAlmostEqual(
            view["players"]["a"]["market"]["probability_edge_pp"],
            10.717949,
        )
        self.assertFalse(view["market"]["used_for_prediction"])
        self.assertFalse(view["isolation"]["paper_eligible"])
        self.assertFalse(view["isolation"]["published_as_operational_report"])
        self.assertEqual(view["tournament_name"], "Test Open")
        self.assertEqual(view["round_stage"], "Fases finais")
        self.assertEqual(
            view["market"]["plausibility"]["status"],
            "OUTSIDE_MODEL_INTERVAL",
        )
        self.assertTrue(
            view["market"]["plausibility"]["requires_manual_review"]
        )

    def test_wta_finals_round_eight_is_displayed_as_group_stage(self):
        prediction = copy.deepcopy(observation())
        prediction["tour"] = "wta"
        prediction["tier"] = "Championships"
        prediction["competition"].update({
            "tournament_name": "WTA Finals - Indian Wells",
            "round_id": 8,
            "round_stage": "ROUND_UNRESOLVED",
        })
        view = report.build_report_view_model(prediction)
        self.assertEqual(
            view["round_stage"], "Fase de grupos · inferida pelo torneio"
        )

    def test_missing_market_remains_not_available(self):
        view = report.build_report_view_model(observation())
        self.assertFalse(view["market"]["available"])
        self.assertIsNone(view["players"]["a"]["market"]["odd"])
        self.assertIsNone(
            view["players"]["a"]["market"]["probability_edge_pp"]
        )

    def test_observed_none_is_visible_and_not_treated_as_missing_vote(self):
        view = report.build_report_view_model(observation(), market())
        h2h = next(row for row in view["families"] if row["key"] == "matchup_h2h")
        self.assertEqual(h2h["data_state_label"], "Consultado · sem ocorrências")
        self.assertEqual(h2h["direction"], "neutral")
        self.assertEqual(h2h["relative_contribution_pct"], 0.0)

    def test_confirmed_outcome_is_joined_for_validation_only(self):
        outcome = {"observation_id": "obs-1", "winner_side": "b"}
        view = report.build_report_view_model(observation(), market(), outcome)
        self.assertTrue(view["outcome"]["available"])
        self.assertEqual(view["outcome"]["winner_side"], "b")
        self.assertFalse(view["isolation"]["production_effect"])

    def test_html_is_visual_but_contains_no_operational_call_to_action(self):
        html = report.render_report_html(
            report.build_report_view_model(observation(), market())
        )
        self.assertIn("NÚCLEO DE PRICING", html)
        self.assertIn("MAPA DAS FAMÍLIAS", html)
        self.assertIn("SHADOW · SEM DECISÃO", html)
        self.assertIn("mercado nunca entra", html)
        self.assertIn("REVISÃO DE PLAUSIBILIDADE", html)
        self.assertIn("diferença total", html)
        self.assertIn("para lá do intervalo estatístico de 90%", html)
        self.assertIn("Odd observada", html)
        self.assertNotIn("REGISTAR PAPER", html)
        self.assertNotIn("APOSTAR", html)

    def test_frozen_handicap_evidence_is_rendered_as_human_review_only(self):
        quote = {
            **market(),
            "odds": {"a": 1.50, "b": 2.70},
            "market_probability_devig": {"a": 0.72, "b": 0.28},
        }
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"].update({
            "probability_model_a": 0.75,
            "probability_model_b": 0.25,
            "probability_interval_90_model_a": [0.70, 0.80],
        })
        view = report.build_report_view_model(
            prediction, quote, None, handicap_evidence()
        )
        self.assertEqual(view["market_review"]["candidate_side"], "a")
        self.assertEqual(view["market_review"]["handicap"]["type"], "negative")
        html = report.render_report_html(view)
        self.assertIn("HANDICAPS DE ALPHA PLAYER · NEGATIVOS", html)
        self.assertIn("cobre quando vence", html)
        self.assertIn("SEM ENTRADA AUTOMÁTICA", html)
        self.assertNotIn("<small>logit</small>", html)

    def test_central_only_price_shows_no_moneyline_or_handicap_suggestions(self):
        quote = {**market(), "odds": {"a": 1.40, "b": 2.70}}
        view = report.build_report_view_model(
            observation(), quote, None, handicap_evidence()
        )
        self.assertEqual(view["market_review"]["status"], "CENTRAL_ONLY")
        self.assertEqual(view["market_review"]["candidate_side"], "b")
        self.assertEqual(view["market_review"]["model_side"], "a")
        self.assertIsNone(view["market_review"]["moneyline"])
        self.assertIsNone(view["market_review"]["handicap"])
        html = report.render_report_html(view)
        self.assertIn("Sem valor confirmado", html)
        self.assertIn("Edge central não confirmado", html)
        self.assertNotIn("HANDICAPS DE ALPHA PLAYER · NEGATIVOS", html)
        self.assertNotIn("ODD PARA CONSIDERAR", html)
        self.assertNotIn("Valor Moneyline: Beta Player", html)
        self.assertIn("150 casos comparáveis", html)

    def test_confirmed_opposite_without_family_support_is_contrarian_only(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"].update({
            "probability_model_a": 0.571,
            "probability_model_b": 0.429,
            "probability_interval_90_model_a": [0.518, 0.609],
        })
        prediction["contextual_shadow"]["families"][0][
            "impact_pp_model_a"
        ] = 5.4
        quote = {
            **market(),
            "odds": {"a": 1.48, "b": 2.62},
            "market_probability_devig": {"a": 0.60, "b": 0.40},
        }
        evidence = handicap_evidence()
        source_line = next(iter(
            evidence["handicap_evidence"]["players"]["a"]["lines"].values()
        ))
        evidence["handicap_evidence"]["players"]["b"]["lines"] = {
            "+2": {**copy.deepcopy(source_line), "line": 2.0},
            "+2.5": {**copy.deepcopy(source_line), "line": 2.5},
            "+3": {**copy.deepcopy(source_line), "line": 3.0},
            "+3.5": {**copy.deepcopy(source_line), "line": 3.5},
            "+4": {**copy.deepcopy(source_line), "line": 4.0},
        }

        view = report.build_report_view_model(
            prediction, quote, None, evidence
        )

        self.assertEqual(
            view["market_review"]["status"], "CONTRARIAN_PRICE_ONLY"
        )
        self.assertEqual(view["market_review"]["candidate_side"], "b")
        self.assertEqual(view["market_review"]["model_side"], "a")
        self.assertIsNone(view["market_review"]["moneyline"])
        self.assertIsNone(view["market_review"]["handicap"])
        html = report.render_report_html(view)
        self.assertIn("Preço contrarian não confirmado", html)
        self.assertIn("nenhuma família analisada favorece esse lado", html)
        self.assertIn("DIVERGÊNCIA CONTRARIAN · NÃO VALIDADA", html)
        self.assertNotIn("VALOR CONSERVADOR</em>", html)
        self.assertNotIn("HANDICAPS DE BETA PLAYER · POSITIVOS", html)
        self.assertNotIn("HANDICAPS DE ALPHA PLAYER · NEGATIVOS", html)

    def test_complete_family_label_discloses_possible_internal_gaps(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"]["quality_group"] = "PRIMARY_READY_COMPLETE"
        prediction["contextual_shadow"]["family_coverage"] = {
            "solid": 5, "partial": 0, "observed_neutral": 0,
            "unavailable": 0, "usable": 5, "total": 5, "pct": 100.0,
        }
        html = report.render_report_html(
            report.build_report_view_model(prediction, market())
        )
        self.assertIn(
            "5/5 famílias calculadas · podem existir lacunas internas", html
        )
        self.assertNotIn("Famílias principais completas", html)

    def test_atp_finals_round_id_eight_is_group_stage(self):
        prediction = copy.deepcopy(observation())
        prediction["tier"] = "FINALS"
        prediction["competition"].update({
            "tournament_name": "Nitto ATP Finals - Turin",
            "round_stage": "ROUND_UNRESOLVED",
            "round_id": 8,
        })
        view = report.build_report_view_model(prediction, market())
        self.assertEqual(
            view["round_stage"], "Fase de grupos · inferida pelo torneio"
        )

    def test_confirmed_opposite_with_family_support_keeps_candidate_markets(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"].update({
            "probability_model_a": 0.571,
            "probability_model_b": 0.429,
            "probability_interval_90_model_a": [0.518, 0.609],
        })
        prediction["contextual_shadow"]["families"][0][
            "impact_pp_model_a"
        ] = 5.4
        prediction["contextual_shadow"]["families"][1].update(
            impact_pp_model_a=-1.2, data_state="OBSERVED",
            context_audit={"eligible_matches": 3},
        )
        quote = {
            **market(),
            "odds": {"a": 1.48, "b": 2.62},
            "market_probability_devig": {"a": 0.60, "b": 0.40},
        }
        evidence = handicap_evidence()
        source_line = next(iter(
            evidence["handicap_evidence"]["players"]["a"]["lines"].values()
        ))
        evidence["handicap_evidence"]["players"]["b"]["lines"] = {
            f"+{line:g}": {**copy.deepcopy(source_line), "line": line}
            for line in (2.0, 2.5, 3.0, 3.5, 4.0)
        }

        view = report.build_report_view_model(
            prediction, quote, None, evidence
        )

        self.assertEqual(
            view["market_review"]["status"], "CONSERVATIVE_POSITIVE"
        )
        self.assertEqual(view["market_review"]["handicap"]["side"], "b")
        self.assertEqual(view["market_review"]["handicap"]["type"], "positive")
        html = report.render_report_html(view)
        self.assertIn("Valor de preço: Beta Player", html)
        self.assertIn("HANDICAPS DE BETA PLAYER · POSITIVOS", html)

    def test_conservative_edge_with_regular_margin_can_survive_review(self):
        prediction = copy.deepcopy(observation())
        families = prediction["contextual_shadow"]["families"]
        families[0].update(key="recent_form", data_state="OBSERVED", context_audit={
            "tier_win_credit": {
                "a_ledger": [{"category_points": 500}],
                "b_ledger": [{"category_points": 250}],
            }
        })
        families[1].update(key="structural_strength", data_state="OBSERVED")
        quote = {**market(), "odds": {"a": 1.80, "b": 2.00},
                 "market_probability_devig": {"a": 2 / 3.8, "b": 1.8 / 3.8}}
        prediction["contextual_shadow"]["probability_interval_90_model_a"] = [0.58, 0.66]
        view = report.build_report_view_model(prediction, quote)
        self.assertEqual(view["market_review"]["status"], "CONSERVATIVE_POSITIVE")
        self.assertEqual(view["players"]["a"]["probability"], 0.62)
        credit = families[0]["context_audit"]["tier_win_credit"]
        credit["b_ledger"] = [{"category_points": 100}, {"category_points": 500, "competition_level": "d"}]
        view = report.build_report_view_model(prediction, quote)
        self.assertEqual(view["market_review"]["status"], "PLAUSIBILITY_REVIEW")

    def test_unilateral_samples_and_both_review_reasons_are_visible(self):
        prediction = copy.deepcopy(observation())
        recent = prediction["contextual_shadow"]["families"][0]
        recent["context_audit"] = {"tier_win_credit": {
            "a_ledger": [{"category_points": 500, "won": False}],
            "b_ledger": [{"competition_level": "c", "won": True},
                         {"competition_level": "d", "category_points": 500, "won": False}],
        }}
        view = report.build_report_view_model(prediction, market())
        html = report.render_report_html(view)
        self.assertIn("limite de revisão de 10 p.p.", html)
        self.assertIn("Falta evidência numa família principal", html)
        detail = report._tier_win_credit_html(recent["context_audit"], view["players"])
        self.assertIn("Circuito principal · 0 V · 1 D", detail)
        self.assertIn("Challenger · 1 V · 0 D", detail)
        self.assertIn("Outros · 0 V · 1 D", detail)
        self.assertIn("Só há jogos de Beta Player no Challenger", detail)

    def test_gap_boundary_applies_to_both_sides(self):
        for p, q in ((0.62, 0.52), (0.38, 0.48)):
            result = report._market_plausibility(
                model_probability_a=p, market_probability_a=q,
                interval_a=[p - 0.04, p + 0.04], primary_comparable=True,
            )
            self.assertTrue(result["requires_manual_review"])

    def test_market_outside_model_interval_quarantines_green_signal(self):
        prediction = copy.deepcopy(observation())
        quote = {
            **market(),
            "odds": {"a": 2.20, "b": 1.70},
            "market_probability_devig": {"a": 0.4359, "b": 0.5641},
        }
        view = report.build_report_view_model(
            prediction, quote, None, handicap_evidence()
        )

        self.assertEqual(view["market_review"]["status"], "PLAUSIBILITY_REVIEW")
        self.assertIsNone(view["market_review"]["moneyline"])
        self.assertIsNone(view["market_review"]["handicap"])
        html = report.render_report_html(view)
        self.assertIn("Edge retido para revisão de plausibilidade", html)
        self.assertIn("EV CONSERVADOR POSITIVO · EM REVISÃO", html)
        self.assertNotIn("EDGE CENTRAL NÃO CONFIRMADO", html)
        self.assertIn("Sem valor confirmado", html)

    def test_header_uses_current_rank_by_side_only(self):
        view = report.build_report_view_model(observation())
        view["families"].append({
            **view["families"][0], "key": "structural_strength",
            "context_audit": {"components": {
                "current_rank_a": 181.0, "current_rank_b": 56,
                "observed_peak_rank_b": 22,
            }},
        })
        html = report.render_report_html(view)
        self.assertIn("Alpha Player</h1><small>Ranking ATP · n.º 181", html)
        self.assertIn("Beta Player</h1><small>Ranking ATP · n.º 56", html)
        self.assertIn("SEM COTAÇÃO", html)
        view["families"][-1]["context_audit"]["components"].pop("current_rank_b")
        self.assertIn("Beta Player</h1><small>Ranking ATP · N/D", report.render_report_html(view))

    def test_calibrated_and_family_stress_ranges_are_visually_separate(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"].update({
            "probability_stress_interval_model_a": [0.49, 0.72],
            "fair_odd_stress_model_a": {
                "central": 1.6129, "lower_odd": 1.3889,
                "upper_odd": 2.0408,
            },
            "fair_odd_stress_model_b": {
                "central": 2.6316, "lower_odd": 1.9608,
                "upper_odd": 3.5714,
            },
        })
        html = report.render_report_html(
            report.build_report_view_model(prediction, market())
        )
        self.assertIn("Faixa histórica de calibração (90%)", html)
        self.assertIn("casos comparáveis", html)
        self.assertIn("Stress ao retirar uma família", html)

    def test_public_report_hides_internal_trace_and_uses_human_labels(self):
        html = report.render_report_html(
            report.build_report_view_model(observation(), market())
        )
        self.assertNotIn("Contrato e isolamento", html)
        self.assertNotIn("observation_id", html)
        self.assertNotIn("configuration_fingerprint", html)
        self.assertNotIn("contextual_recent_tier_win_credit_v7", html)
        self.assertIn("Vantagem global", html)

    def test_family_detail_can_switch_to_visual_xray(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"]["families"][0]["internal_trace"] = {
            "intercept": -0.25,
            "features": [
                {
                    "key": "contextual_recent_result_main_v7",
                    "logit_contribution": 0.20,
                    "missing_logit_contribution": 0.0,
                    "missing": False,
                },
                {
                    "key": "contextual_recent_win_quality_main_v7",
                    "logit_contribution": -0.10,
                    "missing_logit_contribution": 0.0,
                    "missing": False,
                },
            ],
        }
        html = report.render_report_html(
            report.build_report_view_model(prediction, market())
        )
        self.assertIn("Leitura simples", html)
        self.assertIn("Raio-X de impacto", html)
        self.assertIn('class="family-xray-view"', html)
        self.assertIn('data-impact-side="a"', html)
        self.assertIn('data-impact-side="b"', html)
        self.assertIn("Resultados recentes · circuito principal", html)
        self.assertIn("Vitórias de qualidade · circuito principal", html)
        self.assertIn("Base estatística da família", html)
        self.assertIn("ajuste histórico; não é um dado individual deste jogo", html)
        self.assertNotIn("contextual_recent_result_main_v7", html)
        self.assertNotIn("logit_contribution", html)

    def test_optional_context_without_sample_is_explicitly_zero_impact(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"]["families"][0]["internal_trace"] = {
            "intercept": 0.0,
            "features": [{
                "key": "contextual_recent_result_challenger_v5",
                "logit_contribution": 0.0,
                "missing_logit_contribution": 0.0,
                "missing": True,
            }],
        }
        html = report.render_report_html(
            report.build_report_view_model(prediction, market())
        )
        self.assertIn("Não aplicável · sem amostra neste contexto", html)
        self.assertIn("impacto zero", html)

    def test_h2h_family_lists_matches_with_surface_colours(self):
        prediction = copy.deepcopy(observation())
        h2h = prediction["contextual_shadow"]["families"][1]
        h2h["data_state"] = "OBSERVED"
        h2h["internal_trace"] = {"features": [{
            "key": "contextual_h2h_global_shrunk_v1",
            "logit_contribution": 0.10,
            "missing_logit_contribution": 0.0,
            "missing": False,
        }]}
        h2h["context_audit"] = {
            "eligible_matches": 2,
            "eligible_surface_matches": 1,
            "eligible_surface_a_wins": 1,
            "matches": [
                {
                    "event_date": "2026-10-01", "tournament": "Indoor Open",
                    "surface": "hard_indoor", "winner_side": "a",
                    "score": "6-4 6-3", "round": "QF",
                },
                {
                    "event_date": "2025-05-02", "tournament": "Clay Open",
                    "surface": "clay", "winner_side": "b",
                    "score": "7-5 6-4", "round": "R16",
                },
            ],
        }
        html = report.render_report_html(
            report.build_report_view_model(prediction, market())
        )
        self.assertIn("H2H competitivo usado no preço", html)
        self.assertIn("Rápido indoor", html)
        self.assertIn("Terra batida", html)
        self.assertIn("h2h-hard-indoor", html)
        self.assertIn("h2h-clay", html)
        self.assertIn("Alpha Player", html)
        self.assertIn("Beta Player", html)
        self.assertIn("Alpha Player 1–1 Beta Player", html)
        self.assertIn("Alpha Player 1–0 Beta Player", html)
        self.assertIn("6-4 6-3", html)

    def test_external_h2h_evidence_enriches_frozen_prediction(self):
        prediction = copy.deepcopy(observation())
        h2h = prediction["contextual_shadow"]["families"][1]
        h2h["data_state"] = "OBSERVED"
        h2h["internal_trace"] = {"features": [{
            "key": "contextual_h2h_global_shrunk_v1",
            "logit_contribution": 0.10,
            "missing_logit_contribution": 0.0,
            "missing": False,
        }]}
        evidence = {
            "observation_id": "obs-1",
            "model_version": "contextual-family-shadow-v2",
            "configuration_fingerprint": "fingerprint",
            "production_effect": False,
            "h2h_evidence": {
                "eligible_matches": 1,
                "matches": [{
                    "event_date": "2026-10-01",
                    "tournament": "Indoor Open",
                    "surface": "hard_indoor",
                    "winner_side": "a",
                    "score": "6-4 6-3",
                    "round": "QF",
                }],
            },
        }
        view = report.build_report_view_model(
            prediction, market(), None, None, None, evidence
        )
        self.assertEqual(view["players"]["a"]["probability"], 0.62)
        self.assertTrue(view["h2h_evidence_available"])
        html = report.render_report_html(view)
        self.assertIn("H2H competitivo usado no preço", html)
        self.assertIn("Indoor Open", html)
        self.assertIn("6-4 6-3", html)

    def test_frozen_moneyline_history_shows_general_and_current_band(self):
        view = report.build_report_view_model(
            observation(), market(), None, None, moneyline_evidence()
        )
        history = view["players"]["a"]["moneyline_history"]
        self.assertEqual(history["general"]["sample"], 25)
        self.assertEqual(history["current_band_label"], "1.81-2.00")
        self.assertEqual(history["current_band"]["win_rate_pct"], 71.4)
        html = report.render_report_html(view)
        self.assertIn("WIN RATE MONEYLINE", html)
        self.assertIn("HISTÓRICO NESTA FAIXA DE ODD", html)
        self.assertIn("Dado descritivo", html)
        self.assertIn("TENDÊNCIA · n=25", html)
        self.assertIn("AMOSTRA PEQUENA · n=7", html)

    def test_public_header_names_market_capture_and_limits_handicap_cards(self):
        evidence = handicap_evidence()
        evidence["handicap_evidence"]["players"]["a"]["lines"].update({
            "-0.5": handicap_evidence()["handicap_evidence"]["players"]["a"]["lines"]["-2"],
            "-4": handicap_evidence()["handicap_evidence"]["players"]["a"]["lines"]["-2"],
            "-4.5": handicap_evidence()["handicap_evidence"]["players"]["a"]["lines"]["-2"],
        })
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"].update({
            "probability_model_a": 0.75,
            "probability_model_b": 0.25,
            "probability_interval_90_model_a": [0.70, 0.80],
        })
        quote = {
            **market(),
            "odds": {"a": 1.45, "b": 2.90},
            "market_probability_devig": {"a": 0.72, "b": 0.28},
        }
        html = report.render_report_html(
            report.build_report_view_model(prediction, quote, None, evidence)
        )
        self.assertIn("ODD DE MERCADO CAPTURADA", html)
        self.assertIn("Favorito do modelo", html)
        self.assertIn("Faixa justa do favorito", html)
        self.assertIn("Valor Moneyline", html)
        self.assertNotIn("BENCHMARK DISPONÍVEL", html)
        self.assertNotIn("Ver todas as restantes linhas", html)
        self.assertLessEqual(html.count('class="line-card"'), 5)
        positions = [html.index(f'<div class="line-name">{line}</div>') for line in (
            "-2", "-2.5", "-3", "-3.5", "-4",
        )]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("janela máxima 2.50", html)
        self.assertIn("Preço mínimo", html)
        self.assertNotIn("1.70–2.50", html)

    def test_exact_surface_context_overrides_generic_provider_surface(self):
        view = report.build_report_view_model(observation(), market())
        self.assertEqual(view["surface_context"], "Rápido indoor")

    def test_moneyline_card_reuses_frozen_fair_odd(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"].update({
            "probability_model_a": 0.536,
            "probability_model_b": 0.464,
            "probability_interval_90_model_a": [0.50, 0.57],
            "fair_odd_model_a": {
                "central": 1.864, "lower_odd": 1.754, "upper_odd": 2.0,
            },
        })
        quote = {**market(), "odds": {"a": 2.05, "b": 1.85}}
        view = report.build_report_view_model(prediction, quote)
        self.assertEqual(view["market_review"]["moneyline"]["fair_odd"], 1.86)
        html = report.render_report_html(view)
        self.assertGreaterEqual(html.count("fair odd 1.86"), 1)

    def test_integer_handicap_push_is_explained_in_public_card(self):
        evidence = handicap_evidence()
        evidence["handicap_evidence"]["players"]["a"]["lines"]["-2"][
            "total"
        ] = {"cover": 40, "push": 5, "miss": 35}
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"].update({
            "probability_model_a": 0.75,
            "probability_model_b": 0.25,
            "probability_interval_90_model_a": [0.70, 0.80],
        })
        quote = {
            **market(),
            "odds": {"a": 1.45, "b": 2.90},
            "market_probability_devig": {"a": 0.72, "b": 0.28},
        }
        html = report.render_report_html(
            report.build_report_view_model(prediction, quote, None, evidence)
        )
        self.assertIn("Push: 5 em 80 jogos", html)

    def test_robustness_copy_warns_when_remaining_lead_is_short(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"]["family_sensitivity"] = {
            "method": "LEAVE_ONE_FAMILY_OUT",
            "favorite_confirmed": True,
            "dependency_grade": "ROBUST",
            "scenarios": [{
                "family": "structural_strength",
                "probability_model_a_without_family": 0.511,
            }],
        }
        html = report.render_report_html(
            report.build_report_view_model(prediction, market())
        )
        self.assertIn("LADO MANTIDO · MARGEM FRÁGIL", html)
        self.assertIn("continua à frente, mas por margem curta", html)
        self.assertNotIn("Mesmo sem Força estrutural", html)

    def test_single_family_dependency_is_visible_and_suppresses_markets(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"]["family_sensitivity"] = {
            "method": "LEAVE_ONE_FAMILY_OUT",
            "favorite_confirmed": False,
            "dependency_grade": "CRITICAL_DEPENDENCE",
            "dominant_family_if_unstable": "structural_strength",
            "scenarios": [],
        }
        view = report.build_report_view_model(prediction, market())
        self.assertEqual(
            view["market_review"]["status"], "FAVORITE_UNCONFIRMED"
        )
        html = report.render_report_html(view)
        self.assertIn("DEPENDÊNCIA CRÍTICA", html)
        self.assertIn("Mercados não formulados", html)

    def test_balanced_dependency_warns_without_suppressing_conservative_edge(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"].update({
            "probability_model_a": 0.515,
            "probability_model_b": 0.485,
            "probability_interval_90_model_a": [0.48, 0.55],
            "fair_odd_model_a": {
                "central": 1.9417, "lower_odd": 1.8182,
                "upper_odd": 2.0833,
            },
            "fair_odd_model_b": {
                "central": 2.0619, "lower_odd": 1.9231,
                "upper_odd": 2.2222,
            },
        })
        prediction["contextual_shadow"]["family_sensitivity"] = {
            "method": "LEAVE_ONE_FAMILY_OUT",
            "favorite_confirmed": False,
            "dependency_grade": "BALANCED_SENSITIVE",
            "dominant_family_if_unstable": "structural_strength",
            "scenarios": [
                {
                    "family": "recent_form",
                    "probability_model_a_without_family": 0.49,
                },
                {
                    "family": "surface_conditions",
                    "probability_model_a_without_family": 0.48,
                },
            ],
        }
        balanced_market = {
            **market(),
            "odds": {"a": 2.10, "b": 1.98},
            "market_probability_devig": {"a": 0.485, "b": 0.515},
        }
        view = report.build_report_view_model(
            prediction, balanced_market, None, handicap_evidence()
        )
        self.assertEqual(
            view["market_review"]["status"], "CONSERVATIVE_POSITIVE"
        )
        self.assertTrue(
            view["market_review"]["balanced_sensitivity_advisory"]
        )
        self.assertIsNotNone(view["market_review"]["moneyline"])
        html = report.render_report_html(view)
        self.assertIn("JOGO EQUILIBRADO", html)
        self.assertIn("Edge também positivo no limite conservador", html)
        self.assertIn("2 famílias", html)
        self.assertIn("Forma recente ajustada", html)
        self.assertIn("Superfície e condições", html)
        self.assertIn("<span>Valor Moneyline</span>", html)
        self.assertIn("FAIXA PARA CONSIDERAR", html)

    def test_authorised_primary_family_lead_is_explained_not_blocked(self):
        prediction = copy.deepcopy(observation())
        prediction["contextual_shadow"]["family_sensitivity"] = {
            "method": "LEAVE_ONE_FAMILY_OUT",
            "favorite_confirmed": False,
            "dependency_grade": "MATERIAL_DEPENDENCE",
            "dominant_family_if_unstable": "structural_strength",
            "lead_authority": {
                "authorised": True, "active_components": 3,
                "aligned_components": 2,
            },
            "scenarios": [],
        }
        view = report.build_report_view_model(prediction, market())
        self.assertNotEqual(view["market_review"]["status"], "FAVORITE_UNCONFIRMED")
        html = report.render_report_html(view)
        self.assertIn("LIDERANÇA PRINCIPAL VÁLIDA", html)
        self.assertIn("evidência sólida", html)

    def test_builder_creates_private_index_reports_and_summary(self):
        with TemporaryDirectory(dir=Path.cwd()) as directory:
            root = Path(directory)
            observations = root / "observations.jsonl"
            markets = root / "markets.jsonl"
            outcomes = root / "outcomes.jsonl"
            handicap = root / "contextual_shadow_handicap_evidence-v2.jsonl"
            output = root / "preview"
            observations.write_text(
                json.dumps(observation(), ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            first_quote = market()
            latest_quote = {
                **market(),
                "captured_at_utc": "2026-11-04T12:00:00+00:00",
                "odds": {"a": 1.85, "b": 2.05},
            }
            markets.write_text(
                json.dumps(first_quote, ensure_ascii=False) + "\n"
                + json.dumps(latest_quote, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            outcomes.write_text("", encoding="utf-8")
            handicap.write_text(
                json.dumps(handicap_evidence(), ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            summary = runner.build_previews(
                output_dir=output,
                observations_path=observations,
                market_path=markets,
                outcomes_path=outcomes,
            )
            self.assertEqual(summary["reports_built"], 1)
            self.assertEqual(summary["with_market"], 1)
            notification_market = summary["notification_rows"][0]["market"]
            self.assertEqual(notification_market["odds"], {"a": 1.85, "b": 2.05})
            self.assertEqual(notification_market["bookmaker"], "Test Book")
            self.assertEqual(summary["with_handicap_evidence"], 1)
            self.assertEqual(summary["with_moneyline_evidence"], 0)
            self.assertEqual(summary["with_h2h_evidence"], 0)
            self.assertTrue((output / "index.html").exists())
            self.assertTrue((output / "report-obs-1.html").exists())
            html = (output / "report-obs-1.html").read_text(encoding="utf-8")
            self.assertIn("Movimento desde a leitura anterior", html)
            self.assertIn("1.90 → 1.85", html)
            self.assertFalse(summary["isolation"]["operational_reports_published"])

    def test_builder_can_limit_index_and_reports_to_current_run_ids(self):
        with TemporaryDirectory(dir=Path.cwd()) as directory:
            root = Path(directory)
            observations = root / "observations.jsonl"
            markets = root / "markets.jsonl"
            outcomes = root / "outcomes.jsonl"
            output = root / "preview"
            current = observation()
            historical = copy.deepcopy(current)
            historical["observation_id"] = "obs-historical"
            historical["canonical_match_instance_id"] = "match-historical"
            observations.write_text(
                "\n".join(json.dumps(row) for row in (historical, current)) + "\n",
                encoding="utf-8",
            )
            markets.write_text("", encoding="utf-8")
            outcomes.write_text("", encoding="utf-8")

            summary = runner.build_previews(
                output_dir=output,
                observations_path=observations,
                market_path=markets,
                outcomes_path=outcomes,
                observation_ids={"obs-1"},
            )

            self.assertEqual(summary["reports_built"], 1)
            self.assertTrue((output / "report-obs-1.html").exists())
            self.assertFalse((output / "report-obs-historical.html").exists())
            index = (output / "index.html").read_text(encoding="utf-8")
            self.assertIn("Alpha Player", index)
            self.assertNotIn("obs-historical", index)

    def test_builder_never_calls_different_bookmakers_market_movement(self):
        with TemporaryDirectory(dir=Path.cwd()) as directory:
            root = Path(directory)
            observations = root / "observations.jsonl"
            markets = root / "markets.jsonl"
            outcomes = root / "outcomes.jsonl"
            output = root / "preview"
            observations.write_text(
                json.dumps(observation(), ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            first_quote = market()
            latest_quote = {
                **market(),
                "captured_at_utc": "2026-11-04T12:00:00+00:00",
                "bookmaker": "Different Book",
                "odds": {"a": 1.85, "b": 2.05},
            }
            markets.write_text(
                json.dumps(first_quote, ensure_ascii=False) + "\n"
                + json.dumps(latest_quote, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            outcomes.write_text("", encoding="utf-8")

            runner.build_previews(
                output_dir=output,
                observations_path=observations,
                market_path=markets,
                outcomes_path=outcomes,
            )

            html = (output / "report-obs-1.html").read_text(encoding="utf-8")
            self.assertNotIn("Movimento desde a leitura anterior", html)
            self.assertNotIn("1.90 → 1.85", html)

    def test_workflow_builds_and_uploads_preview_without_publishing_it(self):
        workflow = Path(".github/workflows/contextual-shadow-v2.yml").read_text(
            encoding="utf-8"
        )
        build = "python scripts/build_contextual_shadow_report_preview_v2.py"
        publish = "python scripts/stage_generated_outputs.py --profile bot"
        self.assertIn(build, workflow)
        self.assertIn("contextual-shadow-v2-report-preview-${{ github.run_id }}", workflow)
        self.assertLess(workflow.index(build), workflow.index(publish))
        self.assertIn("$RUNNER_TEMP/contextual-shadow-v2-report-preview", workflow)


if __name__ == "__main__":
    unittest.main()
