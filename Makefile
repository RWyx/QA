.PHONY: eval test judge

# Anaconda `python` has openai + openpyxl; Homebrew `python3` on this machine has neither.
# Override with: make eval PYTHON=/path/to/python
PYTHON ?= python

# run the suite -> runs/<ts>/: trajectories.jsonl, grades.jsonl, summary.json,
# results.xlsx (one row per run) and report.md (the numbers), then the LLM judge
# (Communication) on the same folder; needs DEEPSEEK_API_KEY and OPENAI_API_KEY
eval:
	$(PYTHON) run_suite.py

# (re-)judge an existing run folder after the fact (needs OPENAI_API_KEY):
#   make judge RUN=runs/<ts>
judge:
	$(PYTHON) judge_run.py $(RUN)

test:
	@for f in test_*.py; do echo "== $$f"; $(PYTHON) "$$f" || exit 1; done
