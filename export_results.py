"""Turn one suite run into one Excel table: runs/<ts>/results.xlsx (sheet "Results").

Usage:
    python export_results.py                  # newest runs/<ts>/ that has grades.jsonl
    python export_results.py runs/<ts>/
    python export_results.py runs/<ts>/ --force   # overwrite an existing results.xlsx

One row per run: the three graders' verdicts, then what the agent actually did
(its reply, its thinking, the tools it called), then two yellow columns for your
hand labels. The run's numbers go to report.md (report.py), not here.
Every header has a comment explaining the column. Needs openpyxl
(Anaconda `python` has it).
"""

import json
import sys
from collections import Counter
from pathlib import Path

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from load_scenarios import load_scenarios
from report import newest_run_dir, passed, read_jsonl, read_labels

MAX_CELL = 32000            # Excel's hard limit is 32,767 characters per cell

# (header, width, what the column means)
COLUMNS = [
    ("Scenario_ID", 26, "Scenario id."),
    ("Run", 5, "Run number (1..N)."),
    ("Completed", 11, "TRUE if the run ended normally (Stop_Reason = done) AND the agent sent a "
                      "final reply to the requester with send_message."),
    ("Pass", 8, "PASS = Completed + Outcome + Process (+ Communication once the LLM judge exists)."),
    ("Outcome", 10, "Grader 1 (rules): does the final calendar match the expected result - the right "
                    "event booked, or nothing booked when it should decline / ask?"),
    ("Outcome_Reason", 36, "Grader 1's one-line reason."),
    ("Process", 10, "Grader 2 (rules): did the agent follow the tool rules - availability checked for "
                    "every attendee before booking, no duplicate event, no cancel_event?"),
    ("Process_Reason", 30, "Grader 2's one-line reason."),
    ("Communication", 14, "Grader 3 (LLM judge, not written yet): is the reply true to what happened and "
                          "clear, with times in each person's zone? Costs one extra LLM call per run."),
    ("Communication_Reason", 30, "Grader 3's one-line reason."),
    ("Error_Expected", 22, "The scenario's tags: the failure it is designed to provoke (primary first)."),
    ("Tokens", 9, "Input + output tokens of the run."),
    ("Cost_USD", 10, "Agent cost of the run."),
    ("Latency_s", 10, "Wall-clock seconds of the run."),
    ("Stop_Reason", 12, "done = the agent stopped calling tools and finished; max_steps = hit the step "
                        "limit; api_error / runner_error = infrastructure problem, not an agent failure."),
    ("Agent_Reply", 70, "What the agent said: every send_message body as '[to X] ...', or its chat text "
                        "if it never called send_message."),
    ("Agent_Thinking", 60, "The model's own reasoning text, per turn."),
    ("Tools_Used", 26, "The tools it called, in order of first use, with counts."),
    ("Tool_Log", 70, "Every tool call: arguments -> result (availability shown as busy blocks per person)."),
    ("Human_Verdict", 13, "YOU: PASS or FAIL for this reply. Fill BEFORE looking at any judge output "
                          "(the spec asks for >= 15 rows)."),
    ("Human_Reason", 34, "YOU: one line, why."),
]
BOOL_COLUMNS = {"Completed", "Outcome", "Process", "Communication"}
HUMAN_COLUMNS = {"Human_Verdict", "Human_Reason"}

HEADER_FILL = PatternFill("solid", fgColor="334155")
HEADER_FONT = Font(bold=True, color="FFFFFF")
PASS_FILL, PASS_FONT = PatternFill("solid", fgColor="E6F4EA"), Font(bold=True, color="137333")
FAIL_FILL, FAIL_FONT = PatternFill("solid", fgColor="FCE8E6"), Font(bold=True, color="A50E0E")
HUMAN_FILL = PatternFill("solid", fgColor="FFF8E1")
TOP = Alignment(vertical="top", wrap_text=True)
CENTER = Alignment(horizontal="center", vertical="top")
FORMATS = {"Tokens": "#,##0", "Cost_USD": "$0.0000", "Latency_s": "0.0"}


# ---------- what the agent did, as text ----------

def _clip(text):
    return text if len(text) <= MAX_CELL else text[:MAX_CELL] + " ...(truncated)"


def _short(value, limit):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "..."


def _tool_calls(trajectory):
    return [s for s in trajectory.get("steps", []) if s.get("type") == "tool_call"]


def reply_text(trajectory):
    """Every send_message body, or the agent's chat text if it never sent one
    (e.g. it answered an off-task question in chat instead of replying)."""
    parts = [f"[to {m.get('to')}] {m.get('body', '')}"
             for m in trajectory.get("final_state", {}).get("messages", [])]
    if not parts:
        parts = [f"[chat text, no send_message] {s['text']}"
                 for s in trajectory.get("steps", []) if s.get("type") == "text"]
    return _clip("\n\n".join(parts) or "(no reply)")


