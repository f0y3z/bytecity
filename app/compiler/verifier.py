from __future__ import annotations

import re
from typing import Any

from app.compiler.keyword_table import (
    ALL_KNOWN_FACTS,
    ALLOWED_DECISIONS,
    ALLOWED_OPS,
    ALLOWED_REASONS,
)
from app.core.features import FEATURE_REGISTRY

_QUOTED_RE = re.compile(r'"([^"]*)"')
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])-?\d+(?![A-Za-z0-9_.])")
_AGE_BAND_RE = re.compile(r"^(\d+)-(\d+)$|^(\d+)\+$")
_FEATURE_WIN_RE = re.compile(r"^f\.[a-z_]+_(\d+)m(?:_inc)?$")

_REASON_PHRASES: dict[str, tuple[str, ...]] = {
    "ACCOUNT_TAKEOVER": ("account takeover",),
    "MULE_ACTIVITY": ("mule activity",),
    "SOCIAL_ENGINEERING_SCAM": ("social engineering scam",),
    "CARD_TESTING": ("card testing",),
    "DORMANT_REACTIVATION": ("dormant reactivation",),
    "NONE": ("no fraud reason",),
}


def _extract_quoted(text: str) -> list[str]:
    return _QUOTED_RE.findall(text)


def _strip_quoted(text: str) -> str:
    return _QUOTED_RE.sub(" ", text)


def _collect_leaves(
    cond: dict[str, Any], out: list[dict[str, Any]], depth: int = 0
) -> bool:
    if depth > 10 or not isinstance(cond, dict):
        return False
    if "fact" in cond:
        if set(cond.keys()) - {"fact", "op", "value"}:
            return False
        if "op" not in cond:
            return False
        if cond["op"] != "is_missing" and "value" not in cond:
            return False
        out.append(cond)
        return True
    if "all" in cond and len(cond) == 1:
        children = cond["all"]
        if not isinstance(children, list):
            return False
        return all(_collect_leaves(c, out, depth + 1) for c in children)
    if "any" in cond and len(cond) == 1:
        children = cond["any"]
        if not isinstance(children, list):
            return False
        return all(_collect_leaves(c, out, depth + 1) for c in children)
    if "not" in cond and len(cond) == 1:
        return _collect_leaves(cond["not"], out, depth + 1)
    return False


def _valid_value_for_op(op: str, val: Any) -> bool:
    if op == "is_missing":
        return True
    if op in ("gt", "gte", "lt", "lte"):
        return type(val) is int
    if op in ("in", "not_in"):
        return isinstance(val, list)
    if op == "contains_any":
        return isinstance(val, list) and all(isinstance(x, str) for x in val)
    if op in ("eq", "neq"):
        return val is not None and (
            type(val) is bool or type(val) is int or isinstance(val, str)
        )
    return False


def _collect_compiled_tokens(
    leaves: list[dict[str, Any]],
) -> tuple[set[int], set[str]]:
    """Collect all integer values (and numbers embedded in feature names/age bands) and string values."""
    ints: set[int] = set()
    strings: set[str] = set()

    for leaf in leaves:
        fact = leaf["fact"]
        if isinstance(fact, str):
            m = _FEATURE_WIN_RE.match(fact)
            if m:
                ints.add(int(m.group(1)))
            if fact == "f.dev_big_60m":
                ints.add(10000)
                ints.add(60)
            elif fact == "f.small_card_10m":
                ints.add(100)
                ints.add(10)

        op = leaf["op"]
        if op == "is_missing":
            continue
        val = leaf.get("value")
        items = val if isinstance(val, list) else [val]
        for item in items:
            if type(item) is int:
                ints.add(item)
            elif isinstance(item, str):
                strings.add(item)
                am = _AGE_BAND_RE.match(item)
                if am:
                    if am.group(1) and am.group(2):
                        ints.add(int(am.group(1)))
                        ints.add(int(am.group(2)))
                    elif am.group(3):
                        ints.add(int(am.group(3)))
    return ints, strings


