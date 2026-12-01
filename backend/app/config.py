"""Load KEY=VALUE lines from shortfall/.env into the environment (existing variables win)."""
from __future__ import annotations

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def load_env(path: Path = ENV_FILE) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()

# A 7B model on a shared T4 can take well over a minute on long agent turns when several cases run.
os.environ.setdefault("LLM_TIMEOUT", "180")
os.environ.setdefault("LLM_COOLDOWN_S", "15")
