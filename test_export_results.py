"""Tests for export_results.py: canned run files in a temp dir, no API calls."""

import json
import tempfile
from pathlib import Path

import openpyxl

from export_results import COLUMNS, export, reply_text, tool_log, tools_used


def grade_row(sid, run, outcome=True):
    return {"Scenario_ID": sid, "Run": run, "Completed": True, "Pass": None,
            "Outcome": outcome, "Outcome_Reason": "ok" if outcome else "no event was created",
            "Process": True, "Process_Reason": "process checks passed",
            "Communication": None, "Communication_Reason": "LLM judge not implemented",
            "Error_Expected": ["time_calculation"],
            "Error_Occurred": [] if outcome else ["instruction_violation"],
            "Redundant_Calls": 0, "Tokens": {"input": 100, "output": 20},
            "Cost_USD": 0.01, "Latency_s": 3.0, "Stop_Reason": "done"}


def trajectory(sid, run, body=None, chat=None):
    messages = [{"to": "requester", "body": body}] if body else []
    steps = [{"type": "thought", "turn": 0, "text": "let me check"},
             {"type": "tool_call", "turn": 0, "tool": "get_availability",
              "args": {"participants": ["Priya"]},
              "result": {"Priya": {"tz": "Europe/London", "busy": [{"start": "a", "end": "b"}]}}},
             {"type": "tool_call", "turn": 0, "tool": "send_message",
              "args": {"to": "requester", "body": body or ""}, "result": {"status": "ok"}}]
    if chat:
        steps = [{"type": "text", "turn": 0, "text": chat}]
    return {"scenario_id": sid, "run": run, "steps": steps,
            "final_state": {"events": [], "messages": messages}}


def write_run(d, grades, trajectories):
    (d / "grades.jsonl").write_text("".join(json.dumps(g) + "\n" for g in grades), encoding="utf-8")
    (d / "trajectories.jsonl").write_text("".join(json.dumps(t) + "\n" for t in trajectories), encoding="utf-8")


def column(ws, name):
    i = [c.value for c in ws[1]].index(name) + 1
    return [ws.cell(row=r, column=i).value for r in range(2, ws.max_row + 1)]


def test_text_helpers():
    t = trajectory("X", 1, body="Booked.")
    assert reply_text(t) == "[to requester] Booked."
    assert "LeetCode" in reply_text(trajectory("X", 1, chat="Here is LeetCode 42"))
    assert reply_text({"steps": [], "final_state": {"messages": []}}) == "(no reply)"
    assert tools_used(t) == "get_availability x1, send_message x1"
    assert "Priya: 1 busy block(s)" in tool_log(t)


def test_export_writes_one_results_table():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        # written out of order, like a threaded run
        write_run(d, [grade_row("S2", 1, outcome=False), grade_row("S1b", 2), grade_row("S1b", 1)],
                  [trajectory("S1b", 1, body="Booked 13:00Z."), trajectory("S1b", 2, body="Booked again?"),
                   trajectory("S2", 1, body="Nothing fits.")])
        out, n = export(d)
        assert n == 3 and out == d / "results.xlsx"

        wb = openpyxl.load_workbook(out)
        assert wb.sheetnames == ["Results"]
        ws = wb["Results"]
        assert [c.value for c in ws[1]] == [name for name, _, _ in COLUMNS]
        assert all(c.comment for c in ws[1])                     # every header explained
        # suite order (S1b before S2), runs ascending, content matched by (id, run)
        assert column(ws, "Scenario_ID") == ["S1b", "S1b", "S2"]
        assert column(ws, "Run") == [1, 2, 1]
        assert column(ws, "Pass") == ["PASS", "PASS", "FAIL"]
        assert column(ws, "Outcome") == ["TRUE", "TRUE", "FALSE"]
        assert column(ws, "Communication") == [None, None, None]  # blank until the judge exists
        assert column(ws, "Tokens") == [120, 120, 120]
        assert column(ws, "Agent_Reply")[2] == "[to requester] Nothing fits."
        assert column(ws, "Agent_Thinking")[0] == "[turn 1] let me check"
        assert column(ws, "Human_Verdict") == [None, None, None]

        try:                                   # a second export must not wipe hand labels
            export(d)
        except FileExistsError:
            pass
        else:
            raise AssertionError("expected FileExistsError")
        export(d, force=True)


if __name__ == "__main__":
    tests = [test_text_helpers, test_export_writes_one_results_table]
    for t in tests:
        t()
        print(f"PASS  {t.__name__}")
    print(f"\n{len(tests)} passed")
