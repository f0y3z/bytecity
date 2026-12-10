from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from typing import Any, Protocol

from app.compiler.cache import CompileCache, degraded_rule, instantiate_rule
from app.compiler.gemini_client import GeminiCallError
from app.compiler.key_pool import KeyPool, KeySlot
from app.compiler.local_parser import parse_rule_text
from app.compiler.verifier import verify_compiled_rule
from app.config import Settings
from app.schemas.rules import CompiledRule, Outcome, Ruleset

logger = logging.getLogger(__name__)


class BatchCompilerClient(Protocol):
    async def compile_batch(
        self, rules: list[dict[str, Any]], slot: KeySlot
    ) -> list[dict[str, Any]]: ...


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CompileOrchestrator:
    """Cache -> local_parser -> hedged Gemini batch -> verify -> fallback."""

    def __init__(
        self,
        settings: Settings,
        pool: KeyPool,
        client: BatchCompilerClient,
        cache: CompileCache | None = None,
    ) -> None:
        self._settings = settings
        self._pool = pool
        self._client = client
        self._cache = cache or CompileCache()
        self._inflight: dict[str, asyncio.Future[dict[str, Any] | None]] = {}

    async def compile_ruleset(self, ruleset_raw: dict[str, Any]) -> Ruleset:
        version = ruleset_raw["version"]
        default_raw = ruleset_raw["default"]
        raw_rules: list[dict[str, Any]] = ruleset_raw["rules"]

        compiled_by_idx: dict[int, CompiledRule] = {}
        need_llm: list[tuple[int, dict[str, Any], str]] = []
        waiting_futures: list[tuple[int, dict[str, Any], asyncio.Future[dict[str, Any] | None]]] = []

        # Step 1: Cache, disabled skip, and deterministic local_parser
        for idx, r_meta in enumerate(raw_rules):
            if not r_meta["enabled"]:
                compiled_by_idx[idx] = CompiledRule(
                    id=r_meta["id"],
                    priority=r_meta["priority"],
                    enabled=False,
                    when={"any": []},
                    then=Outcome(decision="APPROVE", reason="NONE", freeze=False),
                    stop=False,
                    text=r_meta["text"],
                )
                continue

            h = _text_hash(r_meta["text"])
            cached = self._cache.get(h)
            if cached is not None:
                compiled_by_idx[idx] = instantiate_rule(r_meta, cached)
                continue

            parsed = parse_rule_text(r_meta["text"])
            if parsed is not None:
                self._cache.put(h, parsed)
                compiled_by_idx[idx] = instantiate_rule(r_meta, parsed)
                continue

            if h in self._inflight:
                waiting_futures.append((idx, r_meta, self._inflight[h]))
                continue

            fut: asyncio.Future[dict[str, Any] | None] = (
                asyncio.get_running_loop().create_future()
            )
            self._inflight[h] = fut
            need_llm.append((idx, r_meta, h))

        # Step 2: Hedged batch Gemini call for uncached rules
        if need_llm:
            try:
                llm_results = await self._compile_with_hedging(
                    [r for _, r, _ in need_llm]
                )
            except Exception as exc:
                logger.warning("LLM batch failed: %s", exc)
                llm_results = {}

            for idx, r_meta, h in need_llm:
                template = llm_results.get(r_meta["id"])
                if template is not None:
                    self._cache.put(h, template)
                    compiled_by_idx[idx] = instantiate_rule(r_meta, template)
                else:
                    compiled_by_idx[idx] = degraded_rule(r_meta)

                fut = self._inflight.pop(h, None)
                if fut is not None and not fut.done():
                    fut.set_result(template)

        # Step 3: Resolve any in-flight dedup waiters
        for idx, r_meta, fut in waiting_futures:
            try:
                template = await asyncio.wait_for(
                    asyncio.shield(fut),
                    timeout=self._settings.compile_deadline_seconds,
                )
            except Exception:
                template = None
            if template is not None:
                compiled_by_idx[idx] = instantiate_rule(r_meta, template)
            else:
                compiled_by_idx[idx] = degraded_rule(r_meta)

        ordered = [compiled_by_idx[i] for i in range(len(raw_rules))]
        return Ruleset(
            version=version,
            default_decision=default_raw["decision"],
            default_reason=default_raw["reason"],
            rules=ordered,
        )

    async def _run_attempt(
        self, rules: list[dict[str, Any]], slot: KeySlot
    ) -> dict[str, dict[str, Any]]:
        try:
            raw_list = await self._client.compile_batch(rules, slot)
        finally:
            self._pool.release_slot(slot)

        by_id_input = {r["id"]: r["text"] for r in rules}
        verified: dict[str, dict[str, Any]] = {}
        for idx, item in enumerate(raw_list):
            if not isinstance(item, dict):
                continue
            rid = item.get("id")
            if rid not in by_id_input and idx < len(rules):
                rid = rules[idx]["id"]
            if rid not in by_id_input:
                continue
            text = by_id_input[rid]
            ok, reason = verify_compiled_rule(text, item)
            if ok:
                verified[rid] = {
                    "when": item["when"],
                    "then": item["then"],
                    "stop": item["stop"],
                }
            else:
                logger.warning("Verifier rejected rule %s: %s", rid, reason)
        return verified

    async def _compile_with_hedging(
        self, rules: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        if not self._pool.has_keys() or self._pool.is_breaker_open():
            return {}

        deadline = time.monotonic() + self._settings.compile_deadline_seconds
        slot1 = self._pool.acquire_slot()
        if slot1 is None:
            return {}

        merged: dict[str, dict[str, Any]] = {}
        target_ids = {r["id"] for r in rules}
        t1 = asyncio.create_task(self._run_attempt(rules, slot1))
        tasks: set[asyncio.Task[dict[str, dict[str, Any]]]] = {t1}
        hedged = False
        hedge_at = time.monotonic() + self._settings.gemini_hedge_after_seconds

        while tasks:
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                break

            wait_timeout = remaining
            if not hedged:
                wait_timeout = min(remaining, max(0.0, hedge_at - now))

            done, pending = await asyncio.wait(
                tasks, timeout=wait_timeout, return_when=asyncio.FIRST_COMPLETED
            )
            tasks = set(pending)

            for t in done:
                try:
                    res = t.result()
                    for k, v in res.items():
                        merged.setdefault(k, v)
                except GeminiCallError as exc:
                    logger.warning("Gemini attempt failed: %s", exc)
                except Exception as exc:
                    logger.warning("Unexpected Gemini attempt error: %s", exc)

            if target_ids <= merged.keys():
                break

            # Start hedge if timer expired or first task failed/partial
            if not hedged and time.monotonic() < deadline:
                hedged = True
                remaining_rules = [r for r in rules if r["id"] not in merged]
                slot2 = self._pool.acquire_slot(
                    exclude_key=slot1.key_name,
                    exclude_pair=(slot1.key_name, slot1.model),
                )
                if slot2 is not None and remaining_rules:
                    tasks.add(asyncio.create_task(self._run_attempt(remaining_rules, slot2)))
            elif not tasks:
                break

        for t in tasks:
            t.cancel()
        return merged
