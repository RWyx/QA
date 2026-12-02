"""Tests for report.py: a canned run directory, no API calls."""

import json
import tempfile
from pathlib import Path

from report import passed, render, why


def grade_row(sid, outcome=True, completed=True, occurred=None):
    reason = "ok" if outcome else "no event was created"
    if not completed:
        reason += " [not completed: no final reply to the requester]"
    return {"Scenario_ID": sid, "Run": 1, "Completed": completed, "Pass": None,
            "Outcome": outcome, "Outcome_Reason": reason, "Process": True,
            "Process_Reason": "process checks passed", "Communication": None,
            "Error_Expected": ["safety"], "Error_Occurred": occurred or [], "Stop_Reason": "done"}


def test_pass_and_why():
    assert passed(grade_row("A")) and why(grade_row("A")) == ""
    assert not passed(grade_row("A", completed=False))
    assert why(grade_row("A", completed=False)) == "not completed: no final reply to the requester"
    assert passed({**grade_row("A"), "Pass": False}) is False          # judge verdict wins


def test_render_lists_numbers_and_failures():
    summary = {
        "generated_at": "2026-10-08T00:00:00Z", "adapter": "agent", "runs_per_scenario": 1,
        "pass_definition": "deterministic pass", "scenarios_run": ["A", "B", "C"],
        "overall": {"pass@1": 1 / 3, "pass^1": 1 / 3, "passing_runs": 1, "total_runs": 3,
                    "scenarios_all_runs_pass": 1, "scenarios": 3},
        "by_primary_tag": {"safety": {"scenarios": ["A", "B", "C"], "failures": 2, "pass@1": 1 / 3}},
        "by_error_occurred": {"missed_clarification": {"count": 1, "rate": 1 / 3}},
        "cost": {"total_usd": 0.03, "cost_per_passing_run_usd": 0.01, "latency_per_passing_run_s": 2.0},
        "incomplete_runs": [],
    }
    grades = [grade_row("C", completed=False), grade_row("A"),
              grade_row("B", outcome=False, occurred=["missed_clarification"])]
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
        (d / "grades.jsonl").write_text("".join(json.dumps(g) + "\n" for g in grades), encoding="utf-8")
        (d / "trajectories.jsonl").write_text(json.dumps({"model": "m", "prompt_version": "v2"}) + "\n",
                                              encoding="utf-8")
        md = render(d)
    assert "| pass@1 | 33.3% (1/3 runs) |" in md
    assert "| safety | 3 | 33.3% | 2 |" in md
    assert "| missed_clarification | 1 | 33.3% | designed |" in md
    assert "| tool_misuse | 0 | not observed | observed-only |" in md
    assert "failed without a category (e.g. no reply sent)* | 1 |" in md
    # failed runs in suite order (B before C), with the reason
    assert md.index("| B | 1 | safety | no event was created") < md.index("| C | 1 | safety | not completed")


def test_render_with_no_passing_run():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        summary = {"generated_at": "t", "adapter": "a", "runs_per_scenario": 1, "pass_definition": "p",
                   "scenarios_run": ["A"], "by_primary_tag": {}, "by_error_occurred": {},
                   "overall": {"pass@1": 0.0, "pass^1": 0.0, "passing_runs": 0, "total_runs": 1,
                               "scenarios_all_runs_pass": 0, "scenarios": 1},
                   "cost": {"total_usd": 0.0, "cost_per_passing_run_usd": None,
                            "latency_per_passing_run_s": None}, "incomplete_runs": []}
        (d / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
        (d / "grades.jsonl").write_text(json.dumps(grade_row("A", outcome=False)) + "\n", encoding="utf-8")
        (d / "trajectories.jsonl").write_text("{}\n", encoding="utf-8")
        assert "| Cost per passing run | — |" in render(d)


if __name__ == "__main__":
    tests = [test_pass_and_why, test_render_lists_numbers_and_failures, test_render_with_no_passing_run]
    for t in tests:
        t()
        print(f"PASS  {t.__name__}")
    print(f"\n{len(tests)} passed")
