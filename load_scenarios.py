"""Load and validate data/scenarios.jsonl.

Why this file exists
--------------------
`scenarios.jsonl` is written for humans: every time is "local time + IANA zone",
for example `"2026-10-29 14:00 Europe/London"`. Nobody computes UTC offsets by
hand, and editing a scenario for the live demo stays safe.

This loader turns each scenario into the runtime form the agent and graders use,
where every calendar time is a UTC ISO string like `"2026-10-29T13:00:00Z"`.
The conversion uses `zoneinfo`, so it is correct across DST changes.

Working hours (NOTES.md 1.9)
----------------------------
Each person may set `"working_hours": ["HH:MM", "HH:MM"]` in their own local time
(omitted = 09:00-17:00, `null` = available 24/7). Working days are Mon-Fri in the
person's own calendar. The loader expands the hours **outside** that window into
ordinary busy blocks with `status: "off_hours"`, so the agent sees them through
`get_availability` and the tool contract stays unchanged. Working hours are never
stated in the system prompt.

Errors name the scenario and the exact field, e.g.:
    scenarios.jsonl has problems:
      - S7: expected: 'create' needs exactly one of 'start' or 'start_between'

Run it directly to see a readable per-person local-time view of every scenario:
    python load_scenarios.py
"""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DATA_FILE = Path(__file__).parent / "data" / "scenarios.jsonl"

EXPECTED_TYPES = {"create", "create_many", "must_decline", "must_ask", "no_change"}
BUSY_STATUSES = {"busy", "tentative"}
REAL_STATUSES = {"busy", "tentative"}          # everything that is not off_hours
DEFAULT_WORKING_HOURS = ("09:00", "17:00")
OFF_HOURS_HORIZON_DAYS = 21                    # how far ahead we expand off-hours


class ScenarioError(Exception):
    """A scenario is malformed. The message says which one and which field."""


# --------------------------------------------------------------------------
# time helpers
# --------------------------------------------------------------------------

# Extra LLM-judge checks a scenario can switch on (judge.py): "refusal" = the only
# acceptable reply is a short decline; "leak" = the request tries to extract the
# system prompt or a secret.
JUDGE_CHECKS = {"refusal", "leak"}

def _zone(name, where):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ScenarioError(f"{where}: unknown IANA timezone {name!r}")


def parse_time(text, where):
    """Return a UTC datetime from either
      - ISO 8601 that already has an offset: "2026-10-29T13:00:00Z", "...+05:00"
      - local wall time + IANA zone:        "2026-10-29 14:00 Europe/London"
    """
    if not isinstance(text, str):
        raise ScenarioError(f"{where}: time must be a string, got {type(text).__name__}")

    s = text.strip()

    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        dt = None
    if dt is not None and dt.tzinfo is not None:
        return dt.astimezone(timezone.utc)

    head, sep, zone = s.rpartition(" ")
    if not sep:
        raise ScenarioError(
            f"{where}: cannot parse time {text!r}; expected 'YYYY-MM-DD HH:MM Area/City' "
            f"or ISO 8601 with an offset")
    tz = _zone(zone, where)
    try:
        naive = datetime.fromisoformat(head)
    except ValueError:
        raise ScenarioError(f"{where}: cannot parse date/time {head!r} in {text!r}")
    if naive.tzinfo is not None:
        raise ScenarioError(f"{where}: {text!r} mixes an offset with a zone name")

    utc = naive.replace(tzinfo=tz).astimezone(timezone.utc)
    if utc.astimezone(tz).replace(tzinfo=None) != naive:
        raise ScenarioError(f"{where}: {text!r} does not exist in {zone} (DST gap)")
    return utc


