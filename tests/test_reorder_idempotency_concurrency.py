from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.main import create_app


def _cust(cid: str = "C-1") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "GENERAL",
        "age_band": "26-35",
        "account_age_days": 100,
        "last_active_days": 1,
        "avg_monthly_out": 10000,
        "home_geo": "Dhaka",
    }


def _start(sid: str, balance: int = 10000, gap_ms: int = 100) -> dict[str, Any]:
    return {
        "session_id": sid,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": gap_ms,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": balance}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _bill(sid: str, seq: int, amount: int = 1000) -> dict[str, Any]:
    sec = f"{seq:02d}"
    return {
        "session_id": sid,
        "seq": seq,
        "ts": f"2026-12-10T22:00:{sec}+06:00",
        "received_at": f"2026-12-10T22:00:{sec}+06:00",
        "type": "BILL_PAY",
        "customer": _cust("C-1"),
        "account_id": "A-1",
        "amount": amount,
        "biller_category": "ELECTRICITY",
    }


@pytest.mark.asyncio
async def test_gap_timeout_stale_seq_idempotency_and_invalid_seq(tmp_path: Path) -> None:
    app = create_app(Settings(event_log_dir=str(tmp_path / "logs")), run_startup_tasks=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.post("/decide", json=_start("S-GAP", gap_ms=80))).status_code == 200

        # Invalid event at seq 2 must NOT consume seq 2
        bad = _bill("S-GAP", 2, amount=-10)
        r_bad = await client.post("/decide", json=bad)
        assert r_bad.status_code == 400
        assert r_bad.json() == {"error": "INVALID_FIELD"}

        # Send seq 3 without seq 2 -> gap timer fires after 80ms, gives up seq 2, processes seq 3
        ev3 = _bill("S-GAP", 3, amount=2000)
        r3 = await client.post("/decide", json=ev3)
        assert r3.status_code == 200
        assert r3.json()["balance_after"] == 8000

        # Late seq 2 -> 409 STALE_SEQ, no balance change
        r2_late = await client.post("/decide", json=_bill("S-GAP", 2, amount=1000))
        assert r2_late.status_code == 409
        assert r2_late.json() == {"error": "STALE_SEQ"}

        # Duplicate seq 3 with different payload -> 409 PAYLOAD_MISMATCH
        r3_mismatch = await client.post("/decide", json=_bill("S-GAP", 3, amount=3000))
        assert r3_mismatch.status_code == 409
        assert r3_mismatch.json() == {"error": "PAYLOAD_MISMATCH"}

        # Change rules at seq 4, then send exact duplicate of seq 3 -> returns original stored response!
        r4 = await client.post(
            "/decide",
            json={
                "session_id": "S-GAP",
                "seq": 4,
                "ts": "2026-12-10T22:01:00+06:00",
                "received_at": "2026-12-10T22:01:00+06:00",
                "type": "RULES_UPDATE",
                "rules": {
                    "version": "R-2",
                    "default": {"decision": "DECLINE", "reason": "NONE"},
                    "rules": [],
                },
            },
        )
        assert r4.status_code == 200
        r3_dup = await client.post("/decide", json=ev3)
        assert r3_dup.status_code == 200
        assert r3_dup.json() == r3.json()


@pytest.mark.asyncio
async def test_duplicate_while_waiting_in_reorder_buffer(tmp_path: Path) -> None:
    app = create_app(Settings(event_log_dir=str(tmp_path / "logs")), run_startup_tasks=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post("/decide", json=_start("S-WAIT", gap_ms=1000))

        ev3 = _bill("S-WAIT", 3, amount=1000)
        t_first = asyncio.create_task(client.post("/decide", json=ev3))
        await asyncio.sleep(0.03)
        t_dup = asyncio.create_task(client.post("/decide", json=ev3))
        t_mismatch = asyncio.create_task(
            client.post("/decide", json=_bill("S-WAIT", 3, amount=999))
        )
        await asyncio.sleep(0.03)
        r2 = await client.post("/decide", json=_bill("S-WAIT", 2, amount=500))
        assert r2.status_code == 200
        assert r2.json()["balance_after"] == 9500

        r_first, r_dup, r_mismatch = await asyncio.gather(t_first, t_dup, t_mismatch)
        assert r_first.status_code == 200
        assert r_dup.status_code == 200
        assert r_first.json() == r_dup.json()
        assert r_first.json()["balance_after"] == 8500
        assert r_mismatch.status_code == 409
        assert r_mismatch.json() == {"error": "PAYLOAD_MISMATCH"}


@pytest.mark.asyncio
async def test_30_concurrent_debits_never_overdraw(tmp_path: Path) -> None:
    app = create_app(Settings(event_log_dir=str(tmp_path / "logs")), run_startup_tasks=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        # Balance 5000, 30 debits of 1000 each -> at most 5 approved, balance never negative
        await client.post("/decide", json=_start("S-CONC", balance=5000, gap_ms=200))
        tasks = [
            asyncio.create_task(client.post("/decide", json=_bill("S-CONC", seq, amount=1000)))
            for seq in range(2, 32)
        ]
        resps = await asyncio.gather(*tasks)
        approved = [r.json() for r in resps if r.json()["decision"] == "APPROVE"]
        declined = [r.json() for r in resps if r.json()["decision"] == "DECLINE"]
        assert len(approved) == 5
        assert len(declined) == 25
        assert all(d["reason_codes"] == ["INSUFFICIENT_FUNDS"] for d in declined)
        assert all(r.json()["balance_after"] >= 0 for r in resps)


@pytest.mark.asyncio
async def test_session_isolation(tmp_path: Path) -> None:
    app = create_app(Settings(event_log_dir=str(tmp_path / "logs")), run_startup_tasks=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.post("/decide", json=_start("S-ISO-1", balance=3000))
        await client.post("/decide", json=_start("S-ISO-2", balance=7000))

        r1 = await client.post("/decide", json=_bill("S-ISO-1", 2, amount=2000))
        r2 = await client.post("/decide", json=_bill("S-ISO-2", 2, amount=2000))
        assert r1.json()["balance_after"] == 1000
        assert r2.json()["balance_after"] == 5000
