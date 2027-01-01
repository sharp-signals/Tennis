from scripts.audit_contextual_paired_form import paired_features


def test_one_sided_activity_does_not_vote_in_either_orientation():
    features = {
        "contextual_recent_result_main_v7": 1,
        "contextual_recent_competitiveness_challenger_v5": -3,
        "contextual_recent_tier_win_credit_v7": 0.1,
    }
    main = [{"competition_level": "m"}]
    challenger = [{"competition_level": "Challenger 125"}]
    for a, b in ((main, challenger), (challenger, main)):
        result = paired_features(features, {"a_ledger": a, "b_ledger": b})
        assert result["contextual_recent_result_main_v7"] is None
        assert result["contextual_recent_competitiveness_challenger_v5"] is None
        assert result["contextual_recent_tier_win_credit_v7"] == 0.1
    assert features["contextual_recent_result_main_v7"] == 1
    both = main + challenger
    assert paired_features(features, {"a_ledger": both, "b_ledger": both}) == features
