from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.core.timeutil import whole_minutes_between
from app.repositories.history_repo import HistoryEntry, HistoryRepo, extract_key

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    name: str
    types: tuple[str, ...]
    key: str
    window_min: int | None
    include_current: bool
    agg: str  # count, sum_amount, max_amount, distinct, last, mins_since
    target_field: str | None = None
    filter_fn: Callable[[dict[str, Any]], bool] | None = None


def _is_fail(e: dict[str, Any]) -> bool:
    return e.get("success") is False


def _is_success(e: dict[str, Any]) -> bool:
    return e.get("success") is True


def _amount_gte_10000(e: dict[str, Any]) -> bool:
    amt = e.get("amount")
    return type(amt) is int and amt >= 10000


def _amount_lte_100(e: dict[str, Any]) -> bool:
    amt = e.get("amount")
    return type(amt) is int and amt <= 100


def _cp_first_seen_missing(e: dict[str, Any]) -> bool:
    cp = e.get("counterparty")
    if not isinstance(cp, dict):
        return True
    return cp.get("first_seen") is None


def _build_registry() -> dict[str, FeatureSpec]:
    specs: list[FeatureSpec] = [
        FeatureSpec("f.agents_90m", ("MFS_CASHOUT",), "account", 90, True, "distinct", "agent_id"),
        FeatureSpec("f.bills_20m", ("BILL_PAY",), "account", 20, False, "count"),
        FeatureSpec("f.card_30m", ("CARD_TXN",), "card", 30, False, "count"),
        FeatureSpec("f.card_cnt_5m", ("CARD_TXN",), "card", 5, False, "count"),
        FeatureSpec("f.card_count_10m", ("CARD_TXN",), "card", 10, False, "count"),
        FeatureSpec("f.card_txn_15m", ("CARD_TXN",), "card", 15, False, "count"),
        FeatureSpec("f.card_max_120m", ("CARD_TXN",), "card", 120, True, "max_amount"),
        FeatureSpec("f.card_max_30m", ("CARD_TXN",), "card", 30, False, "max_amount"),
        FeatureSpec("f.cash_count_60m", ("MFS_CASHOUT",), "customer", 60, False, "count"),
        FeatureSpec("f.cash_max_45m", ("MFS_CASHOUT",), "account", 45, False, "max_amount"),
        FeatureSpec("f.cashouts_10m", ("MFS_CASHOUT",), "account", 10, False, "count"),
        FeatureSpec("f.cp_senders_30m", ("TRANSFER",), "payee", 30, True, "distinct", "account_id"),
        FeatureSpec("f.cust_amt_60m", ("TRANSFER", "LOGIN"), "customer", 60, False, "sum_amount"),
        FeatureSpec(
            "f.dev_big_60m",
            ("TRANSFER", "MFS_CASHOUT"),
            "device",
            60,
            False,
            "count",
            filter_fn=_amount_gte_10000,
        ),
        FeatureSpec(
            "f.dev_fail_30m",
            ("LOGIN",),
            "device",
            30,
            False,
            "count",
            filter_fn=_is_fail,
        ),
        FeatureSpec("f.dev_people_60m", ("LOGIN", "TRANSFER"), "device", 60, False, "distinct", "customer.id"),
        FeatureSpec("f.devices_60m", ("LOGIN",), "customer", 60, False, "distinct", "device_id"),
        FeatureSpec(
            "f.failed_25m",
            ("LOGIN",),
            "customer",
            25,
            False,
            "count",
            filter_fn=_is_fail,
        ),
        FeatureSpec("f.last_memo", ("TRANSFER",), "account", None, False, "last", "memo"),
        FeatureSpec(
            "f.last_out_memo",
            ("TRANSFER", "MFS_CASHOUT"),
            "account",
            None,
            False,
            "last",
            "memo",
        ),
        FeatureSpec("f.last_reset_method", ("PASSWORD_RESET",), "customer", None, False, "last", "method"),
        FeatureSpec(
            "f.mins_since_device_change",
            ("DEVICE_CHANGE",),
            "customer",
            None,
            False,
            "mins_since",
        ),
        FeatureSpec(
            "f.mins_since_fail",
            ("LOGIN",),
            "customer",
            None,
            False,
            "mins_since",
            filter_fn=_is_fail,
        ),
        FeatureSpec(
            "f.mins_since_login",
            ("LOGIN",),
            "customer",
            None,
            False,
            "mins_since",
            filter_fn=_is_success,
        ),
        FeatureSpec("f.mins_since_out", OUT_TYPES, "account", None, False, "mins_since"),
        FeatureSpec("f.mins_since_reset", ("PASSWORD_RESET",), "customer", None, False, "mins_since"),
        FeatureSpec("f.mins_since_sim_swap", ("SIM_SWAP",), "customer", None, False, "mins_since"),
        FeatureSpec("f.new_device", ("DEVICE_CHANGE",), "customer", None, False, "last", "new_device_id"),
        FeatureSpec("f.out_cnt_60m", OUT_TYPES, "account", 60, False, "count"),
        FeatureSpec(
            "f.out_new_sum_90m",
            ("TRANSFER",),
            "account",
            90,
            False,
            "sum_amount",
            filter_fn=_cp_first_seen_missing,
        ),
        FeatureSpec("f.out_sum_30m_inc", OUT_TYPES, "account", 30, True, "sum_amount"),
        FeatureSpec("f.payers_60m", ("TRANSFER",), "payee", 60, False, "distinct", "account_id"),
        FeatureSpec("f.senders_15m", ("TRANSFER",), "payee", 15, True, "distinct", "account_id"),
        FeatureSpec("f.senders_to_cp_60m", ("TRANSFER",), "payee", 60, True, "distinct", "account_id"),
        FeatureSpec(
            "f.small_card_10m",
            ("CARD_TXN",),
            "card",
            10,
            False,
            "count",
            filter_fn=_amount_lte_100,
        ),
        FeatureSpec("f.tr_max_60m", ("TRANSFER",), "account", 60, False, "max_amount"),
    ]

    for n in (20, 30, 45, 60):
        specs.append(
            FeatureSpec(
                f"f.failed_logins_{n}m",
                ("LOGIN",),
                "customer",
                n,
                False,
                "count",
                filter_fn=_is_fail,
            )
        )

    for n in (10, 15, 20, 25, 30):
        specs.append(FeatureSpec(f"f.out_count_{n}m", OUT_TYPES, "account", n, False, "count"))

    for n in (15, 30, 60, 90):
        specs.append(FeatureSpec(f"f.out_sum_{n}m", OUT_TYPES, "account", n, False, "sum_amount"))

    return {spec.name: spec for spec in specs}


