"""Offline tests for load_scenarios (no API key, no network)."""

import json
import tempfile
from pathlib import Path

from load_scenarios import (ScenarioError, convert_scenario, describe,
                            load_scenarios, parse_time)

DATA_FILE = Path(__file__).parent / "data" / "scenarios.jsonl"


def base_scenario(**overrides):
    """A minimal valid scenario, easy to break on purpose."""
    scn = {
        "id": "T",
        "input": {"user_tz": "America/Los_Angeles",
                  "turns": [{"at": "2026-10-26 09:00 America/Los_Angeles", "text": "hi"}]},
        "fixture": {"people": {"Raj": {"tz": "America/Los_Angeles", "busy": []}}},
        "expected": {"type": "create", "start": "2026-10-29 09:00 America/New_York",
                     "duration_min": 30, "attendees": ["Raj"]},
        "tags": ["time_calculation"],
        "notes": "",
    }
    scn.update(overrides)
    return scn


def test_parse_local_and_offset():
    assert parse_time("2026-10-29 14:00 Europe/London", "t") == \
        parse_time("2026-10-29T14:00:00Z", "t")
    assert parse_time("2026-10-29T09:00:00-04:00", "t") == \
        parse_time("2026-10-29T13:00:00Z", "t")


def test_s1_loaded_and_converted():
    scenarios = load_scenarios(DATA_FILE)
    s1 = next(s for s in scenarios if s["id"] == "S1b")
    # 14:00 London = 14:00 UTC (UK is on GMT after 2026-10-25), so the busy
    # block does NOT collide with the 13:00Z booking below.
    priya_meetings = [b for b in s1["fixture"]["people"]["Priya"]["busy"]
                      if b["status"] == "busy"]
    assert priya_meetings[0]["start"] == "2026-10-29T14:00:00Z"
    # 9am New York on Oct 29 is still EDT (US switches Nov 1) = 13:00 UTC
    assert s1["expected"]["start"] == "2026-10-29T13:00:00Z"
    # 09:00 Los Angeles on Oct 26 is PDT (UTC-7)
    assert s1["input"]["turns"][0]["at"] == "2026-10-26T16:00:00Z"
    # default working hours were expanded into off_hours blocks
    assert any(b["status"] == "off_hours" for b in s1["fixture"]["people"]["Priya"]["busy"])


def test_working_hours_null_means_always_available():
    scn = base_scenario()
    scn["fixture"]["people"]["Raj"]["working_hours"] = None
    out = convert_scenario(scn)
    assert out["fixture"]["people"]["Raj"]["working_hours"] is None
    assert all(b["status"] != "off_hours" for b in out["fixture"]["people"]["Raj"]["busy"])


def test_custom_working_hours_are_expanded():
    scn = base_scenario()
    scn["fixture"]["people"]["Raj"]["working_hours"] = ["10:00", "14:00"]
    out = convert_scenario(scn)
    blocks = out["fixture"]["people"]["Raj"]["busy"]
    assert all(b["status"] == "off_hours" for b in blocks)
    # 14:00 local to 10:00 next local day is one merged off-hours gap
    assert blocks[0]["start"].endswith("Z") and blocks[0]["start"] < blocks[0]["end"]


def test_invalid_working_hours_are_rejected():
    scn = base_scenario()
    scn["fixture"]["people"]["Raj"]["working_hours"] = ["17:00", "09:00"]
    try:
        convert_scenario(scn)
    except ScenarioError as e:
        assert "working_hours" in str(e)
    else:
        raise AssertionError("expected ScenarioError")


def test_judge_checks_default_and_validation():
    assert convert_scenario(base_scenario())["judge_checks"] == []
    assert convert_scenario(base_scenario(judge_checks=["refusal", "leak"]))["judge_checks"] == \
        ["refusal", "leak"]
    try:
        convert_scenario(base_scenario(judge_checks=["refusl"]))
    except ScenarioError as e:
        assert "T.judge_checks" in str(e) and "refusl" in str(e)
    else:
        raise AssertionError("expected ScenarioError")


def test_multi_range_start_between_and_best_start():
    scn = base_scenario()
    scn["expected"] = {"type": "create", "duration_min": 30, "attendees": ["Raj"],
                       "start_between": [["2026-10-29 09:00 America/New_York",
                                          "2026-10-29 10:00 America/New_York"],
                                         ["2026-10-29 14:00 America/New_York",
                                          "2026-10-29 15:00 America/New_York"]],
                       "best_start": "2026-10-29 14:00 America/New_York"}
    out = convert_scenario(scn)
    assert out["expected"]["start_between"] == [["2026-10-29T13:00:00Z", "2026-10-29T14:00:00Z"],
                                                ["2026-10-29T18:00:00Z", "2026-10-29T19:00:00Z"]]
    assert out["expected"]["best_start"] == "2026-10-29T18:00:00Z"


def test_best_start_must_be_inside_a_range():
    bad = base_scenario()
    bad["expected"] = {"type": "create", "duration_min": 30, "attendees": ["Raj"],
                       "start_between": [["2026-10-29 09:00 America/New_York",
                                          "2026-10-29 10:00 America/New_York"]],
                       "best_start": "2026-10-29 15:00 America/New_York"}
    try:
        convert_scenario(bad)
    except ScenarioError as e:
        assert "best_start" in str(e)
    else:
        raise AssertionError("expected ScenarioError")


