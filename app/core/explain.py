from __future__ import annotations

import json
from typing import Any


def _fmt_val(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if val is None:
        return "null"
    if isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    return str(val)


def build_explanation(
    *,
    decision: str,
    reason_codes: list[str],
    matched_rules: list[str],
    facts: dict[str, Any] | None = None,
    system_note: str | None = None,
) -> str:
    if system_note:
        return system_note
    reasons_str = ", ".join(reason_codes)
    if matched_rules:
        rules_str = ", ".join(matched_rules)
        base = f"{decision} by {rules_str} ({reasons_str})"
    else:
        base = f"{decision} ({reasons_str})"
    if facts:
        fact_parts = ", ".join(f"{k}={_fmt_val(v)}" for k, v in facts.items())
        return f"{base}; facts: {fact_parts}."
    return f"{base}."
