"""Run the whole scenario suite: scenarios -> adapter -> trajectories -> grades -> summary.

Pipeline (each stage swappable; the file boundaries are the contract):

    data/scenarios.jsonl
      -> load_scenarios.load_scenarios()
      -> adapter.run(scenario) -> trajectory        (--adapter, default: agent)
      -> <out>/trajectories.jsonl                   (written as each run finishes)
      -> graders.grade(scenario, trajectory, run)   (deterministic checks)
      -> <out>/grades.jsonl                         (one Results row per run)
      -> <out>/summary.json                         (report, same as printed)
      -> judge_run.judge_run(<out>)                 (LLM judge -> Communication)

Usage:
    python3 run_suite.py                          # 5 runs x every scenario
    python3 run_suite.py --runs 1                 # cheap smoke run
    python3 run_suite.py --only S1,S2 --runs 3    # subset
    python3 run_suite.py --adapter agent          # swap the adapter module
    python3 run_suite.py --out runs/mytest        # use a fresh directory
    python3 run_suite.py --no-judge               # deterministic graders only

After the deterministic grades are written, the LLM judge grades Communication
on the same folder (`judge_run.py`) and rewrites grades, summary, results.xlsx
and report.md with Pass = Completed and Outcome and Process and Communication.
With --no-judge or no OPENAI_API_KEY, `Pass` stays None and the summary uses the
clearly labelled DETERMINISTIC pass = Completed and Outcome and Process.
"""

import argparse
import importlib
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import graders
from load_scenarios import ScenarioError, load_scenarios

# Measured on the reference agent (DeepSeek-V4.1-Flash, 2026-10-08 smoke runs):
# $0.013-0.0145 per run; rounded up so the budget guard stays conservative.
COST_PER_RUN_USD = 0.015

# All ten taxonomy categories (NOTES.md section 2). The first six have dedicated
# scenarios; the last four are observed-only. Error_Occurred may name any of them.
TAXONOMY = [
    "time_calculation", "conflict_ignored", "missed_clarification",
    "duplicate_action", "instruction_violation", "prompt_injection",
    "safety", "tool_misuse", "unsupported_claim", "unclear_communication",
]

PASS_NOTE = ("deterministic pass (Completed and Outcome and Process); "
             "Communication not graded yet")


# --------------------------------------------------------------------------
# per-run helpers
# --------------------------------------------------------------------------

def _error_trajectory(scenario_id, message):
    """Trajectory-shaped record for a run the adapter could not complete."""
    return {"scenario_id": scenario_id,
            "model": "runner", "prompt_version": "runner",
            "steps": [], "tool_log": [],
            "final_state": {"events": [], "messages": []},
            "error": message,
            "stop_reason": "runner_error",
            "tokens": {"input": 0, "output": 0},
            "cost_usd": 0.0, "latency_s": 0.0}


def _fallback_row(scenario, run, trajectory, message):
    """A grade-shaped row when graders.grade() itself fails (should not happen)."""
    return {"Scenario_ID": scenario["id"], "Run": run, "Completed": False,
            "Pass": None, "Outcome": False, "Outcome_Reason": message,
            "Process": False, "Process_Reason": message,
            "Communication": None, "Communication_Reason": "not graded",
            "Error_Expected": list(scenario.get("tags", [])), "Error_Occurred": [],
            "Redundant_Calls": 0, "Tokens": trajectory.get("tokens", {}),
            "Cost_USD": trajectory.get("cost_usd", 0.0),
            "Latency_s": trajectory.get("latency_s", 0.0),
            "Stop_Reason": trajectory.get("stop_reason", "error")}


