from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from app.api.errors import ApiError
from app.repositories.response_repo import ResponseRepo

ProcessorFn = Callable[[dict[str, Any]], Awaitable[tuple[int, dict[str, Any]]]]


class ReorderBuffer:
    """Per-session reorder buffer, gap timeout manager, and idempotency coordinator."""

    def __init__(
        self,
        *,
        gap_timeout_ms: int,
        responses: ResponseRepo,
        processor: ProcessorFn,
        request_deadline_seconds: float = 6.5,
    ) -> None:
        self._gap_timeout_s = max(0.0, gap_timeout_ms / 1000.0)
        self._responses = responses
        self._processor = processor
        self._request_deadline_s = request_deadline_seconds

        self.next_seq: int = 1
        self.given_up: set[int] = set()
        self._buffered: dict[int, dict[str, Any]] = {}
        self._inflight: dict[int, tuple[str, asyncio.Future[tuple[int, dict[str, Any]]]]] = {}
        self._timers: dict[int, asyncio.TimerHandle] = {}

        self._state_lock = asyncio.Lock()
        self._process_lock = asyncio.Lock()
        self._drain_running = False

    def restore_state(self, next_seq: int, given_up: set[int] | None = None) -> None:
        """Restore sequence cursor during crash recovery."""
        self.next_seq = next_seq
        if given_up:
            self.given_up = set(given_up)

    async def submit(
        self, seq: int, payload_hash: str, event: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[tuple[int, dict[str, Any]]] | None = None
        should_drain = False

        async with self._state_lock:
            stored = self._responses.get(seq)
            if stored is not None:
                if stored.payload_hash == payload_hash:
                    return stored.status, stored.body
                raise ApiError(409, "PAYLOAD_MISMATCH")

            if seq in self.given_up or seq < self.next_seq:
                raise ApiError(409, "STALE_SEQ")

            existing = self._inflight.get(seq)
            if existing is not None:
                existing_hash, fut = existing
                if existing_hash != payload_hash:
                    raise ApiError(409, "PAYLOAD_MISMATCH")
            else:
                fut = loop.create_future()
                self._inflight[seq] = (payload_hash, fut)
                self._buffered[seq] = event

                timer = self._timers.pop(seq, None)
                if timer is not None:
                    timer.cancel()

                if seq > self.next_seq:
                    self._start_gap_timers(seq, loop)
                else:
                    should_drain = not self._drain_running
                    if should_drain:
                        self._drain_running = True

        if should_drain:
            asyncio.create_task(self._drain_loop())

        assert fut is not None
        return await asyncio.wait_for(asyncio.shield(fut), timeout=self._request_deadline_s)

    def _start_gap_timers(self, arrived_seq: int, loop: asyncio.AbstractEventLoop) -> None:
        for missing in range(self.next_seq, arrived_seq):
            if (
                missing in self._buffered
                or missing in self._inflight
                or missing in self.given_up
                or self._responses.get(missing) is not None
                or missing in self._timers
            ):
                continue
            handle = loop.call_later(
                self._gap_timeout_s,
                self._schedule_gap_timeout,
                missing,
            )
            self._timers[missing] = handle

    def _schedule_gap_timeout(self, missing_seq: int) -> None:
        asyncio.create_task(self._on_gap_timeout(missing_seq))

    async def _on_gap_timeout(self, missing_seq: int) -> None:
        should_drain = False
        async with self._state_lock:
            self._timers.pop(missing_seq, None)
            if (
                missing_seq in self._buffered
                or missing_seq in self._inflight
                or self._responses.get(missing_seq) is not None
                or missing_seq < self.next_seq
            ):
                return
            self.given_up.add(missing_seq)
            while self.next_seq in self.given_up:
                self.next_seq += 1
            if self.next_seq in self._buffered and not self._drain_running:
                self._drain_running = True
                should_drain = True

        if should_drain:
            await self._drain_loop()

    async def _drain_loop(self) -> None:
        async with self._process_lock:
            while True:
                async with self._state_lock:
                    while self.next_seq in self.given_up:
                        self.next_seq += 1
                    cur_seq = self.next_seq
                    event = self._buffered.pop(cur_seq, None)
                    if event is None:
                        self._drain_running = False
                        return
                    timer = self._timers.pop(cur_seq, None)
                    if timer is not None:
                        timer.cancel()

                try:
                    status, body = await self._processor(event)
                except Exception as exc:
                    async with self._state_lock:
                        inflight_entry = self._inflight.pop(cur_seq, None)
                        self.next_seq += 1
                        while self.next_seq in self.given_up:
                            self.next_seq += 1
                        if inflight_entry is not None and not inflight_entry[1].done():
                            inflight_entry[1].set_exception(exc)
                    continue

                async with self._state_lock:
                    inflight_entry = self._inflight.pop(cur_seq, None)
                    payload_hash = inflight_entry[0] if inflight_entry is not None else ""
                    self._responses.store(cur_seq, payload_hash, status, body)
                    self.next_seq += 1
                    while self.next_seq in self.given_up:
                        self.next_seq += 1
                    if inflight_entry is not None and not inflight_entry[1].done():
                        inflight_entry[1].set_result((status, body))

    def cancel_all_timers(self) -> None:
        for handle in self._timers.values():
            handle.cancel()
        self._timers.clear()
