from datetime import date, datetime, timezone
import unittest
from unittest.mock import patch

import pandas as pd

from scripts.run_contextual_shadow_v2 import _competitive_history, _provider_h2h_override
from src.contextual_family_replay import (
    build_contextual_target_row, is_non_competitive_tournament,
)
from src.contextual_shadow_handicap_v2 import infer_match_format
from src.contextual_tournament_surface_registry import season_registry_context
from tests.test_contextual_family_replay import _match


class SeasonStartTests(unittest.TestCase):
    def test_rollover_and_zero_united_cup_vote(self):
        december = dict(_match("20261212", "Alpha", "Beta"), tourney_name="Open")
        january = dict(_match("20270101", "Beta", "Alpha"), tourney_name="United Cup - Australia")
        history = pd.DataFrame([december, january])
        for tour in ("atp", "wta"):
            args = dict(universe=tour, player_a="Alpha", player_b="Beta",
                        cutoff=date(2027, 1, 4), surface="Hard", venue="outdoor",
                        rank_a=20, rank_b=40)
            actual = build_contextual_target_row(history, **args)
            baseline = build_contextual_target_row(_competitive_history(history), **args)
            for key in ("features", "samples", "family_states"):
                self.assertEqual(actual[key], baseline[key])
            self.assertEqual(actual["samples"]["recent_a"], 1)
            audit = actual["candidate_equation_audit"]["matchup_h2h"]
            self.assertEqual((audit["raw_matches"], audit["eligible_matches"]), (2, 1))
        self.assertEqual(len(history), 2)

    def test_provider_h2h(self):
        for label in ("United Cup", "UNITED-CUP Sydney", "UnitedCup"):
            self.assertTrue(is_non_competitive_tournament(label))
        self.assertFalse(is_non_competitive_tournament("Reunited Cup"))
        rows = [dict(tournament=name, surface="Hard", winnerId=i, indoor=False)
                for i, name in enumerate(["Brisbane", "United Cup"], 1)]
        with patch("scripts.run_contextual_shadow_v2.fetch_data.fetch_h2h_matches_with_coverage",
                   return_value=(rows, {})):
            result = _provider_h2h_override(tour="atp", player_a_id=1, player_b_id=2,
                current_surface="Hard", current_context="hard_outdoor",
                cutoff=datetime(2027, 1, 4, tzinfo=timezone.utc))
        self.assertEqual(result["eligible_surface_matches"], 1)
        self.assertEqual(result["eligible_matches"], 1)
        self.assertEqual(result["eligible_a_wins"], 1)

    def test_exact_season(self):
        for name in ("Brisbane International - Brisbane", "ASB Classic - Auckland",
                     "Australian Open - Melbourne", "Adelaide International", "Hobart International"):
            self.assertEqual(season_registry_context(name, event_date="2027-01-05"), "hard_outdoor")
            self.assertIsNone(season_registry_context(name, event_date="2026-01-05"))
        self.assertIsNone(season_registry_context("Brisbane 3 Challenger", event_date="2027-01-05"))

    def test_melbourne(self):
        ao = dict(_tour="atp", tier="Grand Slam", tournament_name="Australian Open - Melbourne",
                  date="2027-01-16T23:30:00Z")
        self.assertEqual(infer_match_format(ao), "bo5")
        self.assertEqual(infer_match_format(dict(ao, roundName="Q1")), "bo3")
        self.assertEqual(infer_match_format(dict(ao, bestOf=3)), "bo3")
        self.assertEqual(infer_match_format(dict(ao, _tour="wta")), "bo3")
        self.assertEqual(infer_match_format(dict(ao, tier="ATP 250")), "bo3")
