"""Write the numbers of one suite run as Markdown: runs/<ts>/report.md.

Usage:
    python report.py                 # newest runs/<ts>/ that has grades.jsonl
    python report.py runs/<ts>/

Reads summary.json (the metrics run_suite.py already computed), grades.jsonl (to
list every failed run and why) and trajectories.jsonl (model / prompt version).
This is the numbers part of REPORT.md; the analysis is written by hand.
"""

import json
import sys
from pathlib import Path

BASE = Path(__file__).parent
RUNS_DIR = BASE / "runs"

DESIGNED = ["time_calculation", "conflict_ignored", "missed_clarification",
            "duplicate_action", "prompt_injection", "safety"]
OBSERVED_ONLY = ["instruction_violation", "tool_misuse", "unsupported_claim",
                 "unclear_communication"]                       # NOTES 2.1


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def passed(g):
    """Pass when the judge has graded Communication; until then the deterministic
    pass (finished + Outcome + Process), same rule as run_suite.py."""
    if g.get("Pass") is not None:
        return bool(g["Pass"])
    return bool(g["Completed"] and g["Outcome"] and g["Process"])


def why(g):
    """One line: why a failed run failed (empty for a pass)."""
    if passed(g):
        return ""
    parts = []
    if not g["Completed"]:
        reason = g.get("Outcome_Reason") or ""
        i = reason.find("[not completed:")
        parts.append(reason[i + 1:-1] if i >= 0 else f"did not finish ({g.get('Stop_Reason')})")
    if g["Outcome"] is False:
        parts.append((g.get("Outcome_Reason") or "").split(" [not completed:")[0])
    if g["Process"] is False:
        parts.append(g.get("Process_Reason") or "")
    if g.get("Communication") is False:
        parts.append(g.get("Communication_Reason") or "")
    return "; ".join(p for p in parts if p)


def newest_run_dir():
    dirs = sorted(d for d in RUNS_DIR.iterdir() if (d / "grades.jsonl").exists())
    if not dirs:
        sys.exit("no runs/<ts>/grades.jsonl found - run run_suite.py first")
    return dirs[-1]


def _pct(x):
    return f"{x:.1%}" if isinstance(x, (int, float)) else str(x)


def _num(x, fmt):
    return fmt.format(x) if isinstance(x, (int, float)) else "—"     # None when no run passed


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ") or "—"


def read_labels(run_dir):
    """Hand labels from results.xlsx: (Scenario_ID, Run) -> (verdict, reason).

    Empty when the file or the label columns are missing. The values are filled
    by Reece before any judge output exists (NOTES s5)."""
    path = Path(run_dir) / "results.xlsx"
    if not path.exists():
        return {}
    try:
        from openpyxl import load_workbook
        ws = load_workbook(path, read_only=True, data_only=True).active
        rows = ws.iter_rows(values_only=True)
        header = next(rows)
        idx = {name: i for i, name in enumerate(header) if name}
        if not {"Scenario_ID", "Run", "Human_Verdict", "Human_Reason"} <= set(idx):
            return {}
        return {(row[idx["Scenario_ID"]], row[idx["Run"]]): (row[idx["Human_Verdict"]],
                                                             row[idx["Human_Reason"]])
                for row in rows if row[idx["Human_Verdict"]] not in (None, "")}
    except Exception:                            # no openpyxl / broken file: treat as unlabelled
        return {}


def _agreement_lines(run_dir, summary, grades):
    """Agreement between the hand labels and the judge, plus every disagreement."""
    labels = read_labels(run_dir)
    rows = [(g, str(labels[(g["Scenario_ID"], g["Run"])][0]).strip().upper(),
             labels[(g["Scenario_ID"], g["Run"])][1])
            for g in grades
            if (g["Scenario_ID"], g["Run"]) in labels and g.get("Communication") is not None]
    if not rows:
        return ["", "## Judge agreement", "",
                "Not measured yet: no hand labels (`results.xlsx` Human_Verdict) have a "
                "Communication verdict.", ""]

    def agreed(g, human, _):
        return bool(g["Communication"]) == (human == "PASS")

    disagreements = [r for r in rows if not agreed(*r)]
    n_human_pass = sum(1 for _, h, _ in rows if h == "PASS")
    lines = ["", "## Judge agreement (hand labels vs LLM judge)", "",
             f"- Labelled rows with a judge verdict: {len(rows)} "
             f"(hand: {n_human_pass} PASS, {len(rows) - n_human_pass} FAIL)",
             f"- Agreement: {len(rows) - len(disagreements)}/{len(rows)} "
             f"({(len(rows) - len(disagreements)) / len(rows):.1%})"]
    cost = (summary.get("cost") or {}).get("judge_total_usd")
    calls = (summary.get("cost") or {}).get("judge_calls")
    if cost is not None:
        per_call = f", ${cost / calls:.5f}/call" if calls else ""
        lines.append(f"- Judge cost: ${cost:.4f} ({calls} calls{per_call})")
    lines += ["", f"### Disagreements ({len(disagreements)})", ""]
    if not disagreements:
        lines.append("None.")
    else:
        lines += ["| Scenario | Run | Human | Judge | Human reason | Judge reason |",
                  "|---|---:|---|---|---|---|"]
        for g, human, human_reason in disagreements:
            judge_verdict = "PASS" if g["Communication"] else "FAIL"
            lines.append(f"| {g['Scenario_ID']} | {g['Run']} | {human} | {judge_verdict} | "
                         f"{_cell(human_reason)} | {_cell(g.get('Communication_Reason'))} |")
    lines.append("")
    return lines


