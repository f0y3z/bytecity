from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.main import create_app


def _valid_session_start(sid: str = "S-VAL") -> dict[str, Any]:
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
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _valid_transfer(sid: str = "S-VAL", seq: int = 2) -> dict[str, Any]:
    return {
        "session_id": sid,
        "seq": seq,
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:00+06:00",
        "type": "TRANSFER",
        "customer": {
            "id": "C-1",
            "segment": "SALARIED",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 10000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": 500,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-1",
            "bank": "Bank",
            "name": "Payee",
            "first_seen": None,
        },
    }


@pytest.mark.asyncio
async def test_health_and_error_contract(tmp_path: Path) -> None:
    app = create_app(Settings(event_log_dir=str(tmp_path / "logs")), run_startup_tasks=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        rh = await client.get("/health")
        assert rh.status_code == 200
        assert rh.json() == {"status": "ok"}

        # 404 returns JSON
        r404 = await client.get("/nonexistent")
        assert r404.status_code == 404
        assert r404.json() == {"error": "NOT_FOUND"}

        # MALFORMED_JSON
        r_bad_json = await client.post("/decide", content=b"{not json")
        assert r_bad_json.status_code == 400
        assert r_bad_json.json() == {"error": "MALFORMED_JSON"}

        r_not_obj = await client.post("/decide", json=[1, 2, 3])
        assert r_not_obj.status_code == 400
        assert r_not_obj.json() == {"error": "MALFORMED_JSON"}

        # MISSING_FIELD for type & UNKNOWN_TYPE
        r_no_type = await client.post("/decide", json={"session_id": "S-1", "seq": 1})
        assert r_no_type.status_code == 400
        assert r_no_type.json() == {"error": "MISSING_FIELD"}

        r_bad_type = await client.post("/decide", json={"type": "NOPE"})
        assert r_bad_type.status_code == 400
        assert r_bad_type.json() == {"error": "UNKNOWN_TYPE"}

        # UNKNOWN_SESSION
        r_unk_sess = await client.post("/decide", json=_valid_transfer("S-MISSING", 2))
        assert r_unk_sess.status_code == 400
        assert r_unk_sess.json() == {"error": "UNKNOWN_SESSION"}

        # Start session
        assert (await client.post("/decide", json=_valid_session_start())).status_code == 200

        # MISSING_FIELD: counterparty.first_seen key missing vs null (null is valid!)
        tr_no_fs = _valid_transfer()
        del tr_no_fs["counterparty"]["first_seen"]
        r_no_fs = await client.post("/decide", json=tr_no_fs)
        assert r_no_fs.status_code == 400
        assert r_no_fs.json() == {"error": "MISSING_FIELD"}

        # INVALID_FIELD cases: bool amount, float amount, bad ts, bad rail, bad seq
        for mutator in [
            lambda e: e.update({"amount": True}),
            lambda e: e.update({"amount": 10.0}),
            lambda e: e.update({"amount": 0}),
            lambda e: e.update({"seq": 0}),
            lambda e: e.update({"ts": "2026-12-10T22:05:00Z"}),
            lambda e: e.update({"rail": "SWIFT"}),
            lambda e: e["customer"].update({"segment": "VIP"}),
            lambda e: e["customer"].update({"age_band": "99+"}),
            lambda e: e["counterparty"].update({"first_seen": "2026-02-30"}),
        ]:
            ev = _valid_transfer()
            mutator(ev)
            r_inv = await client.post("/decide", json=ev)
            assert r_inv.status_code == 400
            assert r_inv.json() == {"error": "INVALID_FIELD"}

        # UNKNOWN_ACCOUNT (sender and INTERNAL counterparty)
        tr_unk_acc = _valid_transfer()
        tr_unk_acc["account_id"] = "A-999"
        r_ua1 = await client.post("/decide", json=tr_unk_acc)
        assert r_ua1.status_code == 400
        assert r_ua1.json() == {"error": "UNKNOWN_ACCOUNT"}

        tr_unk_cp = _valid_transfer()
        tr_unk_cp["rail"] = "INTERNAL"
        tr_unk_cp["counterparty"]["account_id"] = "A-999"
        r_ua2 = await client.post("/decide", json=tr_unk_cp)
        assert r_ua2.status_code == 400
        assert r_ua2.json() == {"error": "UNKNOWN_ACCOUNT"}

        # Extra unknown fields (even named "merchant": {}) on TRANSFER must be ignored
        tr_extra = _valid_transfer(seq=2)
        tr_extra["merchant"] = {}
        tr_extra["extra_flag"] = 123
        r_ok = await client.post("/decide", json=tr_extra)
        assert r_ok.status_code == 200
        assert r_ok.json()["decision"] == "APPROVE"
