"""Loads config/desk.yaml. The file is the only source of thresholds."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = Path(os.environ.get("BOTDESK_CONFIG", REPO_ROOT / "config" / "desk.yaml"))


@lru_cache(maxsize=1)
def load() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def fyers_limits(cfg: dict | None = None) -> dict:
    cfg = cfg or load()
    plan = cfg["fyers"]["plan"]
    return cfg["fyers"]["limits"][plan]


def missing_required(cfg: dict | None = None) -> list[str]:
    """[set] values that must be filled before a paper session can start."""
    cfg = cfg or load()
    required = {
        "desk.capital_inr": cfg["desk"].get("capital_inr"),
        "session.bad_tick_filter_pct": cfg["session"].get("bad_tick_filter_pct"),
        "instruments.future.roll_days_before_expiry": cfg["instruments"]["future"].get("roll_days_before_expiry"),
    }
    return [k for k, v in required.items() if v is None]
