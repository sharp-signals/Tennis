from copy import deepcopy
import unittest

import pandas as pd

from src.contextual_context_trials import gradual, mixed_row, pre_match_trial
from src.contextual_family_replay import (
    build_contextual_family_replay_rows,
    is_non_competitive_h2h_tournament,
)
from src.fenzobot_contextual_runtime import load_contract, predict_fenzobot_contextual
from tests.test_contextual_family_replay import _match
from tests.test_fenzobot_contextual_release import _row


class ContextTrialTests(unittest.TestCase):
    def test_davis_factual_only(self):
        match = _match("20261124", "Alpha", "Beta")
        match["tourney_name"] = "Davis Cup Finals QF: CZE vs CAN"
        assert is_non_competitive_h2h_tournament(match["tourney_name"])
        assert not is_non_competitive_h2h_tournament("Brisbane")
        target = _match("20270103", "Alpha", "Beta")
        replay = build_contextual_family_replay_rows
        expected = replay(pd.DataFrame([target]), universe="atp")
        actual = replay(pd.DataFrame([match, target]), universe="atp")
        assert len(actual) == 1
        assert actual[0]["features"] == expected[0]["features"]


    def test_gradual_keeps_consensus_and_respects_budget(self):
        raw = dict(recent_form=.3, structural_strength=.1, serve_return=-.5,
                   matchup_h2h=-.4, surface_conditions=-.6)
        for tour in ("atp", "wta"):
            result = gradual(raw, {}, tour)
            assert sum(result.values()) >= -1e-12
            assert abs(result["serve_return"]) < abs(result["matchup_h2h"])
            mirror = gradual({k: -v for k, v in raw.items()}, {}, tour)
            assert mirror == {k: -v for k, v in result.items()}
            assert gradual({k: abs(v) for k, v in raw.items()}, raw, tour) == raw


    def test_paired_trial_no_market_or_mutation(self):
        row = _row()
        key = "contextual_recent_competitiveness_challenger_v5"
        row["features"][key] = -3.2
        buckets = {
            "main": {"result": {"a_sample": 6, "b_sample": 8}},
            "challenger": {"competitiveness": {"a_sample": 0, "b_sample": 3}},
        }
        row["candidate_equation_audit"] = {"recent_form_tier_reliable_v5": {"buckets": buckets}}
        original = deepcopy(row)
        assert mixed_row(row)["features"][key] == -1.6
        contract = load_contract()
        def calculate():
            base = predict_fenzobot_contextual(row, contract, universe="atp")
            return pre_match_trial(row, contract, "atp", base["probability_model_a"])
        trial = calculate()
        assert trial["mixed"] != trial["baseline"]
        assert row == original
        row["market_odds"] = 1.01
        assert calculate() == trial
        with self.assertRaisesRegex(ValueError, "baseline mismatch"):
            pre_match_trial(row, contract, "atp", .001)
        buckets["main"]["result"]["a_sample"] = 0
        assert mixed_row(row) is None
        row["features"]["atp_transfer_v1"] = 2.
        trial = calculate()
        assert trial["baseline"] < trial["intermediate"] < trial["unlimited"]
        assert "mixed" not in trial
