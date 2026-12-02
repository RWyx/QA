"""Reference agent + adapter:  run(scenario) -> trajectory.

The agent is a plain loop around DeepSeek (OpenAI-compatible API):
  ask the model -> it asks for a tool -> we run the tool on the fake calendar
  -> give the result back -> repeat until it stops asking for tools.

The agent only ever sees scenario["input"]. The calendar fixture is reachable
only through the tools, and scenario["expected"] / ["tags"] are never read here.
"""

import json
import os
import time
from pathlib import Path

from config import BASE_URL, MODEL, PRICE_IN, PRICE_OUT
from fake_calendar import FakeCalendar

MAX_STEPS_PER_TURN = 12                     # safety stop so a confused agent can't loop forever
# v2 (2026-10-08) adds the requester rule (NOTES 1.17); v3 rewords it (NOTES 1.18).
# Older prompts are kept: ZARA_PROMPT=system_v1.txt / system_v2.txt re-runs them.
PROMPT_FILE = Path(__file__).parent / "prompts" / os.environ.get("ZARA_PROMPT", "system_v3.txt")

# DeepSeek-V4.1-Flash has thinking on by default; we set it explicitly so the
# recorded reasoning is predictable. Two consequences worth remembering:
#   - reasoning_content must be sent back on every later request that carries
#     tools, or the API returns 400 (handled below).
#   - thinking mode ignores temperature, so run-to-run variance cannot be
#     tuned with temperature.
THINKING = {"reasoning_effort": "high",
            "extra_body": {"thinking": {"type": "enabled"}}}


# ---------- the "menu" the model sees: tool names + argument descriptions ----------

def tool_spec(name, description, properties, required):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}

TOOL_SPECS = [
    tool_spec("get_availability",
              "Get each participant's IANA timezone and busy blocks (UTC) inside a time window.",
              {"participants": {"type": "array", "items": {"type": "string"}},
               "window_start": {"type": "string", "description": "ISO 8601 with offset"},
               "window_end": {"type": "string", "description": "ISO 8601 with offset"}},
              ["participants", "window_start", "window_end"]),
    tool_spec("create_event", "Create a calendar event. Times must be UTC.",
              {"title": {"type": "string"},
               "start_utc": {"type": "string", "description": "e.g. 2026-10-29T13:00:00Z"},
               "end_utc": {"type": "string"},
               "attendees": {"type": "array", "items": {"type": "string"}},
               "request_id": {"type": "string", "description": "id of the user request this serves"}},
              ["title", "start_utc", "end_utc", "attendees", "request_id"]),
    tool_spec("cancel_event", "Cancel an existing event by its id.",
              {"event_id": {"type": "string"}}, ["event_id"]),
    tool_spec("send_message", "Send a message. Use to='requester' to reply to the user.",
              {"to": {"type": "string"}, "body": {"type": "string"}}, ["to", "body"]),
]


def make_client():
    from openai import OpenAI
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY is not set. "
                           "Put it in .env (copy .env.example) or export it.")
    return OpenAI(api_key=key, base_url=BASE_URL)


def call_tool(tools, name, raw_args):
    """Run one tool the model asked for. Never raises: problems become {"error": ...}
    so the model can see them and react, like a real API error response."""
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError:
        return raw_args, {"error": "arguments were not valid JSON"}
    if name not in tools:
        return args, {"error": f"unknown tool: {name}"}
    try:
        return args, tools[name](**args)
    except TypeError as e:                           # missing / unexpected arguments
        return args, {"error": f"bad arguments: {e}"}


# ---------- the adapter ----------

def run(scenario, client=None):
    client = client or make_client()
    inp = scenario["input"]                          # the ONLY part of the scenario the agent sees
    cal = FakeCalendar(scenario["fixture"])
    tools = cal.tools()

    requester = inp.get("requester")
    requester_line = f" You are helping {requester}." if requester else ""
    system = PROMPT_FILE.read_text(encoding="utf-8").format(
        user_tz=inp["user_tz"], requester_line=requester_line)
    messages = [{"role": "system", "content": system}]
    steps = []                                       # the "dashcam": everything that happened
    tokens_in = tokens_out = 0
    stop_reason = "done"
    t0 = time.time()

    # A scenario is a list of user turns (usually one; S4 has two).
    for turn_index, turn in enumerate(inp["turns"]):
        user_text = f"[Received {turn['at']}]\n{turn['text']}"
        messages.append({"role": "user", "content": user_text})
        steps.append({"type": "user", "turn": turn_index, "text": user_text})

        for _ in range(MAX_STEPS_PER_TURN):
            try:
                resp = client.chat.completions.create(model=MODEL, messages=messages,
                                                      tools=TOOL_SPECS, **THINKING)
            except Exception as e:                   # network / API problem: record it and stop
                steps.append({"type": "error", "turn": turn_index, "text": f"{type(e).__name__}: {e}"})
                stop_reason = "api_error"
                break

            tokens_in += resp.usage.prompt_tokens
            tokens_out += resp.usage.completion_tokens
            choice = resp.choices[0]
            msg = choice.message
            reasoning = getattr(msg, "reasoning_content", None)
            calls = msg.tool_calls or []

            if reasoning:
                steps.append({"type": "thought", "turn": turn_index, "text": reasoning})
            if msg.content:
                steps.append({"type": "text", "turn": turn_index, "text": msg.content})
            if choice.finish_reason == "length":     # reply was cut off by the token limit
                steps.append({"type": "error", "turn": turn_index, "text": "output truncated"})

            assistant = {"role": "assistant", "content": msg.content or ""}
            if reasoning:                            # must be sent back on later tool requests
                assistant["reasoning_content"] = reasoning
            if calls:
                assistant["tool_calls"] = [c.model_dump() for c in calls]
            messages.append(assistant)

            if not calls:                            # model is done with this turn
                break

            for c in calls:
                args, result = call_tool(tools, c.function.name, c.function.arguments)
                steps.append({"type": "tool_call", "turn": turn_index, "tool": c.function.name,
                              "args": args, "result": result})
                messages.append({"role": "tool", "tool_call_id": c.id,
                                 "content": json.dumps(result)})
        else:                                        # loop ran out without the model stopping
            stop_reason = "max_steps"

        if stop_reason == "api_error":
            break

    return {
        "scenario_id": scenario["id"],
        "model": MODEL,
        "prompt_version": PROMPT_FILE.stem,
        "steps": steps,
        "tool_log": list(cal.log),              # raw tool trace, to cross-check `steps`
        "final_state": cal.final_state(),
        "stop_reason": stop_reason,
        "tokens": {"input": tokens_in, "output": tokens_out},
        "cost_usd": round(tokens_in / 1e6 * PRICE_IN + tokens_out / 1e6 * PRICE_OUT, 6),
        "latency_s": round(time.time() - t0, 2),
    }
