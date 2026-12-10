from __future__ import annotations

from typing import Any

from app.api.errors import ApiError
from app.repositories.session_repo import SessionRepo
from app.schemas.events import MONEY_TYPES
from app.schemas.validation import (
    canonical_payload_hash,
    parse_raw_json,
    validate_event,
)
from app.services.session_service import SessionService


class DecisionService:
    """Entrypoint: parse -> validate -> session/account -> idempotency -> reorder -> process."""

    def __init__(
        self,
        *,
        sessions: SessionRepo,
        session_service: SessionService,
    ) -> None:
        self._sessions = sessions
        self._session_service = session_service

    async def handle_raw_body(self, raw_body: bytes) -> tuple[int, dict[str, Any]]:
        # Step 1: Parse raw JSON
        event = parse_raw_json(raw_body)

        # Steps 2-4: Validate event schema and field types
        event_type = validate_event(event)
        payload_hash = canonical_payload_hash(event)
        session_id: str = event["session_id"]
        seq: int = event["seq"]

        # Step 5: Session lookup / creation
        session = self._sessions.get(session_id)
        if event_type == "SESSION_START":
            if session is None:
                async def _proc(ev: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                    return await self._session_service.process_event(session_obj, ev)

                session_obj = self._session_service.create_session(event, _proc)
                session = session_obj
        else:
            if session is None:
                raise ApiError(400, "UNKNOWN_SESSION")

        # Step 6: Account validation for money events
        if event_type in MONEY_TYPES:
            if not session.ledger.has_account(event["account_id"]):
                raise ApiError(400, "UNKNOWN_ACCOUNT")
            if event_type == "TRANSFER" and event.get("rail") == "INTERNAL":
                cp_acct = event["counterparty"]["account_id"]
                if not session.ledger.has_account(cp_acct):
                    raise ApiError(400, "UNKNOWN_ACCOUNT")

        # Step 7: Idempotency + reorder + sequential execution
        assert session.reorder is not None
        return await session.reorder.submit(seq, payload_hash, event)
