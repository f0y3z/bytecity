from __future__ import annotations

from datetime import datetime
from typing import Any

from app.core.ledger import Ledger
from app.core.timeutil import (
    calendar_days_diff,
    dhaka_hour,
    parse_date,
    whole_minutes_between,
)
from app.repositories.history_repo import HistoryRepo
from app.schemas.events import MONEY_OUT_TYPES

BUILTIN_FACTS = frozenset(
    {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }
)


def eval_builtin_fact(
    name: str,
    event: dict[str, Any],
    ts: datetime,
    ledger: Ledger,
    history: HistoryRepo,
) -> Any:
    """Compute a built-in fact for the current event; returns None when missing."""
    event_type = event["type"]
    if event_type not in MONEY_OUT_TYPES:
        return None

    if name == "account.balance":
        return ledger.available_balance(event["account_id"])

    if name == "txn.hour":
        return dhaka_hour(ts)

    if name == "txn.geo_is_home":
        geo = event.get("geo")
        if not isinstance(geo, str):
            return None
        home_geo = event.get("customer", {}).get("home_geo")
        if not isinstance(home_geo, str):
            return None
        return geo == home_geo

    if name == "txn.amount_pct_of_monthly_avg":
        amount = event["amount"]
        avg_monthly_out = event["customer"]["avg_monthly_out"]
        return (amount * 100) // max(1, avg_monthly_out)

    if event_type != "TRANSFER":
        return None

    cp = event["counterparty"]

    if name == "counterparty.is_new":
        return cp["first_seen"] is None

    if name == "counterparty.first_seen_days":
        first_seen = cp.get("first_seen")
        if first_seen is None:
            return None
        return calendar_days_diff(ts, parse_date(first_seen))

    if name == "counterparty.confirmed_fraud":
        return cp["account_id"] in ledger.fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        cust_id = event["customer"]["id"]
        cp_acct = cp["account_id"]
        added_ts = history.latest_beneficiary_add.get((cust_id, cp_acct))
        if added_ts is None:
            return None
        return whole_minutes_between(ts, added_ts)

    return None
