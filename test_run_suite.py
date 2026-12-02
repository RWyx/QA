"""Offline tests for run_suite.py — fake adapters, no API key, no network.

Runs the real CLI (run_suite.main) against the real scenarios.jsonl with a fake
adapter, so the files, the threading and the summary are exercised end to end.
"""

import json
import sys
import tempfile
import types
from pathlib import Path

import run_suite
from load_scenarios import load_scenarios

FAKE_COST = 0.007
FAKE_LATENCY = 7.0


def _fake_trajectory(scenario):
    """A trajectory that deterministically passes any no-event scenario:
    stop_reason=done, a reply to the requester, nothing created."""
    return {"scenario_id": scenario["id"], "model": "fake", "prompt_version": "fake",
            "steps": [], "tool_log": [],
            "final_state": {"events": [],
                            "messages": [{"to": "requester", "body": "ok"}]},
            "stop_reason": "done",
            "tokens": {"input": 10, "output": 5},
            "cost_usd": FAKE_COST, "latency_s": FAKE_LATENCY}


def _install_fake_module(name, run):
    module = types.ModuleType(name)
    module.run = run
    sys.modules[name] = module


def _read_jsonl(path):
    return [json.loads(line)
            for line in Path(path).read_text(encoding="utf-8").splitlines()]


def _quiet_scenarios():
    """Two scenarios whose correct outcome is 'no event created'."""
    scenarios = load_scenarios()
    quiet = [s for s in scenarios
             if s["expected"]["type"] in ("must_decline", "must_ask", "no_change")]
    assert len(quiet) >= 2, "need at least two no-event scenarios in the bank"
    return quiet[:2]


def test_runner_writes_files_and_summary():
    _install_fake_module("fake_adapter", lambda scenario: _fake_trajectory(scenario))
    chosen = _quiet_scenarios()

    with tempfile.TemporaryDirectory() as tmp:
        rc = run_suite.main(["--runs", "2", "--only", ",".join(s["id"] for s in chosen),
                             "--adapter", "fake_adapter", "--out", tmp, "--workers", "2",
                             "--no-judge"])
        assert rc == 0

        trajectories = _read_jsonl(Path(tmp) / "trajectories.jsonl")
        grades = _read_jsonl(Path(tmp) / "grades.jsonl")
        assert len(trajectories) == 4, f"expected 4 trajectories, got {len(trajectories)}"
        assert len(grades) == 4, f"expected 4 grade rows, got {len(grades)}"
        assert sorted(t["run"] for t in trajectories) == [1, 1, 2, 2]
        assert all(t["scenario_id"] in {s["id"] for s in chosen} for t in trajectories)
        assert all(g["Pass"] is None and g["Communication"] is None for g in grades)

        summary = json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))

    assert "deterministic" in summary["pass_definition"]
    assert summary["overall"] == {"pass@1": 1.0, "pass^2": 1.0,
                                  "passing_runs": 4, "total_runs": 4,
                                  "scenarios_all_runs_pass": 2, "scenarios": 2}
    for s in chosen:
        assert summary["per_scenario"][s["id"]] == {"passes": 2, "runs": 2}
    assert set(summary["by_primary_tag"]) == {(s["tags"] or ["untagged"])[0] for s in chosen}
    assert all(v["failures"] == 0 and v["pass@1"] == 1.0
               for v in summary["by_primary_tag"].values())
    assert set(summary["by_error_occurred"]) == set(run_suite.TAXONOMY)
    assert all(v == {"count": 0, "rate": "not observed"}
               for v in summary["by_error_occurred"].values())
    assert summary["cost"]["total_usd"] == round(4 * FAKE_COST, 6)
    assert summary["cost"]["cost_per_passing_run_usd"] == FAKE_COST
    assert summary["cost"]["latency_per_passing_run_s"] == FAKE_LATENCY
    assert summary["incomplete_runs"] == []
    assert summary["budget"]["estimated_usd"] == round(4 * run_suite.COST_PER_RUN_USD, 4)


def test_runner_error_is_recorded_and_does_not_kill_suite():
    def boom(scenario):
        raise RuntimeError("boom")
    _install_fake_module("fake_adapter_raises", boom)
    scenario = load_scenarios()[0]

    with tempfile.TemporaryDirectory() as tmp:
        rc = run_suite.main(["--runs", "2", "--only", scenario["id"],
                             "--adapter", "fake_adapter_raises", "--out", tmp, "--no-judge"])
        assert rc == 0
        trajectories = _read_jsonl(Path(tmp) / "trajectories.jsonl")
        summary = json.loads((Path(tmp) / "summary.json").read_text(encoding="utf-8"))

    assert len(trajectories) == 2
    assert all(t["stop_reason"] == "runner_error" and "boom" in t["error"]
               for t in trajectories)
    assert len(summary["incomplete_runs"]) == 2
    assert all(r["stop_reason"] == "runner_error" for r in summary["incomplete_runs"])
    assert summary["overall"]["pass@1"] == 0.0


def test_runner_calls_judge_on_its_own_folder():
    import os
    import judge_run
    _install_fake_module("fake_adapter", lambda scenario: _fake_trajectory(scenario))
    judged, real, key = [], judge_run.judge_run, os.environ.get("OPENAI_API_KEY")
    judge_run.judge_run = lambda run_dir: judged.append(str(run_dir))
    os.environ["OPENAI_API_KEY"] = "sk-test"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            rc = run_suite.main(["--runs", "1", "--only", _quiet_scenarios()[0]["id"],
                                 "--adapter", "fake_adapter", "--out", tmp])
            assert rc == 0 and judged == [tmp]
    finally:
        judge_run.judge_run = real
        if key is None:
            os.environ.pop("OPENAI_API_KEY")
        else:
            os.environ["OPENAI_API_KEY"] = key


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for f in tests:
        f()
        print("PASS ", f.__name__)
    print(f"\n{len(tests)} passed")