def verify_compiled_rule(text: str, compiled: dict[str, Any]) -> tuple[bool, str]:
    """Verify compiled rule JSON against text per Build Guide §9."""
    if not isinstance(compiled, dict):
        return False, "compiled rule is not a dict"

    when = compiled.get("when")
    then = compiled.get("then")
    stop = compiled.get("stop")

    if not isinstance(when, dict) or not isinstance(then, dict) or type(stop) is not bool:
        return False, "missing when/then/stop"

    decision = then.get("decision")
    reason = then.get("reason")
    freeze = then.get("freeze", False)
    if decision not in ALLOWED_DECISIONS:
        return False, f"invalid decision: {decision}"
    if reason not in ALLOWED_REASONS:
        return False, f"invalid reason: {reason}"
    if type(freeze) is not bool:
        return False, "freeze is not bool"

    leaves: list[dict[str, Any]] = []
    if not _collect_leaves(when, leaves):
        return False, "invalid condition tree"

    for leaf in leaves:
        fact = leaf.get("fact")
        op = leaf.get("op")
        if not isinstance(fact, str) or not fact:
            return False, "invalid fact name"
        if op not in ALLOWED_OPS:
            return False, f"invalid op: {op}"
        if not _valid_value_for_op(op, leaf.get("value")):
            return False, f"invalid value for op {op}"
        # Allow known facts or cleanly-named unknown/missing facts (Build Guide §9)
        if fact not in ALL_KNOWN_FACTS and fact not in FEATURE_REGISTRY:
            if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_.]*$", fact):
                return False, f"malformed fact name: {fact}"

    # Check outcome words
    lower_text = text.lower()
    if decision == "APPROVE" and "approve" not in lower_text:
        return False, "decision APPROVE not in text"
    if decision == "HOLD" and "hold" not in lower_text:
        return False, "decision HOLD not in text"
    if decision == "DECLINE" and "decline" not in lower_text:
        return False, "decision DECLINE not in text"

    expected_phrases = _REASON_PHRASES[reason]
    if not any(p in lower_text for p in expected_phrases):
        return False, f"reason {reason} not in text"

    has_freeze_phrase = "freeze the account" in lower_text
    if freeze != (has_freeze_phrase and decision == "DECLINE"):
        return False, "freeze mismatch"

    has_stop_true = (
        "don't check any further rules" in lower_text
        or "do not check any further rules" in lower_text
    )
    has_stop_false = "keep checking the rest" in lower_text
    if has_stop_true and not stop:
        return False, "stop should be true"
    if has_stop_false and stop:
        return False, "stop should be false"

    # Check quoted strings appear exactly
    quoted = _extract_quoted(text)
    compiled_ints, compiled_strings = _collect_compiled_tokens(leaves)
    for q in quoted:
        if q not in compiled_strings:
            return False, f"quoted string missing from compiled values: {q!r}"

    # Check numbers in unquoted text appear in compiled values / windows / age bands
    unquoted = _strip_quoted(text)
    unquoted_for_nums = unquoted
    for band in ("18-25", "26-35", "36-45", "46-59"):
        if band in compiled_strings:
            unquoted_for_nums = unquoted_for_nums.replace(band, " ")
    text_nums = {int(m.group(0)) for m in _NUM_RE.finditer(unquoted_for_nums)}
    for num in text_nums:
        if num not in compiled_ints:
            return False, f"number {num} in text not found in compiled rule"

    # Check boundary operators vs unquoted text keywords
    compiled_ops = {leaf["op"] for leaf in leaves}
    compiled_facts = {leaf["fact"] for leaf in leaves}
    unquoted_lower = unquoted.lower()
    if ("at least" in unquoted_lower or re.search(r"\bor more\b", unquoted_lower)) and not (
        "gte" in compiled_ops
        or "60+" in compiled_strings
        or "f.dev_big_60m" in compiled_facts
    ):
        return False, "expected gte operator"
    if (
        "more than" in unquoted_lower
        and "no more than" not in unquoted_lower
        and "gt" not in compiled_ops
    ):
        return False, "expected gt operator"
    if (
        "or less" in unquoted_lower
        or "no more than" in unquoted_lower
        or "at most" in unquoted_lower
    ) and not ("lte" in compiled_ops or "f.small_card_10m" in compiled_facts):
        return False, "expected lte operator"
    if "less than" in unquoted_lower and "lt" not in compiled_ops:
        return False, "expected lt operator"

    return True, "ok"
