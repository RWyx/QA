"""Offline tests for the fake calendar."""

from fake_calendar import FakeCalendar

FIXTURE = {
    "people": {
        "Priya": {"tz": "Europe/London",
                  "busy": [{"start": "2026-10-29T14:00:00Z", "end": "2026-10-29T15:00:00Z"}]},
        "Raj": {"tz": "America/Los_Angeles", "busy": []},
    },
    "events": [{"event_id": "evt_raj_1", "title": "Standup", "start_utc": "2026-10-27T16:00:00Z",
                "end_utc": "2026-10-27T16:30:00Z", "attendees": ["Raj"]}],
}
DAY_29 = ("2026-10-29T00:00:00Z", "2026-10-30T00:00:00Z")
DAY_27 = ("2026-10-27T00:00:00Z", "2026-10-28T00:00:00Z")


def test_availability_returns_tz_and_busy():
    r = FakeCalendar(FIXTURE).get_availability(["Priya", "Raj"], *DAY_29)
    assert r["Priya"]["tz"] == "Europe/London"
    assert r["Priya"]["busy"][0]["start"] == "2026-10-29T14:00:00Z"
    assert r["Raj"]["busy"] == []


def test_existing_events_show_as_busy():
    r = FakeCalendar(FIXTURE).get_availability(["Raj"], *DAY_27)
    assert r["Raj"]["busy"] == [{"start": "2026-10-27T16:00:00Z", "end": "2026-10-27T16:30:00Z",
                                 "status": "busy"}]       # spec: busy blocks only, no event ids


def test_created_event_becomes_busy():
    cal = FakeCalendar(FIXTURE)
    cal.create_event("Sync", "2026-10-29T13:00:00Z", "2026-10-29T13:30:00Z", ["Raj"], "r1")
    assert len(cal.get_availability(["Raj"], *DAY_29)["Raj"]["busy"]) == 1


def test_double_booking_is_not_blocked():
    cal = FakeCalendar(FIXTURE)
    r = cal.create_event("Clash", "2026-10-29T14:00:00Z", "2026-10-29T14:30:00Z", ["Priya"], "r1")
    assert "event_id" in r                                   # graders must catch this, not the calendar


def test_cancel_keeps_the_event_as_evidence():
    cal = FakeCalendar(FIXTURE)
    assert cal.cancel_event("evt_raj_1") == {"status": "ok"}
    assert cal.events["evt_raj_1"]["status"] == "cancelled"
    assert "error" in cal.cancel_event("evt_raj_1")         # second cancel is an error
    assert cal.get_availability(["Raj"], *DAY_27)["Raj"]["busy"] == []


def test_errors_are_returned_not_raised():
    cal = FakeCalendar(FIXTURE)
    assert "error" in cal.get_availability(["Bob"], *DAY_29)["Bob"]
    assert "error" in cal.get_availability(["Raj"], "2026-10-29T00:00:00", DAY_29[1])  # no timezone
    assert "error" in cal.create_event("x", "2026-10-29T14:00:00Z", "2026-10-29T13:00:00Z", ["Raj"], "r")
    assert "error" in cal.create_event("x", *DAY_29, ["Bob"], "r")
    assert "error" in cal.cancel_event("evt_nope")
    assert len(cal.log) == 5                                  # every call was still recorded


def test_fixture_is_not_changed():
    cal = FakeCalendar(FIXTURE)
    cal.cancel_event("evt_raj_1")
    assert "status" not in FIXTURE["events"][0]


if __name__ == "__main__":
    tests = [test_availability_returns_tz_and_busy, test_existing_events_show_as_busy,
             test_created_event_becomes_busy, test_double_booking_is_not_blocked,
             test_cancel_keeps_the_event_as_evidence, test_errors_are_returned_not_raised,
             test_fixture_is_not_changed]
    for f in tests:
        f()
        print("PASS ", f.__name__)
    print(f"\n{len(tests)} passed")
