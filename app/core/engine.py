from __future__ import annotations

from typing import Any

from app.core.facts import resolve_event_field
from app.core.operators import MISSING, eval_operator
from app.schemas.rules import CompiledRule


def eval_condition(
    cond: dict[str, Any],
    event: dict[str, Any],
    computed_facts: dict[str, Any],
) -> bool:
    """Evaluate a condition tree strictly to True or False without raising."""
    if "fact" in cond:
        fact_name = cond["fact"]
        op = cond.get("op", "")
        target = cond.get("value")
        if not isinstance(fact_name, str) or not isinstance(op, str):
            return False
        if fact_name.startswith("event."):
            fact_val = resolve_event_field(event, fact_name[len("event.") :])
        elif fact_name in computed_facts:
            val = computed_facts[fact_name]
            fact_val = MISSING if val is None else val
        else:
            fact_val = MISSING
        return eval_operator(fact_val, op, target)

    if "all" in cond:
        children = cond["all"]
        if not isinstance(children, list):
            return False
        return all(
            isinstance(c, dict) and eval_condition(c, event, computed_facts)
            for c in children
        )

    if "any" in cond:
        children = cond["any"]
        if not isinstance(children, list):
            return False
        return any(
            isinstance(c, dict) and eval_condition(c, event, computed_facts)
            for c in children
        )

    if "not" in cond:
        child = cond["not"]
        if not isinstance(child, dict):
            return False
        return not eval_condition(child, event, computed_facts)

    return False


def evaluate_rules(
    rules: list[CompiledRule],
    event: dict[str, Any],
    computed_facts: dict[str, Any],
) -> list[CompiledRule]:
    """Evaluate enabled rules ordered by (priority, id) with stop semantics."""
    ordered = sorted(
        (r for r in rules if r.enabled),
        key=lambda r: (r.priority, r.id),
    )
    matched: list[CompiledRule] = []
    for rule in ordered:
        if eval_condition(rule.when, event, computed_facts):
            matched.append(rule)
            if rule.stop:
                break
    return matched