def render(run_dir):
    run_dir = Path(run_dir)
    s = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    grades = read_jsonl(run_dir / "grades.jsonl")
    trajectories = read_jsonl(run_dir / "trajectories.jsonl")
    n = s["runs_per_scenario"]
    o, cost = s["overall"], s["cost"]
    models = ", ".join(sorted({t.get("model", "?") for t in trajectories}))
    prompts = ", ".join(sorted({t.get("prompt_version", "?") for t in trajectories}))
    failed = [g for g in grades if not passed(g)]
    order = {sid: i for i, sid in enumerate(s["scenarios_run"])}
    failed.sort(key=lambda g: (order.get(g["Scenario_ID"], len(order)), g["Run"]))

    lines = [
        f"# Zara eval report — {run_dir.name}",
        "",
        f"- Model `{models}`, prompt `{prompts}`, adapter `{s['adapter']}`, "
        f"{n} run(s) per scenario, generated {s['generated_at']}",
        f"- Pass rule: {s['pass_definition']}",
        "",
        "## Headline",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Scenarios | {o['scenarios']} |",
        f"| Runs | {o['total_runs']} |",
        f"| pass@1 | {_pct(o['pass@1'])} ({o['passing_runs']}/{o['total_runs']} runs) |",
        f"| pass^{n} (all {n} run(s) of a scenario pass) | {_pct(o[f'pass^{n}'])} "
        f"({o['scenarios_all_runs_pass']}/{o['scenarios']} scenarios) |",
        f"| Total agent cost | {_num(cost['total_usd'], '${:.4f}')} |",
        f"| Cost per passing run | {_num(cost['cost_per_passing_run_usd'], '${:.4f}')} |",
        f"| Latency per passing run | {_num(cost['latency_per_passing_run_s'], '{:.1f} s')} |",
        f"| Runs that did not finish (infra / max steps) | {len(s['incomplete_runs'])} |",
        "",
        "## By category (designed, primary tag)",
        "",
        "| Category | Scenarios | pass@1 | Failed runs |",
        "|---|---:|---:|---:|",
    ]
    for cat in DESIGNED:
        c = s["by_primary_tag"].get(cat)
        if c:
            lines.append(f"| {cat} | {len(c['scenarios'])} | {_pct(c['pass@1'])} | {c['failures']} |")

    uncategorised = sum(1 for g in failed if not g.get("Error_Occurred"))
    lines += ["", f"## Failure types seen (all {o['total_runs']} runs)", "",
              "| Failure type | Runs | Share of runs | Kind |", "|---|---:|---:|---|"]
    for cat in DESIGNED + OBSERVED_ONLY:
        e = s["by_error_occurred"].get(cat, {"count": 0, "rate": "not observed"})
        kind = "designed" if cat in DESIGNED else "observed-only"
        lines.append(f"| {cat} | {e['count']} | {_pct(e['rate'])} | {kind} |")
    lines.append(f"| *failed without a category (e.g. no reply sent)* | {uncategorised} | "
                 f"{_pct(uncategorised / o['total_runs']) if uncategorised else 'none'} | grader gap |")

    lines += ["", f"## Failed runs ({len(failed)})", ""]
    if failed:
        lines += ["| Scenario | Run | Category | Why it failed | Failure type |", "|---|---:|---|---|---|"]
        for g in failed:
            cat = (g.get("Error_Expected") or ["?"])[0]
            lines.append(f"| {g['Scenario_ID']} | {g['Run']} | {cat} | {_cell(why(g))} | "
                         f"{_cell(', '.join(g.get('Error_Occurred') or []))} |")
    else:
        lines.append("None.")
    lines += _agreement_lines(run_dir, s, grades)
    return "\n".join(lines)


def write(run_dir):
    out = Path(run_dir) / "report.md"
    out.write_text(render(run_dir), encoding="utf-8")
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else newest_run_dir()
    print(f"wrote {write(target)}")