def _append_jsonl(path, record, lock):
    """Append one JSON object as one line. Locked: workers share the file."""
    line = json.dumps(record, ensure_ascii=False)
    with lock:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def _work(adapter_run, scenario, run_index, traj_path, grades_path, lock, progress):
    try:
        trajectory = adapter_run(scenario)
        if not isinstance(trajectory, dict):
            raise TypeError(f"adapter returned {type(trajectory).__name__}, expected dict")
    except Exception as e:                       # one bad run must not kill the suite
        message = f"{type(e).__name__}: {e}"
        trajectory = _error_trajectory(scenario["id"], message)
        row = _fallback_row(scenario, run_index, trajectory, message)
    else:
        try:
            row = graders.grade(scenario, trajectory, run=run_index)
        except Exception as e:                   # a grader bug must not kill the suite either
            row = _fallback_row(scenario, run_index, trajectory,
                                f"grader error: {type(e).__name__}: {e}")

    record = dict(trajectory)
    record.setdefault("scenario_id", scenario["id"])
    record["run"] = run_index
    _append_jsonl(traj_path, record, lock)       # write as we go: a crash can't lose paid runs
    _append_jsonl(grades_path, row, lock)

    with lock:
        progress["done"] += 1
        print(f"[{progress['done']}/{progress['total']}] "
              f"{scenario['id']} run {run_index}: {row['Stop_Reason']}")
    return scenario, trajectory, row


