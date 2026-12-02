"""Judge an existing run folder after the fact (no agent re-run).

Usage:
    python judge_run.py runs/<ts>/                 # --workers 5, --max-usd 2
    make judge RUN=runs/<ts>

For every trajectory without a cached verdict it calls `judge.judge_detailed`
(thread pool) and appends one row to `judge.jsonl` as it finishes. Then:

  * `grades.jsonl` is copied to `grades_deterministic.jsonl` once (the
    pre-judge record), and rewritten with Communication from the cached
    verdicts;
  * `summary.json` is rebuilt with `run_suite.summarize` and the judge's total
    cost added;
  * `results.xlsx` is regenerated keeping the Human_Verdict / Human_Reason
    labels already in it, then `report.md`.

Re-running is safe and cheap: verdicts already in `judge.jsonl` are reused.
"""

import argparse
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import export_results
import graders
import judge
import report
import run_suite
from load_scenarios import load_scenarios

JUDGE_FILE = "judge.jsonl"
JUDGE_PASS_NOTE = "Completed and Outcome and Process and Communication (LLM judge)"


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _append_jsonl(path, record, lock):
    line = json.dumps(record, ensure_ascii=False)
    with lock:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def judge_run(run_dir, judge_detailed_fn=None, workers=5, max_usd=2.0):
    run_dir = Path(run_dir)
    judge_detailed_fn = judge_detailed_fn or judge.judge_detailed
    scenarios = {s["id"]: s for s in load_scenarios()}
    trajectories = read_jsonl(run_dir / "trajectories.jsonl")
    if not trajectories:
        raise SystemExit(f"no trajectories in {run_dir}")

    jpath = run_dir / JUDGE_FILE
    done = {(r["Scenario_ID"], r["Run"]): r for r in read_jsonl(jpath)}
    todo = [t for t in trajectories
            if (t["scenario_id"], t.get("run", 1)) not in done]

    estimate = len(todo) * judge.EST_COST_PER_CALL_USD
    print(f"judge model={judge.JUDGE_MODEL}  to judge={len(todo)}  "
          f"already judged={len(done)}  estimated ${estimate:.2f} "
          f"(at ${judge.EST_COST_PER_CALL_USD}/call)")
    if estimate > max_usd:
        raise SystemExit(f"aborting: estimated ${estimate:.2f} > --max-usd ${max_usd:.2f}")

    lock = threading.Lock()
    progress = {"done": 0}

    def work(trajectory):
        scenario = scenarios.get(trajectory["scenario_id"])
        run = trajectory.get("run", 1)
        if scenario is None:
            verdict = (None, f"judge error: unknown scenario {trajectory['scenario_id']!r}", [])
            tokens, cost = {"input": 0, "output": 0}, 0.0
        else:
            verdict, tokens, cost = judge_detailed_fn(scenario, trajectory)
        record = {"Scenario_ID": trajectory["scenario_id"], "Run": run,
                  "Pass": verdict[0], "Reason": verdict[1], "Categories": verdict[2],
                  "Judge_Tokens": tokens, "Judge_Cost_USD": cost}
        _append_jsonl(jpath, record, lock)
        with lock:
            progress["done"] += 1
            print(f"[{progress['done']}/{len(todo)}] {record['Scenario_ID']} "
                  f"run {run}: {record['Pass']} - {record['Reason'][:70]}")
        return record

    with ThreadPoolExecutor(max_workers=workers) as pool:
        judged = list(pool.map(work, todo)) if todo else []
    records = list(done.values()) + judged

    deterministic = run_dir / "grades_deterministic.jsonl"
    if not deterministic.exists():
        deterministic.write_text((run_dir / "grades.jsonl").read_text(encoding="utf-8"),
                                 encoding="utf-8")
        print(f"copied grades.jsonl -> {deterministic.name}")

    cached = {(r["Scenario_ID"], r["Run"]): (r["Pass"], r["Reason"], r["Categories"])
              for r in records}

    def cached_judge(scenario, trajectory):
        return cached.get((scenario["id"], trajectory.get("run", 1)),
                          (None, "not judged", []))

    rows, results, order = [], [], []
    for trajectory in trajectories:
        scenario = scenarios.get(trajectory["scenario_id"])
        if scenario is None:
            print(f"warning: {trajectory['scenario_id']!r} is not in scenarios.jsonl; skipped",
                  file=sys.stderr)
            continue
        row = graders.grade(scenario, trajectory, run=trajectory.get("run", 1),
                            judge=cached_judge)
        rows.append(row)
        results.append((scenario, trajectory, row))
        if scenario["id"] not in order:
            order.append(scenario["id"])
    with open(run_dir / "grades.jsonl", "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    old = {}
    summary_path = run_dir / "summary.json"
    if summary_path.exists():
        old = json.loads(summary_path.read_text(encoding="utf-8"))
    runs = old.get("runs_per_scenario") or max((r["Run"] for r in rows), default=1)
    budget = old.get("budget") or {}
    summary = run_suite.summarize([scenarios[sid] for sid in order], results, runs,
                                  old.get("adapter", "agent"),
                                  budget.get("estimated_usd", 0.0),
                                  budget.get("max_usd", max_usd))
    judge_cost = round(sum(float(r["Judge_Cost_USD"] or 0.0) for r in records), 6)
    judge_tokens = {"input": sum(int(r["Judge_Tokens"].get("input", 0)) for r in records),
                    "output": sum(int(r["Judge_Tokens"].get("output", 0)) for r in records)}
    summary["cost"]["judge_total_usd"] = judge_cost
    summary["cost"]["judge_calls"] = len(records)
    summary["cost"]["judge_tokens"] = judge_tokens
    summary["cost"]["judge_model"] = judge.JUDGE_MODEL
    summary["cost"]["judge_prompt"] = judge.JUDGE_PROMPT
    summary["pass_definition"] = JUDGE_PASS_NOTE
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8")

    export_results.export(run_dir, force=True, keep_labels=True)
    report.write(run_dir)

    counts = {"pass": sum(1 for r in rows if r["Communication"] is True),
              "fail": sum(1 for r in rows if r["Communication"] is False),
              "not judged": sum(1 for r in rows if r["Communication"] is None)}
    print(f"judged {len(records)} run(s): Communication PASS {counts['pass']}, "
          f"FAIL {counts['fail']}, not judged {counts['not judged']}; "
          f"judge cost ${judge_cost} ({judge_tokens['input']} in / "
          f"{judge_tokens['output']} out tokens)")
    return summary


def parse_args(argv):
    p = argparse.ArgumentParser(description="Judge an existing ZARA run folder.")
    p.add_argument("run_dir", nargs="?", default=None,
                   help="runs/<ts>/ (default: newest run with grades.jsonl)")
    p.add_argument("--workers", type=int, default=5, help="parallel judge calls (default 5)")
    p.add_argument("--max-usd", type=float, default=2.0, dest="max_usd",
                   help="abort if the estimated cost exceeds this (default 2)")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        print("OPENAI_API_KEY is empty - set it in .env or the environment. Stopping.",
              file=sys.stderr)
        return 2
    run_dir = Path(args.run_dir) if args.run_dir else report.newest_run_dir()
    judge_run(run_dir, workers=args.workers, max_usd=args.max_usd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
