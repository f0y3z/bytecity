from __future__ import annotations

from datetime import datetime
from typing import Any

from app.core.builtins import BUILTIN_FACTS, eval_builtin_fact
from app.core.features import FEATURE_REGISTRY, eval_feature
from app.core.ledger import Ledger
from app.core.operators import MISSING
from app.repositories.history_repo import HistoryRepo
from app.schemas.rules import Ruleset


def _collect_from_condition(cond: dict[str, Any], out: list[str], seen: set[str]) -> None:
    if "fact" in cond:
        fact_name = cond["fact"]
        if isinstance(fact_name, str) and fact_name not in seen:
            seen.add(fact_name)
            out.append(fact_name)
        return
    if "all" in cond and isinstance(cond["all"], list):
        for child in cond["all"]:
            if isinstance(child, dict):
                _collect_from_condition(child, out, seen)
        return
    if "any" in cond and isinstance(cond["any"], list):
        for child in cond["any"]:
            if isinstance(child, dict):
                _collect_from_condition(child, out, seen)
        return
    if "not" in cond and isinstance(cond["not"], dict):
        _collect_from_condition(cond["not"], out, seen)


def collect_ruleset_facts(ruleset: Ruleset) -> list[str]:
    """Collect all fact names read by enabled rules, in declaration order."""
    out: list[str] = []
    seen: set[str] = set()
    for rule in ruleset.rules:
        if not rule.enabled:
            continue
        _collect_from_condition(rule.when, out, seen)
    return out


def resolve_event_field(event: dict[str, Any], path: str) -> Any:
    """Resolve event.<dotted path>. Returns MISSING if absent, null, or indexing into list."""
    cur: Any = event
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
        if cur is None:
            return MISSING
    return cur


def compute_response_facts(
    ruleset: Ruleset,
    event: dict[str, Any],
    ts: datetime,
    ledger: Ledger,
    history: HistoryRepo,
) -> dict[str, Any]:
    """Compute every built-in fact and feature read by any enabled rule."""
    fact_names = collect_ruleset_facts(ruleset)
    facts: dict[str, Any] = {}
    for name in fact_names:
        if name.startswith("event."):
            continue
        if name in BUILTIN_FACTS:
            facts[name] = eval_builtin_fact(name, event, ts, ledger, history)
        elif name in FEATURE_REGISTRY:
            facts[name] = eval_feature(name, event, ts, history)
        else:
            facts[name] = None
    return facts
