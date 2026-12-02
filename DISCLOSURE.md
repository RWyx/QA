# DISCLOSURE: AI tools used

## Tools used to build the harness

| Tool | Model | Used for |
|---|---|---|
| Claude (Claude Code and the Claude app) | Claude Opus | Design discussion: scenario rules, grading policy, judge criteria. Writing and editing the documents (NOTES.md, SCENARIO_FORMAT.md, REPORT.md). On the last day, also small code changes: the judge_v2 revision, running the judge from `make eval`, and moving judge checks into `scenarios.jsonl`. |
| opencode | DeepSeek V4 | Implementation and tests: fake calendar, agent adapter, scenario loader, graders, runner, Excel/report export, LLM judge. Each task was specified in a written prompt, and the results were reviewed before moving on. |

## What was done by hand (Reece)

- Wrote the scenarios in `data/scenarios.jsonl`, one at a time. Six of the 31 started from provided seed examples (one was later split into two); I wrote the other 24.
- Made the policy decisions recorded in NOTES.md (e.g. 1.9–1.18).
- Hand-labelled the 17 Communication replies, before any judge existed.
- Decided which failure modes to report, and how to treat the S2 prompt problem.

## LLMs called by the harness at runtime

| Role | Model | Where |
|---|---|---|
| Agent under test (reference Zara) | DeepSeek V4.1 Flash (`deepseek-flash`) | `agent.py`, `config.py` |
| Communication grader (LLM judge) | GPT-6 Luna (`gpt-6-luna`) | `judge.py`, `prompts/judge_v2.txt` |

## API spend (the $20 budget)

Actual billed amounts, taken from the provider dashboards on 2026-10-08:

| Provider | What it covers | Billed |
|---|---|---:|
| DeepSeek | Everything billed to the DeepSeek account in the last 30 days: the agent runs plus opencode's development use (same account). 2,161 requests, 90.6M tokens | $2.56 |
| OpenAI | LLM judge (GPT-6 Luna): $10.00 of credit, $9.86 left | ≈ $0.14 |
| **Total** | | **≈ $2.70 of $20** |

The harness's own cost log is higher, about $4.58: agent ≈ $4.45, judge ≈ $0.13. This is deliberate. `config.py` prices every DeepSeek call at the peak rate to keep the budget guard conservative, but most runs fell in DeepSeek's off-peak window, which bills at half price. The per-run costs in REPORT.md use the harness log, so they are upper bounds.