FEATURE_REGISTRY: dict[str, FeatureSpec] = _build_registry()


def _get_dotted(event: dict[str, Any], path: str) -> Any:
    cur: Any = event
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
        if cur is None:
            return None
    return cur


def _distinct_token(val: Any) -> tuple[type, Any]:
    if isinstance(val, (dict, list)):
        return (type(val), json.dumps(val, sort_keys=True, ensure_ascii=False))
    return (type(val), val)


def _matching_entries_window(
    spec: FeatureSpec,
    event: dict[str, Any],
    ts: datetime,
    key_val: str,
    history: HistoryRepo,
) -> list[dict[str, Any]]:
    """Collect matching events in [ts - W, ts] (plus current event if include_current)."""
    assert spec.window_min is not None
    window_start = ts - timedelta(minutes=spec.window_min)
    matched: list[dict[str, Any]] = []

    for ev_type in spec.types:
        bucket = history.iter_type_key_reverse(ev_type, spec.key, key_val)
        for entry in reversed(bucket):
            if entry.ts < window_start:
                break
            if entry.ts > ts:
                continue
            if spec.filter_fn is None or spec.filter_fn(entry.event):
                matched.append(entry.event)

    if spec.include_current and event["type"] in spec.types:
        if spec.filter_fn is None or spec.filter_fn(event):
            matched.append(event)

    return matched


def _latest_matching_entry(
    spec: FeatureSpec,
    key_val: str,
    history: HistoryRepo,
) -> HistoryEntry | None:
    best: HistoryEntry | None = None
    for ev_type in spec.types:
        bucket = history.iter_type_key_reverse(ev_type, spec.key, key_val)
        for entry in reversed(bucket):
            if spec.filter_fn is None or spec.filter_fn(entry.event):
                if best is None or entry.seq > best.seq:
                    best = entry
                break
    return best


def eval_feature(
    name: str,
    event: dict[str, Any],
    ts: datetime,
    history: HistoryRepo,
) -> Any:
    """Compute a feature from the declarative registry; returns None when missing."""
    spec = FEATURE_REGISTRY.get(name)
    if spec is None:
        return None

    key_val = extract_key(event, spec.key)
    if key_val is None:
        return None

    if spec.agg == "last":
        assert spec.target_field is not None
        latest = _latest_matching_entry(spec, key_val, history)
        if latest is None:
            return None
        return _get_dotted(latest.event, spec.target_field)

    if spec.agg == "mins_since":
        latest = _latest_matching_entry(spec, key_val, history)
        if latest is None:
            return None
        return whole_minutes_between(ts, latest.ts)

    events = _matching_entries_window(spec, event, ts, key_val, history)

    if spec.agg == "count":
        return len(events)

    if spec.agg == "sum_amount":
        total = 0
        for ev in events:
            amt = ev.get("amount")
            if type(amt) is int:
                total += amt
        return total

    if spec.agg == "max_amount":
        best_amt: int | None = None
        for ev in events:
            amt = ev.get("amount")
            if type(amt) is int:
                if best_amt is None or amt > best_amt:
                    best_amt = amt
        return best_amt

    if spec.agg == "distinct":
        assert spec.target_field is not None
        seen: set[tuple[type, Any]] = set()
        for ev in events:
            val = _get_dotted(ev, spec.target_field)
            if val is not None:
                seen.add(_distinct_token(val))
        return len(seen)

    return None
