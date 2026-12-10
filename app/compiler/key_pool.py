from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field

from app.config import Settings

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class KeySlot:
    key_name: str
    api_key: str
    model: str
    is_primary: bool
    max_inflight: int
    capacity: float = 12.0
    refill_per_sec: float = 0.2
    tokens: float = 12.0
    last_refill: float = field(default_factory=time.monotonic)
    state: str = "healthy"  # healthy | cooling | dead
    cooldown_until: float = 0.0
    inflight: int = 0

    def refresh(self, now: float) -> None:
        if self.state == "cooling" and now >= self.cooldown_until:
            self.state = "healthy"
        elapsed = max(0.0, now - self.last_refill)
        if elapsed > 0:
            self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_per_sec)
            self.last_refill = now


class KeyPool:
    """Manages (key, model) slots, cooldowns, token buckets, and circuit breaker."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.slots: list[KeySlot] = []
        for key_name, api_key in settings.gemini_keys:
            self.slots.append(
                KeySlot(
                    key_name=key_name,
                    api_key=api_key,
                    model=settings.gemini_model_primary,
                    is_primary=True,
                    max_inflight=settings.key_max_inflight,
                )
            )
            if settings.gemini_model_fallback != settings.gemini_model_primary:
                self.slots.append(
                    KeySlot(
                        key_name=key_name,
                        api_key=api_key,
                        model=settings.gemini_model_fallback,
                        is_primary=False,
                        max_inflight=settings.key_max_inflight,
                    )
                )

        self._breaker_errors: deque[float] = deque()
        self._breaker_open_until: float = 0.0

    def has_keys(self) -> bool:
        return len(self.slots) > 0

    def is_breaker_open(self) -> bool:
        now = time.monotonic()
        return now < self._breaker_open_until

    def acquire_slot(
        self,
        *,
        exclude_key: str | None = None,
        exclude_pair: tuple[str, str] | None = None,
    ) -> KeySlot | None:
        if self.is_breaker_open():
            return None
        now = time.monotonic()
        candidates: list[KeySlot] = []
        for slot in self.slots:
            slot.refresh(now)
            if slot.state != "healthy":
                continue
            if slot.inflight >= slot.max_inflight:
                continue
            if slot.tokens < 1.0:
                continue
            if exclude_pair is not None and (slot.key_name, slot.model) == exclude_pair:
                continue
            if exclude_key is not None and slot.key_name == exclude_key:
                continue
            candidates.append(slot)

        # If exclude_key eliminated everything (e.g. single-key setup), allow same key + different model
        if not candidates and exclude_key is not None:
            return self.acquire_slot(exclude_key=None, exclude_pair=exclude_pair)

        if not candidates:
            return None

        candidates.sort(key=lambda s: (0 if s.is_primary else 1, -s.tokens, s.inflight))
        chosen = candidates[0]
        chosen.tokens -= 1.0
        chosen.inflight += 1
        return chosen

    def release_slot(self, slot: KeySlot) -> None:
        slot.inflight = max(0, slot.inflight - 1)

    def mark_success(self, slot: KeySlot) -> None:
        slot.state = "healthy"

    def mark_rate_limited(self, slot: KeySlot, retry_after_s: float | None = None) -> None:
        delay = (
            retry_after_s
            if retry_after_s is not None and retry_after_s > 0
            else self._settings.key_cooldown_seconds
        )
        slot.state = "cooling"
        slot.cooldown_until = time.monotonic() + delay
        logger.warning(
            "Slot (%s, %s) rate-limited; cooling %.1fs",
            slot.key_name,
            slot.model,
            delay,
        )

    def mark_dead(self, slot: KeySlot, reason: str) -> None:
        slot.state = "dead"
        logger.error(
            "Slot (%s, %s) marked dead (%s)",
            slot.key_name,
            slot.model,
            reason,
        )

    def record_transient_failure(self, slot: KeySlot, reason: str) -> None:
        now = time.monotonic()
        window = self._settings.breaker_window_seconds
        self._breaker_errors.append(now)
        while self._breaker_errors and (now - self._breaker_errors[0]) > window:
            self._breaker_errors.popleft()
        logger.warning(
            "Slot (%s, %s) transient failure (%s); recent_errors=%d",
            slot.key_name,
            slot.model,
            reason,
            len(self._breaker_errors),
        )
        if len(self._breaker_errors) >= self._settings.breaker_failures:
            self._breaker_open_until = now + self._settings.breaker_open_seconds
            logger.error(
                "Gemini circuit breaker OPEN for %.1fs",
                self._settings.breaker_open_seconds,
            )