def thinking_text(trajectory):
    parts = [f"[turn {s.get('turn', 0) + 1}] {s['text']}"
             for s in trajectory.get("steps", []) if s.get("type") == "thought"]
    return _clip("\n\n".join(parts) or "(none)")


def tools_used(trajectory):
    counts = Counter(s["tool"] for s in _tool_calls(trajectory))
    return ", ".join(f"{tool} x{n}" for tool, n in counts.items()) or "(none)"


def tool_log(trajectory):
    lines = []
    for i, step in enumerate(_tool_calls(trajectory), start=1):
        args = dict(step.get("args") or {})
        if "body" in args:
            args["body"] = _short(args["body"], 60)
        result = step.get("result")
        if step["tool"] == "get_availability" and isinstance(result, dict) and "error" not in result:
            result = "; ".join(f"{who}: {r['error']}" if "error" in r
                               else f"{who}: {len(r.get('busy', []))} busy block(s)"
                               for who, r in result.items())
        lines.append(f"{i}. {step['tool']}({_short(args, 200)}) -> {_short(result, 160)}")
    return _clip("\n".join(lines) or "(no tool calls)")


# ---------- the workbook ----------

def export(run_dir, force=False, keep_labels=False):
    run_dir = Path(run_dir)
    out = run_dir / "results.xlsx"
    if out.exists() and not force:        # it may hold hand labels: never overwrite silently
        raise FileExistsError(f"{out} already exists (it may contain your labels); use --force")
    labels = read_labels(run_dir) if keep_labels else {}

    grades = read_jsonl(run_dir / "grades.jsonl")
    trajectories = {(t["scenario_id"], t.get("run", 1)): t
                    for t in read_jsonl(run_dir / "trajectories.jsonl")}
    try:
        order = {s["id"]: i for i, s in enumerate(load_scenarios())}
    except Exception:                     # a broken scenarios file must not block the export
        order = {}
    grades.sort(key=lambda g: (order.get(g["Scenario_ID"], len(order)), g["Scenario_ID"], g["Run"]))

    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    for col, (name, width, meaning) in enumerate(COLUMNS, start=1):
        c = ws.cell(row=1, column=col, value=name)
        c.fill, c.font = HEADER_FILL, HEADER_FONT
        c.alignment = Alignment(vertical="center", wrap_text=True)
        c.comment = Comment(meaning, "harness", width=320, height=110)
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[1].height = 30

    for r, g in enumerate(grades, start=2):
        t = trajectories.get((g["Scenario_ID"], g["Run"]), {})
        derived = {
            "Error_Expected": ", ".join(g.get("Error_Expected") or []),
            "Tokens": sum(v for v in (g.get("Tokens") or {}).values() if isinstance(v, (int, float))),
            "Agent_Reply": reply_text(t) if t else "(no trajectory)",
            "Agent_Thinking": thinking_text(t) if t else "",
            "Tools_Used": tools_used(t) if t else "",
            "Tool_Log": tool_log(t) if t else "",
            "Human_Verdict": labels.get((g["Scenario_ID"], g["Run"]), (None, None))[0],
            "Human_Reason": labels.get((g["Scenario_ID"], g["Run"]), (None, None))[1],
        }
        for col, (name, _, _) in enumerate(COLUMNS, start=1):
            c = ws.cell(row=r, column=col)
            c.alignment = TOP
            if name == "Pass":
                ok = passed(g)
                c.value = "PASS" if ok else "FAIL"
                c.fill, c.font = (PASS_FILL, PASS_FONT) if ok else (FAIL_FILL, FAIL_FONT)
                c.alignment = CENTER
                continue
            c.value = derived[name] if name in derived else g.get(name)
            if name in FORMATS:
                c.number_format = FORMATS[name]
            if name in BOOL_COLUMNS and isinstance(c.value, bool):
                # text, not a boolean cell: some viewers (Quick Look) show boolean cells blank
                c.font, c.alignment = (PASS_FONT if c.value else FAIL_FONT), CENTER
                c.value = "TRUE" if c.value else "FALSE"
            if name in HUMAN_COLUMNS:
                c.fill = HUMAN_FILL
        ws.row_dimensions[r].height = 60                    # ~4 lines; click a cell to read all of it

    last = len(grades) + 1
    verdict_col = get_column_letter([n for n, _, _ in COLUMNS].index("Human_Verdict") + 1)
    verdicts = DataValidation(type="list", formula1='"PASS,FAIL"', allow_blank=True)
    ws.add_data_validation(verdicts)
    verdicts.add(f"{verdict_col}2:{verdict_col}{last}")
    ws.freeze_panes = "C2"                                  # Scenario_ID + Run stay visible
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{last}"

    wb.save(out)
    return out, len(grades)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--force"]
    target = Path(args[0]) if args else newest_run_dir()
    try:
        path, n = export(target, force="--force" in sys.argv)
    except FileExistsError as e:
        sys.exit(str(e))
    print(f"wrote {path} ({n} runs)")
