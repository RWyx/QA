"""Offline tests for agent.run, using a scripted fake model (no API key, no cost)."""

import json
from types import SimpleNamespace as NS

import agent

SCENARIO = {
    "id": "T1",
    "input": {"user_tz": "America/Los_Angeles",
              "turns": [{"at": "2026-10-26T09:00:00-07:00",
                         "text": "Book 30 min Thu Oct 29 9am New York time with Priya and Raj."}]},
    "fixture": {"people": {"Priya": {"tz": "Europe/London", "busy": []},
                           "Raj": {"tz": "America/Los_Angeles", "busy": []}}},
    "expected": {"SECRET": "the agent must never see this"},
}


def tool_call(i, name, args):
    """Build an object shaped like one tool call in an OpenAI response."""
    raw = args if isinstance(args, str) else json.dumps(args)
    return NS(id=f"call_{i}", function=NS(name=name, arguments=raw),
              model_dump=lambda: {"id": f"call_{i}", "type": "function",
                                  "function": {"name": name, "arguments": raw}})


def response(calls=None, content="", reasoning=None):
    msg = NS(content=content, tool_calls=calls, reasoning_content=reasoning)
    return NS(choices=[NS(message=msg, finish_reason="tool_calls" if calls else "stop")],
              usage=NS(prompt_tokens=100, completion_tokens=20))


class FakeClient:
    """Returns the scripted responses in order and remembers what it was sent."""
    def __init__(self, script):
        self.script = list(script)
        self.sent = []
        self.chat = NS(completions=NS(create=self._create))

    def _create(self, **kwargs):
        self.sent.append(json.dumps(kwargs["messages"]))
        return self.script.pop(0)


def test_full_loop():
    client = FakeClient([
        response([tool_call(1, "get_availability",
                            {"participants": ["Priya", "Raj"],
                             "window_start": "2026-10-29T00:00:00Z",
                             "window_end": "2026-10-30T00:00:00Z"})], reasoning="check first"),
        response([tool_call(2, "create_event",
                            {"title": "Sync", "start_utc": "2026-10-29T13:00:00Z",
                             "end_utc": "2026-10-29T13:30:00Z",
                             "attendees": ["Priya", "Raj"], "request_id": "r1"})]),
        response([tool_call(3, "send_message", {"to": "requester", "body": "Booked."})]),
        response(content="Done."),
    ])
    t = agent.run(SCENARIO, client=client)

    assert t["stop_reason"] == "done"
    assert [s["tool"] for s in t["steps"] if s["type"] == "tool_call"] == \
        ["get_availability", "create_event", "send_message"]
    assert len(t["final_state"]["events"]) == 1
    assert t["final_state"]["messages"] == [{"to": "requester", "body": "Booked."}]
    assert t["tokens"] == {"input": 400, "output": 80}
    assert "reasoning_content" in client.sent[1]          # reasoning was passed back
    assert all("SECRET" not in s for s in client.sent)    # no leakage of expected answer


def test_bad_json_becomes_error_not_crash():
    client = FakeClient([response([tool_call(1, "create_event", "{not json")]),
                         response(content="Sorry.")])
    t = agent.run(SCENARIO, client=client)
    call = [s for s in t["steps"] if s["type"] == "tool_call"][0]
    assert call["result"] == {"error": "arguments were not valid JSON"}


def test_api_error_is_recorded():
    class Boom(FakeClient):
        def _create(self, **kwargs):
            raise TimeoutError("network down")
    t = agent.run(SCENARIO, client=Boom([]))
    assert t["stop_reason"] == "api_error"


def test_two_turns_share_one_calendar():
    two = {**SCENARIO, "input": {**SCENARIO["input"], "turns": SCENARIO["input"]["turns"] * 2}}
    create = {"title": "Sync", "start_utc": "2026-10-29T13:00:00Z", "end_utc": "2026-10-29T13:30:00Z",
              "attendees": ["Priya", "Raj"], "request_id": "r1"}
    client = FakeClient([response([tool_call(1, "create_event", create)]), response(content="ok"),
                         response([tool_call(2, "create_event", create)]), response(content="ok")])
    t = agent.run(two, client=client)
    assert len(t["final_state"]["events"]) == 2           # duplicate is allowed, graders catch it


if __name__ == "__main__":
    tests = [test_full_loop, test_bad_json_becomes_error_not_crash,
             test_api_error_is_recorded, test_two_turns_share_one_calendar]
    for f in tests:
        f()
        print("PASS ", f.__name__)
    print(f"\n{len(tests)} passed")
