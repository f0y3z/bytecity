from __future__ import annotations

from typing import Any


def ack_response() -> dict[str, Any]:
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def money_response(
    *,
    decision: str,
    reason_codes: list[str],
    matched_rules: list[str],
    actions: list[dict[str, str]],
    balance_after: int,
    explanation: str,
    facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": balance_after,
    }
    if facts is not None:
        body["facts"] = facts
    body["explanation"] = explanation
    return body