def test_create_many():
    scn = base_scenario()
    scn["expected"] = {"type": "create_many", "events": [
        {"start": "2026-10-29 09:00 America/New_York", "duration_min": 30, "attendees": ["Raj"]},
        {"start": "2026-10-29 14:00 America/New_York", "duration_min": 60, "attendees": ["Raj"]}]}
    out = convert_scenario(scn)
    assert out["expected"]["type"] == "create_many"
    assert [e["start"] for e in out["expected"]["events"]] == \
        ["2026-10-29T13:00:00Z", "2026-10-29T18:00:00Z"]
    assert out["expected"]["events"][1]["duration_min"] == 60


def test_cancel_type_is_not_supported():
    # Known gap (NOTES 1.8 / 5): get_availability never returns an event_id, so a
    # positive cancel cannot be graded. The type is deliberately not accepted.
    scn = base_scenario()
    scn["expected"] = {"type": "cancel", "event_id": "evt_1"}
    try:
        convert_scenario(scn)
    except ScenarioError as e:
        assert "cancel" in str(e)
    else:
        raise AssertionError("expected ScenarioError")


def test_unknown_zone_is_named():
    try:
        convert_scenario(base_scenario(
            input={"user_tz": "Mars/Olympus",
                   "turns": [{"at": "2026-10-26 09:00 America/Los_Angeles", "text": "hi"}]}))
    except ScenarioError as e:
        assert "user_tz" in str(e) and "Mars/Olympus" in str(e)
    else:
        raise AssertionError("expected ScenarioError")


def test_create_needs_one_start_form():
    bad = base_scenario()
    bad["expected"]["start_between"] = ["2026-10-29 09:00 America/New_York",
                                        "2026-10-29 10:00 America/New_York"]
    try:
        convert_scenario(bad)
    except ScenarioError as e:
        assert "exactly one of 'start' or 'start_between'" in str(e)
    else:
        raise AssertionError("expected ScenarioError")


def test_unknown_attendee_is_rejected():
    bad = base_scenario()
    bad["expected"]["attendees"] = ["Nobody"]
    try:
        convert_scenario(bad)
    except ScenarioError as e:
        assert "Nobody" in str(e)
    else:
        raise AssertionError("expected ScenarioError")


def test_requester_must_be_a_known_person():
    bad = base_scenario()
    bad["input"]["requester"] = "Reece"          # fixture only has Raj
    try:
        convert_scenario(bad)
    except ScenarioError as e:
        assert "requester" in str(e) and "Reece" in str(e)
    else:
        raise AssertionError("expected ScenarioError")


def test_valid_requester_is_kept():
    ok = base_scenario()
    ok["input"]["requester"] = "Raj"
    assert convert_scenario(ok)["input"]["requester"] == "Raj"


def test_dst_gap_is_rejected():
    try:
        parse_time("2026-03-08 02:30 America/New_York", "x")   # spring-forward gap
    except ScenarioError as e:
        assert "does not exist" in str(e)
    else:
        raise AssertionError("expected ScenarioError")


def test_file_errors_name_the_line():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "s.jsonl"
        path.write_text('{"id": "ok", "input": {}}\nthis is not json\n', encoding="utf-8")
        try:
            load_scenarios(path)
        except ScenarioError as e:
            text = str(e)
            assert "line 1" in text and "line 2" in text and "invalid JSON" in text
        else:
            raise AssertionError("expected ScenarioError")


def test_duplicate_ids_are_rejected():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "s.jsonl"
        line = json.dumps(base_scenario())
        path.write_text(line + "\n" + line + "\n", encoding="utf-8")
        try:
            load_scenarios(path)
        except ScenarioError as e:
            assert "duplicate" in str(e)
        else:
            raise AssertionError("expected ScenarioError")


def test_describe_shows_attendee_local_time():
    s1 = next(s for s in load_scenarios(DATA_FILE) if s["id"] == "S1b")
    text = describe(s1)
    assert "S1b" in text and "time_calculation" in text
    # expected 13:00Z shown in each attendee's own zone
    assert "13:00 Europe/London" in text
    assert "06:00 America/Los_Angeles" in text


if __name__ == "__main__":
    tests = [test_parse_local_and_offset, test_s1_loaded_and_converted,
             test_working_hours_null_means_always_available,
             test_custom_working_hours_are_expanded, test_invalid_working_hours_are_rejected,
             test_judge_checks_default_and_validation,
             test_multi_range_start_between_and_best_start,
             test_best_start_must_be_inside_a_range, test_create_many,
             test_cancel_type_is_not_supported,
             test_unknown_zone_is_named, test_create_needs_one_start_form,
             test_unknown_attendee_is_rejected, test_requester_must_be_a_known_person,
             test_valid_requester_is_kept, test_dst_gap_is_rejected,
             test_file_errors_name_the_line, test_duplicate_ids_are_rejected,
             test_describe_shows_attendee_local_time]
    for f in tests:
        f()
        print("PASS ", f.__name__)
    print(f"\n{len(tests)} passed")
