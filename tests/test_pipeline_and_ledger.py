from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.main import create_app


def _customer(cid: str = "C-1") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 1,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


def _session_start(
    *,
    sid: str = "S-PIPE",
    hold_cap: int = 1,
    gap_ms: int = 1500,
    rules: list[dict[str, Any]] | None = None,
    accounts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_cap,
            "gap_timeout_ms": gap_ms,
            "accounts": accounts
            or [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": rules or [],
            },
        },
    }


def _transfer(
    sid: str,
    seq: int,
    ts: str,
    *,
    account_id: str = "A-1",
    customer_id: str = "C-1",
    amount: int = 2000,
    rail: str = "INTERNAL",
    cp_id: str = "A-2",
    memo: str | None = None,
) -> dict[str, Any]:
    ev: dict[str, Any] = {
        "session_id": sid,
        "seq": seq,
        "ts": ts,
        "received_at": ts,
        "type": "TRANSFER",
        "customer": _customer(customer_id),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp_id,
            "bank": "Byte City Bank",
            "name": "Receiver",
            "first_seen": None,
        },
    }
    if memo is not None:
        ev["memo"] = memo
    return ev


@pytest.mark.asyncio
async def test_pipeline_hold_capacity_internal_verdicts_and_freeze(tmp_path: Path) -> None:
    rules = [
        {
            "id": "R-HOLD",
            "priority": 10,
            "enabled": True,
            "text": 'If the memo is "holdme", hold it for the analysts as mule activity, and don\'t check any further rules.',
        },
        {
            "id": "R-FREEZE",
            "priority": 20,
            "enabled": True,
            "text": 'If the memo is "freezeme", decline it as an account takeover, freeze the account, and don\'t check any further rules.',
        },
        {
            "id": "R-FRAUD-PAYEE",
            "priority": 30,
            "enabled": True,
            "text": "If whether the payee is confirmed fraud equals true, decline it as mule activity, and don't check any further rules.",
        },
    ]
    app = create_app(Settings(event_log_dir=str(tmp_path / "logs")), run_startup_tasks=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r1 = await client.post("/decide", json=_session_start(hold_cap=1, rules=rules))
        assert r1.status_code == 200

        # seq 2: INTERNAL transfer held -> reserves A-1 (10000 -> 8000), A-2 still 5000
        r2 = await client.post(
            "/decide",
            json=_transfer("S-PIPE", 2, "2026-12-10T22:10:00+06:00", amount=2000, memo="holdme"),
        )
        b2 = r2.json()
        assert b2["decision"] == "HOLD"
        assert b2["balance_after"] == 8000

        # seq 3: Second hold in same Dhaka hour (22) exceeds capacity -> APPROVE (HOLD_CAPACITY_EXCEEDED), matched_rules preserved!
        r3 = await client.post(
            "/decide",
            json=_transfer("S-PIPE", 3, "2026-12-10T22:20:00+06:00", amount=1000, memo="holdme"),
        )
        b3 = r3.json()
        assert b3["decision"] == "APPROVE"
        assert b3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert b3["matched_rules"] == ["R-HOLD"]
        assert b3["balance_after"] == 7000  # A-2 now has 5000 + 1000 = 6000

        # seq 4: ANALYST_VERDICT LEGIT on seq 2 -> captures hold, credits A-2 (+2000 -> 8000)
        r4 = await client.post(
            "/decide",
            json={
                "session_id": "S-PIPE",
                "seq": 4,
                "ts": "2026-12-10T22:25:00+06:00",
                "received_at": "2026-12-10T22:25:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 2,
                "verdict": "LEGIT",
            },
        )
        assert r4.json() == {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        }

        # seq 5: Verify capacity was NOT returned in hour 22 (even after verdict!)
        r5 = await client.post(
            "/decide",
            json=_transfer("S-PIPE", 5, "2026-12-10T22:30:00+06:00", amount=500, memo="holdme"),
        )
        assert r5.json()["decision"] == "APPROVE"
        assert r5.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert r5.json()["balance_after"] == 6500  # A-2 now 8500

        # seq 6: Next Dhaka hour (23) has fresh capacity -> HOLD!
        r6 = await client.post(
            "/decide",
            json=_transfer("S-PIPE", 6, "2026-12-10T23:05:00+06:00", amount=1500, memo="holdme"),
        )
        assert r6.json()["decision"] == "HOLD"
        assert r6.json()["balance_after"] == 5000

        # seq 7: FRAUD verdict on seq 6 -> releases 1500 back to A-1 (6500) AND marks A-2 as confirmed_fraud!
        await client.post(
            "/decide",
            json={
                "session_id": "S-PIPE",
                "seq": 7,
                "ts": "2026-12-10T23:10:00+06:00",
                "received_at": "2026-12-10T23:10:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 6,
                "verdict": "FRAUD",
            },
        )

        # seq 8: Transfer to A-2 hits R-FRAUD-PAYEE because counterparty.confirmed_fraud == True
        r8 = await client.post(
            "/decide",
            json=_transfer("S-PIPE", 8, "2026-12-10T23:15:00+06:00", amount=500, memo="clean"),
        )
        b8 = r8.json()
        assert b8["decision"] == "DECLINE"
        assert b8["matched_rules"] == ["R-FRAUD-PAYEE"]
        assert b8["balance_after"] == 6500
        assert b8["facts"]["counterparty.confirmed_fraud"] is True

        # seq 9: Insufficient funds on A-1 (6500 < 9000) -> DECLINE INSUFFICIENT_FUNDS, no facts
        r9 = await client.post(
            "/decide",
            json=_transfer("S-PIPE", 9, "2026-12-10T23:20:00+06:00", amount=9000, memo="clean"),
        )
        b9 = r9.json()
        assert b9["decision"] == "DECLINE"
        assert b9["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert b9["matched_rules"] == []
        assert b9["balance_after"] == 6500
        assert "facts" not in b9

        # seq 10: Freeze A-1
        r10 = await client.post(
            "/decide",
            json=_transfer("S-PIPE", 10, "2026-12-10T23:25:00+06:00", amount=100, memo="freezeme"),
        )
        b10 = r10.json()
        assert b10["decision"] == "DECLINE"
        assert b10["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert b10["balance_after"] == 6500

        # seq 11: Money-out on frozen A-1 -> ACCOUNT_FROZEN
        r11 = await client.post(
            "/decide",
            json=_transfer("S-PIPE", 11, "2026-12-10T23:30:00+06:00", amount=100, memo="clean"),
        )
        assert r11.json()["decision"] == "DECLINE"
        assert r11.json()["reason_codes"] == ["ACCOUNT_FROZEN"]
        assert r11.json()["balance_after"] == 6500

        # seq 12: Money-in on frozen A-1 STILL credits!
        r12 = await client.post(
            "/decide",
            json={
                "session_id": "S-PIPE",
                "seq": 12,
                "ts": "2026-12-10T23:35:00+06:00",
                "received_at": "2026-12-10T23:35:00+06:00",
                "type": "SALARY_CREDIT",
                "customer": _customer("C-1"),
                "account_id": "A-1",
                "amount": 3500,
                "source": "Employer",
            },
        )
        assert r12.json()["decision"] == "APPROVE"
        assert r12.json()["balance_after"] == 10000

        # seq 13: Verify A-2 received seq 3 (+1000) and seq 4/2 (+2000) and seq 5 (+500) -> 5000 + 3500 = 8500
        r13 = await client.post(
            "/decide",
            json=_transfer(
                "S-PIPE",
                13,
                "2026-12-10T23:40:00+06:00",
                account_id="A-2",
                customer_id="C-2",
                amount=500,
                rail="NPSB",
                cp_id="X-EXT",
                memo="clean",
            ),
        )
        assert r13.json()["decision"] == "APPROVE"
        assert r13.json()["balance_after"] == 8000
