"""Run ONE scenario through the reference agent and print a readable trace.

Usage:
    python run_scenario.py            # runs the first scenario (S1)
    python run_scenario.py S2

A cheap single-run debugging tool: it shows every thought, tool call and reply,
but does not grade. For graded runs use run_suite.py. The raw trajectory is
saved as runs/<id>.json so it can be inspected by hand.
"""

import json
import sys
from pathlib import Path

import agent
from load_scenarios import load_scenarios

RUNS_DIR = Path(__file__).parent / "runs"


def brief(value, limit=500):
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "...(truncated)"


def print_trajectory(t):
    print(f"\n=== {t['scenario_id']}  model={t['model']}  stop={t['stop_reason']} ===")
    for step in t["steps"]:
        kind = step["type"]
        if kind == "user":
            print(f"\n[user] {step['text']}")
        elif kind == "thought":
            print(f"\n[thought]\n{step['text']}")
        elif kind == "text":
            print(f"\n[text] {step['text']}")
        elif kind == "tool_call":
            print(f"\n[tool] {step['tool']}({brief(step['args'])}) -> {brief(step['result'])}")
        elif kind == "error":
            print(f"\n[error] {step['text']}")

    print("\n--- final calendar ---")
    print(brief(t["final_state"], 2000))
    print("\n--- messages the agent sent ---")
    print(brief(t["final_state"]["messages"], 2000))
    print(f"\ntokens={t['tokens']}  cost=${t['cost_usd']}  latency={t['latency_s']}s")


def main():
    # Windows consoles default to a legacy code page (e.g. GBK) that cannot
    # encode emoji the model likes to put in replies. Force UTF-8 output.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    scenarios = load_scenarios()
    sid = sys.argv[1] if len(sys.argv) > 1 else scenarios[0]["id"]
    scenario = next((s for s in scenarios if s["id"] == sid), None)
    if scenario is None:
        print(f"no scenario with id {sid!r}. available: {[s['id'] for s in scenarios]}")
        sys.exit(1)

    trajectory = agent.run(scenario)

    # Save first, so a printing problem never loses a paid-for trajectory.
    RUNS_DIR.mkdir(exist_ok=True)
    out = RUNS_DIR / f"{sid}.json"
    out.write_text(json.dumps(trajectory, indent=2, ensure_ascii=False), encoding="utf-8")

    print_trajectory(trajectory)
    print(f"\nsaved {out}")


if __name__ == "__main__":
    main()
