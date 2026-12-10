from __future__ import annotations

import asyncio
import random
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.compiler.gemini_client import GeminiCallError
from app.compiler.key_pool import KeyPool, KeySlot
from app.compiler.orchestrator import CompileOrchestrator
from app.config import Settings
from app.main import create_app


class FakeBatchClient:
    def __init__(self, pool: KeyPool, behavior: Any) -> None:
        self.pool = pool
        self.behavior = behavior
        self.calls: list[tuple[str, str, list[str]]] = []

    async def compile_batch(
        self, rules: list[dict[str, Any]], slot: KeySlot
    ) -> list[dict[str, Any]]:
        self.calls.append((slot.key_name, slot.model, [r["id"] for r in rules]))
        return await self.behavior(rules, slot, self.pool)


def _settings_two_keys(tmp_path: Path, **overrides: Any) -> Settings:
    base = dict(
        gemini_keys=[("GEMINI_API_KEY_1", "k1"), ("GEMINI_API_KEY_2", "k2")],
        gemini_model_primary="gemini-2.5-flash",
        gemini_model_fallback="gemini-2.5-flash-lite",
        gemini_timeout_seconds=1.0,
        gemini_hedge_after_seconds=0.05,
        compile_deadline_seconds=0.6,
        key_cooldown_seconds=5.0,
        breaker_failures=2,
        breaker_window_seconds=10.0,
        breaker_open_seconds=5.0,
        event_log_dir=str(tmp_path / "logs"),
    )
    base.update(overrides)
    return Settings(**base)


@pytest.mark.asyncio
async def test_hedging_rate_limit_breaker_and_verifier_rejection(tmp_path: Path) -> None:
    cfg = _settings_two_keys(tmp_path)
    pool = KeyPool(cfg)

    async def behavior(rules: list[dict[str, Any]], slot: KeySlot, p: KeyPool) -> list[dict[str, Any]]:
        if slot.key_name == "GEMINI_API_KEY_1" and slot.model == cfg.gemini_model_primary:
            p.mark_rate_limited(slot, 10.0)
            raise GeminiCallError("rate_limit", "429")
        # Hedged slot returns valid rule for R-1, wrong boundary for R-2 (rejected by verifier)
        out = []
        for r in rules:
            if r["id"] == "R-1":
                out.append(
                    {
                        "id": "R-1",
                        "when": {"fact": "risk_score", "op": "gte", "value": 80},
                        "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
                        "stop": False,
                    }
                )
            else:
                out.append(
                    {
                        "id": "R-2",
                        "when": {"fact": "event.amount", "op": "lt", "value": 9999},  # wrong op vs text!
                        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
                        "stop": True,
                    }
                )
        return out

    client = FakeBatchClient(pool, behavior)
    orch = CompileOrchestrator(cfg, pool, client)

    ruleset = await orch.compile_ruleset(
        {
            "version": "R-TEST",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-1",
                    "priority": 10,
                    "enabled": True,
                    "text": "When the obscure risk score reaches at least 80, hold it as mule activity, and keep checking the rest.",
                },
                {
                    "id": "R-2",
                    "priority": 20,
                    "enabled": True,
                    "text": "When the obscure amount limit is more than 9999, decline it as account takeover, and don't check any further rules.",
                },
            ],
        }
    )

    assert len(client.calls) >= 2
    assert ruleset.rules[0].degraded is False
    assert ruleset.rules[0].when == {"fact": "risk_score", "op": "gte", "value": 80}
    # R-2 rejected by verifier -> degraded never-matching rule
    assert ruleset.rules[1].degraded is True
    assert ruleset.rules[1].when == {"any": []}

    # Subsequent transient failures trip circuit breaker
    async def fail_behavior(rules: list[dict[str, Any]], slot: KeySlot, p: KeyPool) -> list[dict[str, Any]]:
        p.record_transient_failure(slot, "500")
        raise GeminiCallError("transient", "500")

    client.behavior = fail_behavior
    await orch.compile_ruleset(
        {
            "version": "R-FAIL",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-3",
                    "priority": 10,
                    "enabled": True,
                    "text": "When the mysterious signal equals 42, hold it as card testing, and keep checking the rest.",
                }
            ],
        }
    )
    assert pool.is_breaker_open() is True


