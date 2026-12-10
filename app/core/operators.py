from __future__ import annotations

import unicodedata
from typing import Any

MISSING = object()


def _same_json_equal(a: Any, b: Any) -> bool:
    if type(a) is bool or type(b) is bool:
        return type(a) is bool and type(b) is bool and a == b
    if type(a) is int and type(b) is int:
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b


def _same_json_type(a: Any, b: Any) -> bool:
    if type(a) is bool or type(b) is bool:
        return type(a) is bool and type(b) is bool
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return True
    return type(a) is type(b)


def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_operator(fact_val: Any, op: str, target_val: Any) -> bool:
    """Evaluate one leaf condition according to Rule Language §1.4."""
    if op == "is_missing":
        return fact_val is MISSING or fact_val is None

    if fact_val is MISSING or fact_val is None:
        return False

    if op == "eq":
        return _same_json_equal(fact_val, target_val)

    if op == "neq":
        if not _same_json_type(fact_val, target_val):
            return False
        return not _same_json_equal(fact_val, target_val)

    if op in ("gt", "gte", "lt", "lte"):
        if type(fact_val) is not int or type(target_val) is not int:
            return False
        if op == "gt":
            return fact_val > target_val
        if op == "gte":
            return fact_val >= target_val
        if op == "lt":
            return fact_val < target_val
        return fact_val <= target_val

    if op in ("in", "not_in"):
        if not isinstance(target_val, list):
            return False
        matched = any(_same_json_equal(fact_val, item) for item in target_val)
        return matched if op == "in" else not matched

    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(target_val, list):
            return False
        if not all(isinstance(item, str) for item in target_val):
            return False
        if not target_val:
            return False
        haystack = _nfc_lower(fact_val)
        return any(_nfc_lower(item) in haystack for item in target_val)

    return False
