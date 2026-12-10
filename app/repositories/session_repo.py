from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.core.hold_capacity import HoldCapacity
from app.core.ledger import Ledger
from app.repositories.history_repo import HistoryRepo
from app.repositories.response_repo import ResponseRepo
from app.schemas.rules import Ruleset

if TYPE_CHECKING:
    from app.core.reorder import ReorderBuffer


@dataclass(slots=True)
class Session:
    session_id: str
    config: dict[str, Any]
    ledger: Ledger
    hold_capacity: HoldCapacity
    ruleset: Ruleset
    history: HistoryRepo = field(default_factory=HistoryRepo)
    responses: ResponseRepo = field(default_factory=ResponseRepo)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    reorder: ReorderBuffer | None = None
    ended: bool = False
    ended_at: float | None = None

    def mark_ended(self) -> None:
        self.ended = True
        self.ended_at = time.monotonic()


class SessionRepo:
    def __init__(self, ttl_minutes: int = 30) -> None:
        self._sessions: dict[str, Session] = {}
        self._ttl_seconds = ttl_minutes * 60.0

    def get(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    def create(self, session: Session) -> None:
        self._sessions[session.session_id] = session

    def all_sessions(self) -> list[Session]:
        return list(self._sessions.values())

    def purge_expired(self) -> int:
        now = time.monotonic()
        expired = [
            sid
            for sid, sess in self._sessions.items()
            if sess.ended
            and sess.ended_at is not None
            and (now - sess.ended_at) >= self._ttl_seconds
        ]
        for sid in expired:
            del self._sessions[sid]
        return len(expired)
