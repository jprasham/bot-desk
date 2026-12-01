"""Rule loading for the engine. Same JSON Schema and indicator registry as the edge functions."""
from __future__ import annotations

import json
from functools import lru_cache

from jsonschema import Draft202012Validator

from botdesk.config import REPO_ROOT

SHARED = REPO_ROOT / "supabase" / "functions" / "_shared" / "schema"


@lru_cache(maxsize=1)
def validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads((SHARED / "rule.schema.json").read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def indicators() -> dict:
    raw = json.loads((SHARED / "indicators.json").read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def schema_errors(rule: dict) -> list[str]:
    return [f"{'/'.join(map(str, e.absolute_path)) or 'rule'}: {e.message}" for e in validator().iter_errors(rule)]
