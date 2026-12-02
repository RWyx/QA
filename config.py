"""Project configuration: .env loading, model id, prices.

Plain Python + the `openai` SDK only. No python-dotenv, no frameworks.

Importing this module reads the local `.env` file (if present) into the
process environment. Real environment variables win over `.env`, so CI or a
shell export can always override the file without editing it.
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).parent
ENV_FILE = BASE_DIR / ".env"


def load_env(path=ENV_FILE):
    """Copy KEY=VALUE lines from `.env` into os.environ.

    Empty lines, comments (#...), and keys with an empty value are skipped,
    so a blank `DEEPSEEK_API_KEY=` in .env does not shadow a real env var.
    """
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value:
            os.environ.setdefault(key, value)


load_env()

# DeepSeek-V4.1-Flash. The old `deepseek-chat` / `deepseek-reasoner` names were
# retired on 2026-07-24, so `deepseek-flash` is the correct model id now.
MODEL = os.environ.get("ZARA_MODEL", "deepseek-flash")
BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")

# USD per 1M tokens, DeepSeek-V4.1-Flash, PEAK rates (off-peak is half of peak).
# https://api-docs.deepseek.com/quick_start/pricing
# Using peak here keeps the cost estimate conservative for the $20 budget.
PRICE_IN, PRICE_OUT = 0.30, 1.20

# LLM judge (Communication). GPT-6 Luna, standard short-context pricing.
# https://developers.openai.com/api/docs/models/gpt-6-luna (checked 2026-10-08)
JUDGE_MODEL = os.environ.get("ZARA_JUDGE_MODEL", "gpt-6-luna")
JUDGE_PRICE_IN, JUDGE_PRICE_OUT = 0.10, 0.50
