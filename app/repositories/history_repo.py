from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


def extract_key(event: dict[str, Any], key_kind: str) -> str | None:
    if key_kind == "account":
        val = event.get("account_id")
        return val if isinstance(val, str) else None
    if key_kind == "customer":
        cust = event.get("customer")
        if isinstance(cust, dict):
            val = cust.get("id")
            return val if isinstance(val, str) else None
        return None
    if key_kind == "card":
        val = event.get("card_id")
        return val if isinstance(val, str) else None
    if key_kind == "device":
        val = event.get("device_id")
        return val if isinstance(val, str) else None
    if key_kind == "payee":
        cp = event.get("counterparty")
        if isinstance(cp, dict):
            val = cp.get("account_id")
            return val if isinstance(val, str) else None
        return None
    return None


@dataclass(slots=True)
class HistoryEntry:
    seq: int
    ts: datetime
    event_type: str
    event: dict[str, Any]


@dataclass(slots=True)
class HistoryRepo:
    entries: list[HistoryEntry] = field(default_factory=list)
    by_type_key: dict[tuple[str, str, str], list[HistoryEntry]] = field(
        default_factory=dict
    )
    latest_beneficiary_add: dict[tuple[str, str], datetime] = field(
        default_factory=dict
    )

    def add(self, seq: int, ts: datetime, event: dict[str, Any]) -> None:
        event_type = event["type"]
        entry = HistoryEntry(seq=seq, ts=ts, event_type=event_type, event=event)
        self.entries.append(entry)

        for key_kind in ("account", "customer", "card", "device", "payee"):
            key_val = extract_key(event, key_kind)
            if key_val is not None:
                bucket = self.by_type_key.setdefault((event_type, key_kind, key_val), [])
                bucket.append(entry)

        if event_type == "BENEFICIARY_ADD":
            cust = event.get("customer")
            ben = event.get("beneficiary")
            if isinstance(cust, dict) and isinstance(ben, dict):
                cid = cust.get("id")
                bid = ben.get("account_id")
                if isinstance(cid, str) and isinstance(bid, str):
                    self.latest_beneficiary_add[(cid, bid)] = ts

    def iter_type_key_reverse(
        self, event_type: str, key_kind: str, key_val: str
    ) -> list[HistoryEntry]:
        return self.by_type_key.get((event_type, key_kind, key_val), [])
