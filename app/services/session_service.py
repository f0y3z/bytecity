from __future__ import annotations

import logging
from typing import Any

from app.core.hold_capacity import HoldCapacity
from app.core.ledger import Ledger
from app.core.pipeline import process_history_event, process_money_event
from app.core.reorder import ProcessorFn, ReorderBuffer
from app.core.timeutil import parse_ts
from app.repositories.event_log import EventLog
from app.repositories.session_repo import Session, SessionRepo
from app.schemas.events import MONEY_TYPES
from app.schemas.responses import ack_response
from app.schemas.rules import Ruleset
from app.schemas.validation import canonical_payload_hash
from app.services.compile_service import (
    CompilationFailedError,
    CompileService,
    deserialize_ruleset,
    serialize_ruleset,
)

logger = logging.getLogger(__name__)


class SessionService:
    def __init__(
        self,
        *,
        sessions: SessionRepo,
        compile_service: CompileService,
        event_log: EventLog,
        request_deadline_seconds: float = 6.5,
    ) -> None:
        self._sessions = sessions
        self._compile = compile_service
        self._event_log = event_log
        self._request_deadline_s = request_deadline_seconds

    def create_session(
        self, event: dict[str, Any], processor: ProcessorFn
    ) -> Session:
        cfg = event["config"]
        balances = {
            acc["account_id"]: acc["balance"] for acc in cfg["accounts"]
        }
        default_raw = cfg["rules"]["default"]
        initial_ruleset = Ruleset(
            version=cfg["rules"]["version"],
            default_decision=default_raw["decision"],
            default_reason=default_raw["reason"],
            rules=[],
        )
        session = Session(
            session_id=event["session_id"],
            config=cfg,
            ledger=Ledger(balances=balances),
            hold_capacity=HoldCapacity(capacity_per_hour=cfg["hold_capacity_per_hour"]),
            ruleset=initial_ruleset,
        )
        session.reorder = ReorderBuffer(
            gap_timeout_ms=cfg["gap_timeout_ms"],
            responses=session.responses,
            processor=processor,
            request_deadline_seconds=self._request_deadline_s,
        )
        self._sessions.create(session)
        return session

    async def process_event(
        self, session: Session, event: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        event_type = event["type"]
        payload_hash = canonical_payload_hash(event)
        compiled_serialized: dict[str, Any] | None = None

        if event_type == "SESSION_START":
            try:
                ruleset = await self._compile.compile(event["config"]["rules"])
                session.ruleset = ruleset
                compiled_serialized = serialize_ruleset(ruleset)
                status, body = 200, ack_response()
            except CompilationFailedError:
                status, body = 422, {"error": "COMPILATION_FAILED"}

        elif event_type == "RULES_UPDATE":
            try:
                ruleset = await self._compile.compile(event["rules"])
                session.ruleset = ruleset
                compiled_serialized = serialize_ruleset(ruleset)
                status, body = 200, ack_response()
            except CompilationFailedError:
                status, body = 422, {"error": "COMPILATION_FAILED"}

        elif event_type == "SESSION_END":
            session.mark_ended()
            status, body = 200, ack_response()

        elif event_type in MONEY_TYPES:
            ts = parse_ts(event["ts"])
            body = process_money_event(session, event, ts)
            status = 200

        else:
            body = process_history_event(session, event)
            status = 200

        self._event_log.append(
            session.session_id,
            {
                "event": event,
                "payload_hash": payload_hash,
                "status": status,
                "body": body,
                "compiled_ruleset": compiled_serialized,
            },
        )
        return status, body

    def replay_from_log(self, processor_factory: Any) -> int:
        """Rebuild sessions from persisted JSONL logs without calling Gemini."""
        replayed_sessions = 0
        for records in self._event_log.load_all():
            if not records:
                continue
            session: Session | None = None
            max_seq = 0
            seen_seqs: set[int] = set()

            for rec in records:
                event = rec["event"]
                seq = event["seq"]
                max_seq = max(max_seq, seq)
                seen_seqs.add(seq)
                event_type = event["type"]

                if event_type == "SESSION_START":
                    def _make_proc(sid: str) -> ProcessorFn:
                        async def _proc(ev: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                            sess = self._sessions.get(sid)
                            assert sess is not None
                            return await self.process_event(sess, ev)
                        return _proc

                    session = self.create_session(event, _make_proc(event["session_id"]))
                    if rec.get("compiled_ruleset") is not None:
                        session.ruleset = deserialize_ruleset(rec["compiled_ruleset"])
                elif session is None:
                    continue
                elif event_type == "RULES_UPDATE":
                    if rec.get("compiled_ruleset") is not None:
                        session.ruleset = deserialize_ruleset(rec["compiled_ruleset"])
                elif event_type == "SESSION_END":
                    session.mark_ended()
                elif event_type in MONEY_TYPES:
                    process_money_event(session, event, parse_ts(event["ts"]))
                else:
                    process_history_event(session, event)

                session.responses.store(
                    seq,
                    rec["payload_hash"],
                    rec["status"],
                    rec["body"],
                )

            if session is not None and session.reorder is not None:
                given_up = {s for s in range(1, max_seq + 1) if s not in seen_seqs}
                session.reorder.restore_state(next_seq=max_seq + 1, given_up=given_up)
                replayed_sessions += 1

        if replayed_sessions:
            logger.info("Replayed %d session(s) from event logs", replayed_sessions)
        return replayed_sessions