@pytest.mark.asyncio
async def test_inflight_dedup_across_concurrent_sessions(tmp_path: Path) -> None:
    cfg = _settings_two_keys(tmp_path, gemini_hedge_after_seconds=5.0, compile_deadline_seconds=2.0)
    pool = KeyPool(cfg)

    async def slow_behavior(rules: list[dict[str, Any]], slot: KeySlot, p: KeyPool) -> list[dict[str, Any]]:
        await asyncio.sleep(0.05)
        return [
            {
                "id": rules[0]["id"],
                "when": {"fact": "custom_score", "op": "gte", "value": 75},
                "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False},
                "stop": False,
            }
        ]

    client = FakeBatchClient(pool, slow_behavior)
    orch = CompileOrchestrator(cfg, pool, client)

    raw = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-DEDUP",
                "priority": 10,
                "enabled": True,
                "text": "When custom score is at least 75, hold it as mule activity, and keep checking the rest.",
            }
        ],
    }
    rs1, rs2 = await asyncio.gather(orch.compile_ruleset(raw), orch.compile_ruleset(raw))
    assert rs1.rules[0].when == rs2.rules[0].when == {"fact": "custom_score", "op": "gte", "value": 75}
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_jsonl_crash_recovery_without_calling_gemini(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    cfg = Settings(event_log_dir=str(log_dir))
    app1 = create_app(cfg, run_startup_tasks=True)

    start_ev = {
        "session_id": "S-REC",
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 80,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-1",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the amount is at least 4000 Taka, then hold it for the analysts as mule activity, and don't check any further rules.",
                    }
                ],
            },
        },
    }
    bill3 = {
        "session_id": "S-REC",
        "seq": 3,
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": "2026-12-10T22:05:00+06:00",
        "type": "BILL_PAY",
        "customer": {
            "id": "C-1",
            "segment": "GENERAL",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 1,
            "avg_monthly_out": 10000,
            "home_geo": "Dhaka",
        },
        "account_id": "A-1",
        "amount": 4500,
        "biller_category": "GAS",
    }

    async with app1.router.lifespan_context(app1):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app1), base_url="http://test"
        ) as client:
            assert (await client.post("/decide", json=start_ev)).status_code == 200
            r3 = await client.post("/decide", json=bill3)
            assert r3.status_code == 200
            assert r3.json()["decision"] == "HOLD"
            assert r3.json()["balance_after"] == 5500

    # Restart app on same log_dir; verify duplicate seq 3, stale seq 2, and new seq 4 work!
    app2 = create_app(cfg, run_startup_tasks=True)
    async with app2.router.lifespan_context(app2):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app2), base_url="http://test"
        ) as client:
            dup3 = await client.post("/decide", json=bill3)
            assert dup3.status_code == 200
            assert dup3.json()["balance_after"] == 5500

            late2 = await client.post("/decide", json={**bill3, "seq": 2, "amount": 100})
            assert late2.status_code == 409
            assert late2.json() == {"error": "STALE_SEQ"}

            bill4 = {**bill3, "seq": 4, "ts": "2026-12-10T22:06:00+06:00", "received_at": "2026-12-10T22:06:00+06:00", "amount": 1000}
            r4 = await client.post("/decide", json=bill4)
            assert r4.status_code == 200
            assert r4.json()["decision"] == "APPROVE"
            assert r4.json()["balance_after"] == 4500


@pytest.mark.asyncio
async def test_chaos_multi_session_shuffle_duplicates_drops(tmp_path: Path) -> None:
    rng = random.Random(42)
    app = create_app(Settings(event_log_dir=str(tmp_path / "logs")), run_startup_tasks=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        sessions = ["S-C1", "S-C2", "S-C3"]
        for sid in sessions:
            r = await client.post(
                "/decide",
                json={
                    "session_id": sid,
                    "seq": 1,
                    "ts": "2026-12-10T22:00:00+06:00",
                    "received_at": "2026-12-10T22:00:00+06:00",
                    "type": "SESSION_START",
                    "config": {
                        "night_start": "2026-12-10T22:00:00+06:00",
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 3,
                        "gap_timeout_ms": 60,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 20000}],
                        "rules": {
                            "version": "R-1",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [],
                        },
                    },
                },
            )
            assert r.status_code == 200

        deliveries: list[dict[str, Any]] = []
        for sid in sessions:
            for seq in range(2, 12):
                if seq == 5:
                    continue  # drop seq 5 in every session
                ev = {
                    "session_id": sid,
                    "seq": seq,
                    "ts": f"2026-12-10T22:01:{seq:02d}+06:00",
                    "received_at": f"2026-12-10T22:01:{seq:02d}+06:00",
                    "type": "BILL_PAY",
                    "customer": {
                        "id": "C-1",
                        "segment": "GENERAL",
                        "age_band": "26-35",
                        "account_age_days": 100,
                        "last_active_days": 1,
                        "avg_monthly_out": 10000,
                        "home_geo": "Dhaka",
                    },
                    "account_id": "A-1",
                    "amount": 500,
                    "biller_category": "GAS",
                }
                deliveries.append(ev)
                if rng.random() < 0.3:
                    deliveries.append(ev)  # duplicate

        rng.shuffle(deliveries)
        resps = await asyncio.gather(
            *(asyncio.create_task(client.post("/decide", json=ev)) for ev in deliveries)
        )
        for r in resps:
            assert r.status_code in (200, 409)
            assert isinstance(r.json(), dict)