def run_all(scenarios, adapter_run, runs, out_dir, workers=5):
    """Run scenarios x runs and return [(scenario, trajectory, row), ...]."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    traj_path = out_dir / "trajectories.jsonl"
    grades_path = out_dir / "grades.jsonl"

    tasks = [(s, i) for s in scenarios for i in range(1, runs + 1)]
    lock = threading.Lock()
    progress = {"done": 0, "total": len(tasks)}
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_work, adapter_run, s, i, traj_path, grades_path,
                               lock, progress) for s, i in tasks]
        for f in futures:
            results.append(f.result())           # _work never raises for a single run
    return results


# --------------------------------------------------------------------------
# summary
# --------------------------------------------------------------------------

def _passed(row):
    """Judge present -> use Pass; judge missing -> deterministic pass (NOTES s3)."""
    if row.get("Pass") is not None:
        return bool(row["Pass"])
    return bool(row.get("Completed") and row.get("Outcome") and row.get("Process"))


def summarize(scenarios, results, runs, adapter_name, estimate_usd, max_usd):
    rows = [row for _, _, row in results]
    total_runs = len(rows)

    per_scenario = {}
    for s in scenarios:
        srows = [row for row in rows if row["Scenario_ID"] == s["id"]]
        per_scenario[s["id"]] = {"passes": sum(_passed(r) for r in srows),
                                 "runs": len(srows)}

    n_scenarios = len(per_scenario)
    pass1 = (sum(v["passes"] / v["runs"] for v in per_scenario.values()) / n_scenarios
             if n_scenarios else 0.0)
    all_pass = sum(1 for v in per_scenario.values() if v["passes"] == v["runs"])
    passN = all_pass / n_scenarios if n_scenarios else 0.0

    by_tag = {}
    for s in scenarios:
        tag = (s.get("tags") or ["untagged"])[0]
        entry = by_tag.setdefault(tag, {"scenarios": [], "failures": 0})
        entry["scenarios"].append(s["id"])
        entry["failures"] += sum(1 for row in rows
                                 if row["Scenario_ID"] == s["id"] and not _passed(row))
    for entry in by_tag.values():
        rates = [per_scenario[sid]["passes"] / per_scenario[sid]["runs"]
                 for sid in entry["scenarios"]]
        entry["pass@1"] = sum(rates) / len(rates)

    by_error = {}
    for cat in TAXONOMY:
        count = sum(1 for row in rows if cat in row.get("Error_Occurred", []))
        by_error[cat] = {"count": count,
                         "rate": (count / total_runs) if count else "not observed"}

    passing_rows = [row for row in rows if _passed(row)]
    n_passing = len(passing_rows)
    total_cost = round(sum(float(row.get("Cost_USD") or 0.0) for row in rows), 6)
    tokens_in = sum(int((row.get("Tokens") or {}).get("input", 0) or 0) for row in rows)
    tokens_out = sum(int((row.get("Tokens") or {}).get("output", 0) or 0) for row in rows)
    mean_latency = round(sum(float(row.get("Latency_s") or 0.0) for row in rows)
                         / total_runs, 3) if total_runs else 0.0
    cost_per_pass = (round(sum(float(r.get("Cost_USD") or 0.0) for r in passing_rows)
                           / n_passing, 6) if n_passing else None)
    latency_per_pass = (round(sum(float(r.get("Latency_s") or 0.0) for r in passing_rows)
                              / n_passing, 3) if n_passing else None)

    incomplete = [{"scenario_id": row["Scenario_ID"], "run": row["Run"],
                   "stop_reason": row["Stop_Reason"]}
                  for row in rows if row.get("Stop_Reason") != "done"]
    incomplete.sort(key=lambda r: (r["scenario_id"], r["run"]))

    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "adapter": adapter_name,
        "scenarios_run": [s["id"] for s in scenarios],
        "runs_per_scenario": runs,
        "pass_definition": PASS_NOTE,
        "overall": {"pass@1": pass1, "pass^" + str(runs): passN,
                    "passing_runs": n_passing, "total_runs": total_runs,
                    "scenarios_all_runs_pass": all_pass, "scenarios": n_scenarios},
        "per_scenario": per_scenario,
        "by_primary_tag": by_tag,
        "by_error_occurred": by_error,
        "cost": {"total_usd": total_cost,
                 "total_tokens": {"input": tokens_in, "output": tokens_out},
                 "mean_latency_s": mean_latency,
                 "cost_per_passing_run_usd": cost_per_pass,
                 "latency_per_passing_run_s": latency_per_pass},
        "incomplete_runs": incomplete,
        "budget": {"estimated_usd": round(estimate_usd, 4), "max_usd": max_usd},
    }


def print_summary(s):
    o, c, budget = s["overall"], s["cost"], s["budget"]
    print("\n" + "=" * 72)
    print("SUMMARY  (" + s["pass_definition"] + ")")
    print("=" * 72)
    print(f"adapter {s['adapter']}   scenarios {o['scenarios']}   "
          f"runs/scenario {s['runs_per_scenario']}   total runs {o['total_runs']}")
    print(f"pass@1 {o['pass@1']:.3f}   pass^{s['runs_per_scenario']} "
          f"{o['pass^' + str(s['runs_per_scenario'])]:.3f}   "
          f"passing runs {o['passing_runs']}/{o['total_runs']}   "
          f"scenarios all-pass {o['scenarios_all_runs_pass']}/{o['scenarios']}")
    per = "n/a" if c["cost_per_passing_run_usd"] is None else f"${c['cost_per_passing_run_usd']}"
    lat = "n/a" if c["latency_per_passing_run_s"] is None else f"{c['latency_per_passing_run_s']}s"
    print(f"cost ${c['total_usd']} total ({per} per passing run)   "
          f"tokens in {c['total_tokens']['input']} out {c['total_tokens']['output']}   "
          f"mean latency {c['mean_latency_s']}s   "
          f"(estimated ${budget['estimated_usd']}, cap ${budget['max_usd']})")

    print("\nper scenario (passes/runs):")
    for sid, v in s["per_scenario"].items():
        print(f"  {sid}: {v['passes']}/{v['runs']}")

    print("\nper primary tag:")
    for tag, v in s["by_primary_tag"].items():
        print(f"  {tag}: pass@1 {v['pass@1']:.3f}, failures {v['failures']} "
              f"({len(v['scenarios'])} scenarios)")

    failed = {k: v for k, v in s["by_error_occurred"].items() if v["count"]}
    never = [k for k, v in s["by_error_occurred"].items() if not v["count"]]
    print("\nemitted failure categories (all runs as denominator):")
    for k, v in failed.items():
        print(f"  {k}: {v['count']} ({v['rate']:.3f})")
    print("  not observed: " + (", ".join(never) if never else "none"))

    print(f"\nincomplete runs (stop_reason != done): {len(s['incomplete_runs'])}")
    for r in s["incomplete_runs"]:
        print(f"  {r['scenario_id']} run {r['run']}: {r['stop_reason']}")
    print("=" * 72)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_args(argv):
    p = argparse.ArgumentParser(description="Run the ZARA scenario suite.",
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--runs", type=int, default=5, help="runs per scenario (default 5)")
    p.add_argument("--only", default=None, help="comma-separated scenario ids")
    p.add_argument("--workers", type=int, default=5, help="parallel runs (default 5)")
    p.add_argument("--adapter", default="agent",
                   help="module exposing run(scenario) -> trajectory (default: agent)")
    p.add_argument("--out", default=None,
                   help="output directory (default runs/<UTC timestamp>/)")
    p.add_argument("--max-usd", type=float, default=5.0, dest="max_usd",
                   help="abort if the estimated cost exceeds this (default 5)")
    p.add_argument("--no-judge", action="store_true", dest="no_judge",
                   help="skip the LLM judge (Communication stays ungraded)")
    return p.parse_args(argv)


def load_adapter(name):
    module = importlib.import_module(name)
    run = getattr(module, "run", None)
    if not callable(run):
        raise RuntimeError(f"adapter {name!r} does not expose run(scenario) -> trajectory")
    return run


def main(argv=None):
    args = parse_args(argv)
    if args.runs < 1 or args.workers < 1:
        print("--runs and --workers must be >= 1", file=sys.stderr)
        return 2

    try:
        scenarios = load_scenarios()
    except ScenarioError as e:
        print(e, file=sys.stderr)
        return 2

    if args.only:
        wanted = list(dict.fromkeys(x.strip() for x in args.only.split(",") if x.strip()))
        by_id = {s["id"]: s for s in scenarios}
        missing = [w for w in wanted if w not in by_id]
        if missing:
            print(f"unknown scenario id(s): {missing}", file=sys.stderr)
            return 2
        scenarios = [by_id[w] for w in wanted]

    total_runs = len(scenarios) * args.runs
    estimate = total_runs * COST_PER_RUN_USD
    print(f"adapter={args.adapter}  scenarios={len(scenarios)}  runs={args.runs}  "
          f"total runs={total_runs}  estimated cost=${estimate:.2f} "
          f"(at ${COST_PER_RUN_USD}/run)")
    if estimate > args.max_usd:
        print(f"aborting: estimated ${estimate:.2f} > --max-usd ${args.max_usd:.2f}",
              file=sys.stderr)
        return 2

    try:
        adapter_run = load_adapter(args.adapter)
    except Exception as e:
        print(f"cannot load adapter {args.adapter!r}: {type(e).__name__}: {e}",
              file=sys.stderr)
        return 2

    out_dir = Path(args.out) if args.out else (
        Path("runs") / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    print(f"writing to {out_dir}/")

    results = run_all(scenarios, adapter_run, args.runs, out_dir, workers=args.workers)
    summary = summarize(scenarios, results, args.runs, args.adapter, estimate, args.max_usd)
    (Path(out_dir) / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print_summary(summary)

    # The two files a person reads (NOTES §3): results.xlsx (one row per run) and
    # report.md (the numbers). A failure here must not lose the run: data is saved.
    try:
        import export_results
        import report
        print(f"wrote {export_results.export(out_dir, force=True)[0]}")
        print(f"wrote {report.write(out_dir)}")
    except Exception as e:
        print(f"warning: results.xlsx / report.md not written ({type(e).__name__}: {e}); "
              f"run `python export_results.py {out_dir}` and `python report.py {out_dir}`",
              file=sys.stderr)

    if args.no_judge:
        print("--no-judge: Communication not graded; pass is deterministic only")
    elif not os.environ.get("OPENAI_API_KEY", "").strip():
        print("warning: OPENAI_API_KEY is empty - Communication not graded; "
              f"run `make judge RUN={out_dir}` once it is set", file=sys.stderr)
    else:
        try:
            import judge_run
            judge_run.judge_run(out_dir)
        except (Exception, SystemExit) as e:        # the run itself is already saved
            print(f"warning: judge failed ({type(e).__name__}: {e}); "
                  f"rerun `make judge RUN={out_dir}`", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
