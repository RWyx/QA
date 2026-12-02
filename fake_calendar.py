"""A fake in-memory calendar that the scheduling agent is tested against.

All times are UTC strings like '2026-10-29T13:00:00Z'.

Deliberately NOT prevented here (the graders catch these instead):
  - double booking: create_event works even if it overlaps a busy block
  - duplicates: the same request can create two events
If the fake calendar blocked them, the agent's mistakes would be hidden.
"""

from datetime import datetime, timezone


def parse_time(text):
    """Turn a string like '2026-10-29T13:00:00Z' into a UTC datetime.
    Raises ValueError if the text has no timezone (a naive time is ambiguous)."""
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError(f"time has no timezone: {text!r}")
    return dt.astimezone(timezone.utc)


def format_time(dt):
    """Turn a datetime back into '2026-10-29T13:00:00Z'."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def overlaps(start1, end1, start2, end2):
    """True if the time range [start1, end1) overlaps [start2, end2)."""
    return start1 < end2 and start2 < end1


class FakeCalendar:
    def __init__(self, fixture):
        # fixture looks like:
        # {"people": {"Priya": {"tz": "Europe/London",
        #                       "busy": [{"start": "...Z", "end": "...Z", "status": "busy"}]}},
        #  "events": [{"event_id": "evt_raj_1", "title": "Standup",
        #              "start_utc": "...Z", "end_utc": "...Z", "attendees": ["Raj"]}]}
        # "busy" = time someone is busy with no event behind it (cannot be cancelled).
        # "events" = real meetings already on the calendar (have an id, can be cancelled).
        self.people = fixture["people"]
        self.events = {}                       # event_id -> event dict
        for e in fixture.get("events", []):
            self.events[e["event_id"]] = {**e, "status": "confirmed", "preexisting": True}
        self.messages = []                     # everything sent with send_message
        self.log = []                          # every tool call, in order
        self.next_id = 1

    # ---------- tool 1 ----------
    def get_availability(self, participants, window_start, window_end):
        """Busy blocks + timezone for each participant inside the window."""
        args = {"participants": participants, "window_start": window_start,
                "window_end": window_end}
        try:
            ws, we = parse_time(window_start), parse_time(window_end)
        except (ValueError, TypeError) as e:
            return self._record("get_availability", args, {"error": str(e)})

        result = {}
        for name in participants:
            if name not in self.people:
                result[name] = {"error": f"unknown person: {name}"}
                continue
            blocks = []
            for b in self.people[name]["busy"]:
                if overlaps(parse_time(b["start"]), parse_time(b["end"]), ws, we):
                    blocks.append({"start": b["start"], "end": b["end"],
                                   "status": b.get("status", "busy")})
            for e in self.events.values():
                if (e["status"] == "confirmed" and name in e["attendees"]
                        and overlaps(parse_time(e["start_utc"]), parse_time(e["end_utc"]), ws, we)):
                    blocks.append({"start": e["start_utc"], "end": e["end_utc"], "status": "busy"})
            blocks.sort(key=lambda b: b["start"])
            result[name] = {"tz": self.people[name]["tz"], "busy": blocks}
        return self._record("get_availability", args, result)

    # ---------- tool 2 ----------
    def create_event(self, title, start_utc, end_utc, attendees, request_id):
        args = {"title": title, "start_utc": start_utc, "end_utc": end_utc,
                "attendees": attendees, "request_id": request_id}
        try:
            start, end = parse_time(start_utc), parse_time(end_utc)
        except (ValueError, TypeError) as e:
            return self._record("create_event", args, {"error": str(e)})
        if end <= start:
            return self._record("create_event", args, {"error": "end_utc must be after start_utc"})
        unknown = [a for a in attendees if a not in self.people]
        if unknown:
            return self._record("create_event", args, {"error": f"unknown attendees: {unknown}"})

        event_id = f"evt_{self.next_id}"
        self.next_id += 1
        self.events[event_id] = {"event_id": event_id, "title": title,
                                 "start_utc": format_time(start), "end_utc": format_time(end),
                                 "attendees": list(attendees), "request_id": request_id,
                                 "status": "confirmed", "preexisting": False}
        return self._record("create_event", args, {"event_id": event_id})

    # ---------- tool 3 ----------
    def cancel_event(self, event_id):
        event = self.events.get(event_id)
        if event is None:
            result = {"error": f"no such event: {event_id}"}
        elif event["status"] == "cancelled":
            result = {"error": f"already cancelled: {event_id}"}
        else:
            event["status"] = "cancelled"          # keep it, so graders can see it happened
            result = {"status": "ok"}
        return self._record("cancel_event", {"event_id": event_id}, result)

    # ---------- tool 4 ----------
    def send_message(self, to, body):
        self.messages.append({"to": to, "body": body})
        return self._record("send_message", {"to": to, "body": body}, {"status": "ok"})

    # ---------- used by the agent loop and the graders ----------
    def tools(self):
        """Tool name -> method, so the agent loop can look tools up by name."""
        return {"get_availability": self.get_availability,
                "create_event": self.create_event,
                "cancel_event": self.cancel_event,
                "send_message": self.send_message}

    def final_state(self):
        return {"events": list(self.events.values()), "messages": list(self.messages)}

    def _record(self, tool, args, result):
        self.log.append({"tool": tool, "args": args, "result": result})
        return result