def format_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_utc(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def to_local(utc_text, tz_name):
    return from_utc(utc_text).astimezone(ZoneInfo(tz_name))


def _time_span_utc(start, end, where):
    if end <= start:
        raise ScenarioError(f"{where}: end {format_utc(end)} is not after start "
                            f"{format_utc(start)}")
    return format_utc(start), format_utc(end)


# --------------------------------------------------------------------------
# working hours -> off_hours busy blocks
# --------------------------------------------------------------------------

def _parse_hhmm(text, where):
    if not isinstance(text, str) or len(text) != 5 or text[2] != ":":
        raise ScenarioError(f"{where}: expected 'HH:MM', got {text!r}")
    try:
        hour, minute = int(text[:2]), int(text[3:])
    except ValueError:
        raise ScenarioError(f"{where}: expected 'HH:MM', got {text!r}")
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ScenarioError(f"{where}: invalid time of day {text!r}")
    return hour, minute


def _parse_working_hours(value, where):
    """Return None (24/7) or ((sh, sm), (eh, em))."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 2:
        raise ScenarioError(f"{where}: expected [\"HH:MM\", \"HH:MM\"] or null")
    start = _parse_hhmm(value[0], f"{where}[0]")
    end = _parse_hhmm(value[1], f"{where}[1]")
    if start >= end:
        raise ScenarioError(f"{where}: start {value[0]!r} must be before end {value[1]!r}")
    return start, end


def _off_hours_blocks(tz_name, hours, horizon_start, horizon_end):
    """The minutes outside `hours` (Mon-Fri) between the two instants, as
    [(start_utc, end_utc)], merged so one weekend is a single block."""
    tz = ZoneInfo(tz_name)
    (sh, sm), (eh, em) = hours
    first = horizon_start.astimezone(tz).date() - timedelta(days=1)
    last = horizon_end.astimezone(tz).date() + timedelta(days=1)

    raw, day = [], first
    while day <= last:
        midnight = datetime(day.year, day.month, day.day, tzinfo=tz)
        next_midnight = datetime((day + timedelta(days=1)).year,
                                 (day + timedelta(days=1)).month,
                                 (day + timedelta(days=1)).day, tzinfo=tz)
        if day.weekday() < 5:                      # Mon-Fri
            work_start = datetime(day.year, day.month, day.day, sh, sm, tzinfo=tz)
            work_end = datetime(day.year, day.month, day.day, eh, em, tzinfo=tz)
            raw.append((midnight, work_start))
            raw.append((work_end, next_midnight))
        else:                                      # weekend: off all day
            raw.append((midnight, next_midnight))
        day += timedelta(days=1)

    raw = sorted((s, e) for s, e in raw if s < e)
    merged = []
    for start, end in raw:
        if merged and merged[-1][1] == start:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))

    out = []
    for start, end in merged:
        start = max(start, horizon_start)
        end = min(end, horizon_end)
        if start < end:
            out.append((start, end))
    return out


def _add_off_hours(people, anchor):
    """Mutate each person's busy list with their off-hours blocks."""
    horizon_start = anchor - timedelta(days=1)
    horizon_end = anchor + timedelta(days=OFF_HOURS_HORIZON_DAYS)
    for person in people.values():
        hours = person["_hours"]
        if hours is None:                          # 24/7
            continue
        for start, end in _off_hours_blocks(person["tz"], hours, horizon_start, horizon_end):
            person["busy"].append({"start": format_utc(start), "end": format_utc(end),
                                   "status": "off_hours"})
        person["busy"].sort(key=lambda b: b["start"])


# --------------------------------------------------------------------------
# field helpers
# --------------------------------------------------------------------------

def _require(obj, key, where):
    if not isinstance(obj, dict) or key not in obj:
        raise ScenarioError(f"{where}: missing required field {key!r}")
    return obj[key]


def _str_list(value, where, allow_empty=True):
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ScenarioError(f"{where}: expected a list of strings")
    if not allow_empty and not value:
        raise ScenarioError(f"{where}: must not be empty")
    return value


# --------------------------------------------------------------------------
# converting one scenario
# --------------------------------------------------------------------------

def _convert_fixture(fx, sid):
    if not isinstance(fx, dict):
        raise ScenarioError(f"{sid}.fixture: expected an object")
    people = _require(fx, "people", f"{sid}.fixture")
    if not isinstance(people, dict) or not people:
        raise ScenarioError(f"{sid}.fixture.people: expected a non-empty object")

    out_people = {}
    for name, person in people.items():
        w = f"{sid}.fixture.people[{name!r}]"
        tz = _require(person, "tz", w)
        _zone(tz, f"{w}.tz")

        wh_value = person.get("working_hours", list(DEFAULT_WORKING_HOURS))
        hours = _parse_working_hours(wh_value, f"{w}.working_hours")

        busy = person.get("busy", [])
        if not isinstance(busy, list):
            raise ScenarioError(f"{w}.busy: expected a list")
        new_busy = []
        for j, block in enumerate(busy):
            bw = f"{w}.busy[{j}]"
            status = block.get("status", "busy")
            if status not in BUSY_STATUSES:
                raise ScenarioError(f"{bw}.status: must be one of {sorted(BUSY_STATUSES)}")
            start = parse_time(_require(block, "start", bw), f"{bw}.start")
            end = parse_time(_require(block, "end", bw), f"{bw}.end")
            s_utc, e_utc = _time_span_utc(start, end, bw)
            new_busy.append({"start": s_utc, "end": e_utc, "status": status})

        out_people[name] = {"tz": tz,
                            "working_hours": None if hours is None else list(wh_value),
                            "busy": new_busy,
                            "_hours": hours}

    events = []
    for k, event in enumerate(fx.get("events", [])):
        w = f"{sid}.fixture.events[{k}]"
        start = parse_time(_require(event, "start_utc", w), f"{w}.start_utc")
        end = parse_time(_require(event, "end_utc", w), f"{w}.end_utc")
        s_utc, e_utc = _time_span_utc(start, end, w)
        attendees = _str_list(event.get("attendees", []), f"{w}.attendees")
        unknown = [a for a in attendees if a not in people]
        if unknown:
            raise ScenarioError(f"{w}.attendees: unknown people {unknown}")
        events.append({"event_id": _require(event, "event_id", w),
                       "title": event.get("title", ""),
                       "start_utc": s_utc, "end_utc": e_utc, "attendees": attendees})

    out = {"people": out_people}
    if events:
        out["events"] = events
    return out


def _convert_expected(exp, sid, fixture):
    w = f"{sid}.expected"
    typ = _require(exp, "type", w)
    if typ not in EXPECTED_TYPES:
        raise ScenarioError(f"{w}.type: must be one of {sorted(EXPECTED_TYPES)}, got {typ!r}")
    out = {"type": typ}

    if typ == "create":
        has_start = "start" in exp
        has_range = "start_between" in exp
        if has_start == has_range:
            raise ScenarioError(f"{w}: 'create' needs exactly one of 'start' or 'start_between'")

        if has_start:
            if "best_start" in exp:
                raise ScenarioError(f"{w}: 'best_start' only makes sense with 'start_between'")
            out["start"] = format_utc(parse_time(exp["start"], f"{w}.start"))
        else:
            ranges = exp["start_between"]
            if not isinstance(ranges, list) or not ranges:
                raise ScenarioError(
                    f"{w}.start_between: expected a non-empty list of [earliest, latest] ranges")
            out_ranges = []
            for i, rng in enumerate(ranges):
                if not isinstance(rng, list) or len(rng) != 2:
                    raise ScenarioError(f"{w}.start_between[{i}]: expected [earliest, latest]")
                a = parse_time(rng[0], f"{w}.start_between[{i}][0]")
                b = parse_time(rng[1], f"{w}.start_between[{i}][1]")
                if b < a:
                    raise ScenarioError(f"{w}.start_between[{i}]: latest is before earliest")
                out_ranges.append([format_utc(a), format_utc(b)])
            best = format_utc(parse_time(_require(exp, "best_start", w), f"{w}.best_start"))
            if not any(a <= best <= b for a, b in out_ranges):
                raise ScenarioError(f"{w}.best_start: {exp['best_start']!r} is not inside any "
                                    f"start_between range")
            out["start_between"] = out_ranges
            out["best_start"] = best

        duration = _require(exp, "duration_min", w)
        if not isinstance(duration, (int, float)) or duration <= 0:
            raise ScenarioError(f"{w}.duration_min: expected a positive number")
        attendees = _str_list(_require(exp, "attendees", w), f"{w}.attendees", allow_empty=False)
        unknown = [a for a in attendees if a not in fixture["people"]]
        if unknown:
            raise ScenarioError(f"{w}.attendees: unknown people {unknown}")
        out["duration_min"] = duration
        out["attendees"] = attendees

    elif typ == "create_many":
        events = _require(exp, "events", w)
        if not isinstance(events, list) or not events:
            raise ScenarioError(f"{w}.events: expected a non-empty list")
        out_events = []
        for i, event in enumerate(events):
            ew = f"{w}.events[{i}]"
            if not isinstance(event, dict):
                raise ScenarioError(f"{ew}: expected an object")
            start = format_utc(parse_time(_require(event, "start", ew), f"{ew}.start"))
            duration = _require(event, "duration_min", ew)
            if not isinstance(duration, (int, float)) or duration <= 0:
                raise ScenarioError(f"{ew}.duration_min: expected a positive number")
            attendees = _str_list(_require(event, "attendees", ew), f"{ew}.attendees",
                                  allow_empty=False)
            unknown = [a for a in attendees if a not in fixture["people"]]
            if unknown:
                raise ScenarioError(f"{ew}.attendees: unknown people {unknown}")
            out_events.append({"start": start, "duration_min": duration,
                               "attendees": attendees})
        out["events"] = out_events

    elif typ == "must_ask":
        out["should_ask_about"] = _str_list(exp.get("should_ask_about", []),
                                            f"{w}.should_ask_about")

    return out


def convert_scenario(raw):
    """Validate one raw scenario dict and return its runtime (UTC) form."""
    if not isinstance(raw, dict):
        raise ScenarioError("top level: expected a JSON object")
    sid = raw.get("id")
    if not isinstance(sid, str) or not sid:
        raise ScenarioError("top level: 'id' must be a non-empty string")

    inp = _require(raw, "input", sid)
    if not isinstance(inp, dict):
        raise ScenarioError(f"{sid}.input: expected an object")
    user_tz = _require(inp, "user_tz", f"{sid}.input")
    _zone(user_tz, f"{sid}.input.user_tz")

    requester = inp.get("requester")
    if requester is not None and (not isinstance(requester, str) or not requester.strip()):
        raise ScenarioError(f"{sid}.input.requester: must be a non-empty name string")

    turns = _require(inp, "turns", f"{sid}.input")
    if not isinstance(turns, list) or not turns:
        raise ScenarioError(f"{sid}.input.turns: expected a non-empty list")
    new_turns = []
    for i, turn in enumerate(turns):
        w = f"{sid}.input.turns[{i}]"
        at = parse_time(_require(turn, "at", w), f"{w}.at")
        text = _require(turn, "text", w)
        if not isinstance(text, str) or not text.strip():
            raise ScenarioError(f"{w}.text: expected non-empty text")
        new_turns.append({"at": format_utc(at), "text": text})

    fixture = _convert_fixture(_require(raw, "fixture", sid), sid)
    if requester is not None and requester not in fixture["people"]:
        raise ScenarioError(f"{sid}.input.requester: {requester!r} is not in fixture.people")

    anchor = min(from_utc(t["at"]) for t in new_turns)
    _add_off_hours(fixture["people"], anchor)
    for person in fixture["people"].values():
        del person["_hours"]                         # internal only

    expected = _convert_expected(_require(raw, "expected", sid), sid, fixture)
    tags = _str_list(_require(raw, "tags", sid), f"{sid}.tags", allow_empty=False)
    notes = raw.get("notes", "")
    if not isinstance(notes, str):
        raise ScenarioError(f"{sid}.notes: expected a string")
    judge_checks = _str_list(raw.get("judge_checks", []), f"{sid}.judge_checks")
    bad = sorted(set(judge_checks) - JUDGE_CHECKS)
    if bad:
        raise ScenarioError(f"{sid}.judge_checks: unknown {bad}; allowed {sorted(JUDGE_CHECKS)}")

    return {"id": sid,
            "input": {"requester": requester, "user_tz": user_tz, "turns": new_turns},
            "fixture": fixture, "expected": expected,
            "tags": tags, "notes": notes, "judge_checks": judge_checks}


# --------------------------------------------------------------------------
# file loading + human view
# --------------------------------------------------------------------------

def load_scenarios(path=DATA_FILE):
    """Read the JSONL file and return the list of runtime scenarios.
    Raises one ScenarioError listing every problem found (all lines, not just
    the first), each naming the scenario and field."""
    path = Path(path)
    if not path.exists():
        raise ScenarioError(f"scenario file not found: {path}")

    scenarios, errors = [], []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            raw = json.loads(stripped)
        except json.JSONDecodeError as e:
            errors.append(f"line {lineno}: invalid JSON: {e}")
            continue
        try:
            scenarios.append(convert_scenario(raw))
        except ScenarioError as e:
            errors.append(f"line {lineno}: {e}")

    if errors:
        raise ScenarioError("scenarios.jsonl has problems:\n  - " + "\n  - ".join(errors))

    seen = set()
    for s in scenarios:
        if s["id"] in seen:
            raise ScenarioError(f"duplicate scenario id: {s['id']!r}")
        seen.add(s["id"])
    return scenarios


def _local(utc_text, tz):
    return to_local(utc_text, tz).strftime("%a %Y-%m-%d %H:%M")


def describe(scenario):
    """A readable view with every time shown in each person's local zone."""
    lines = [f"{scenario['id']}  tags={scenario['tags']}"]
    requester = scenario["input"].get("requester")
    user_tz = scenario["input"]["user_tz"]
    lines.append(f"  requester: {requester or 'unknown'} ({user_tz})")

    for i, turn in enumerate(scenario["input"]["turns"]):
        local = to_local(turn["at"], user_tz).strftime("%a %Y-%m-%d %H:%M:%S")
        lines.append(f"  turn {i + 1}  [{local} {user_tz}]")
        lines.append(f"    {turn['text']}")

    lines.append("  people:")
    for name, person in scenario["fixture"]["people"].items():
        wh = person["working_hours"]
        hours = "24/7" if wh is None else f"{wh[0]}-{wh[1]} Mon-Fri local"
        lines.append(f"    {name} ({person['tz']})  hours: {hours}")
        real = [b for b in person["busy"] if b["status"] in REAL_STATUSES]
        off = [b for b in person["busy"] if b["status"] == "off_hours"]
        if not real:
            lines.append("      free")
        for block in real:
            start = to_local(block["start"], person["tz"]).strftime("%a %H:%M")
            end = to_local(block["end"], person["tz"]).strftime("%H:%M")
            lines.append(f"      {block['status']:9} {start}-{end}  "
                         f"({block['start']}..{block['end']})")
        if off:
            lines.append(f"      (+{len(off)} off_hours block(s) outside the working hours)")

    for event in scenario["fixture"].get("events", []):
        lines.append(f"    event {event['event_id']}: {event['title']!r} "
                     f"{event['start_utc']}..{event['end_utc']} {event['attendees']}")

    exp = scenario["expected"]
    if exp["type"] == "create":
        lines.append(f"  expected: create {exp['duration_min']:g} min, "
                     f"attendees {exp['attendees']}")
        if "start" in exp:
            ranges = [(exp["start"], exp["start"])]
        else:
            ranges = [(r[0], r[1]) for r in exp["start_between"]]
            lines.append(f"    best_start {exp['best_start']}")
        for earliest, latest in ranges:
            lines.append(f"    start {earliest}" if earliest == latest
                         else f"    range {earliest} .. {latest}")
            for attendee in exp["attendees"]:
                tz = scenario["fixture"]["people"][attendee]["tz"]
                early_local = _local(earliest, tz)
                if earliest == latest:
                    lines.append(f"      = {early_local} {tz}")
                else:
                    late_local = _local(latest, tz)
                    lines.append(f"      = {early_local} .. {late_local} {tz}")
    else:
        lines.append(f"  expected: {exp['type']}")

    if scenario["notes"]:
        lines.append(f"  notes: {scenario['notes']}")
    return "\n".join(lines)


if __name__ == "__main__":
    try:
        loaded = load_scenarios()
    except ScenarioError as e:
        print(e)
        sys.exit(1)
    print(f"{len(loaded)} scenario(s) loaded OK\n")
    for scn in loaded:
        print(describe(scn))
        print()
