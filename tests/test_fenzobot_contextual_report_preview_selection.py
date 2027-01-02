from datetime import datetime, timezone
import json

from scripts import build_fenzobot_contextual_report_preview as preview


def _row(
    observation_id, canonical, analyzed, commence,
    *, status="READY_FOR_PROSPECTIVE_SHADOW", tier=None,
):
    return {
        "observation_id": observation_id,
        "canonical_match_instance_id": canonical,
        "analyzed_at_utc": analyzed,
        "commence_time_utc": commence,
        "contextual_shadow": {"status": status},
        "tier": tier,
    }


def test_imminent_prestart_fixture_is_carried_from_previous_run(tmp_path, monkeypatch):
    ledger = tmp_path / "observations.jsonl"
    rows = [
        _row(
            "current", "current-match", "2026-11-13T19:25:00+00:00",
            "2026-11-14T20:00:00+00:00",
        ),
        _row(
            "imminent-old", "imminent-match", "2026-11-12T18:25:00+00:00",
            "2026-11-13T20:00:00+00:00",
        ),
        _row(
            "imminent-new", "imminent-match", "2026-11-13T06:30:00+00:00",
            "2026-11-13T20:00:00+00:00",
        ),
        _row(
            "distant", "distant-match", "2026-11-13T18:25:00+00:00",
            "2026-11-14T20:00:00+00:00",
        ),
        _row(
            "past", "past-match", "2026-11-13T06:30:00+00:00",
            "2026-11-13T18:00:00+00:00",
        ),
    ]
    ledger.write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8",
    )
    monkeypatch.setattr(preview, "DEFAULT_PATH", ledger)

    selected = preview._active_release_observation_ids(
        {"current"},
        now=datetime(2026, 11, 13, 19, 25, tzinfo=timezone.utc),
    )

    assert selected == {"current", "imminent-new"}


def test_finals_fixture_is_never_revived_when_current_run_did_not_rebuild_it(
    tmp_path, monkeypatch,
):
    ledger = tmp_path / "observations.jsonl"
    ledger.write_text(json.dumps(_row(
        "provisional-final", "volatile-final",
        "2026-11-13T18:24:00+00:00", "2026-11-14T20:00:00+00:00",
        tier="Championships",
    )) + "\n", encoding="utf-8")
    monkeypatch.setattr(preview, "DEFAULT_PATH", ledger)

    selected = preview._active_release_observation_ids(
        set(), now=datetime(2026, 11, 14, 18, 0, tzinfo=timezone.utc),
    )

    assert selected == set()


def test_imminent_carry_forward_never_revives_a_previous_model(tmp_path, monkeypatch):
    ledger = tmp_path / "observations.jsonl"
    rows = []
    for version in ("previous", "current"):
        row = _row(version, version, "2027-01-02T10:00:00+00:00", "2027-01-02T14:00:00+00:00")
        row["contextual_shadow"]["configuration_fingerprint"] = version
        rows.append(row)
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    monkeypatch.setattr(preview, "DEFAULT_PATH", ledger)
    summary = {"configuration_fingerprint": "current", "observation_ids_built": []}
    assert preview.release_ids(summary, now=datetime(2027, 1, 2, 13, tzinfo=timezone.utc)) == {"current"}
