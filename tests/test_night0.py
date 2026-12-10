from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.main import create_app

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "night0.json"


def _assert_night0_match(expected_status: int, expected_body: dict[str, Any], resp: httpx.Response) -> None:
    assert resp.status_code == expected_status
    actual = resp.json()
    for key in ("decision", "reason_codes", "matched_rules", "actions"):
        assert actual[key] == expected_body[key], f"Mismatch on {key}: {actual} vs {expected_body}"

    if "balance_after" in expected_body:
        assert actual["balance_after"] == expected_body["balance_after"]
        assert isinstance(actual.get("explanation"), str) and len(actual["explanation"]) > 0
    else:
        assert "balance_after" not in actual
        assert "explanation" not in actual

    if "facts" in expected_body:
        assert actual.get("facts") == expected_body["facts"]
    else:
        assert "facts" not in actual


@pytest.mark.asyncio
async def test_night0_replay(tmp_path: Path) -> None:
    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    deliveries = data["deliveries"]

    cfg = Settings(event_log_dir=str(tmp_path / "logs"))
    app = create_app(cfg, run_startup_tasks=False)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Group deliveries: sequential items run one by one; ooo wave blocks run concurrently staggered ~50ms
        i = 0
        while i < len(deliveries):
            d = deliveries[i]
            if d["wave"] == "seq":
                resp = await client.post("/decide", json=d["event"])
                _assert_night0_match(d["status"], d["body"], resp)
                i += 1
            else:
                block_id = d.get("block")
                wave_items = []
                while i < len(deliveries) and deliveries[i]["wave"] != "seq" and deliveries[i].get("block") == block_id:
                    wave_items.append(deliveries[i])
                    i += 1

                # Night 0 specifies waves[0] = {"kind": "ooo", "order": [4, 3]}
                by_seq = {item["event"]["seq"]: item for item in wave_items}
                order = data["waves"][0]["order"]

                async def _send(item: dict[str, Any], delay_s: float) -> tuple[dict[str, Any], httpx.Response]:
                    if delay_s > 0:
                        await asyncio.sleep(delay_s)
                    r = await client.post("/decide", json=item["event"])
                    return item, r

                tasks = [
                    asyncio.create_task(_send(by_seq[seq], idx * 0.05))
                    for idx, seq in enumerate(order)
                ]
                results = await asyncio.gather(*tasks)
                for item, resp in results:
                    _assert_night0_match(item["status"], item["body"], resp)
