from __future__ import annotations

import logging
from typing import Any

from app.compiler.orchestrator import CompileOrchestrator
from app.schemas.rules import CompiledRule, Outcome, Ruleset

logger = logging.getLogger(__name__)


class CompilationFailedError(Exception):
    """Raised when a ruleset cannot be compiled at all."""


def serialize_ruleset(ruleset: Ruleset) -> dict[str, Any]:
    return {
        "version": ruleset.version,
        "default_decision": ruleset.default_decision,
        "default_reason": ruleset.default_reason,
        "rules": [
            {
                "id": r.id,
                "priority": r.priority,
                "enabled": r.enabled,
                "when": r.when,
                "then": {
                    "decision": r.then.decision,
                    "reason": r.then.reason,
                    "freeze": r.then.freeze,
                },
                "stop": r.stop,
                "text": r.text,
                "degraded": r.degraded,
            }
            for r in ruleset.rules
        ],
    }


def deserialize_ruleset(data: dict[str, Any]) -> Ruleset:
    return Ruleset(
        version=data["version"],
        default_decision=data["default_decision"],
        default_reason=data["default_reason"],
        rules=[
            CompiledRule(
                id=r["id"],
                priority=r["priority"],
                enabled=r["enabled"],
                when=r["when"],
                then=Outcome(
                    decision=r["then"]["decision"],
                    reason=r["then"]["reason"],
                    freeze=bool(r["then"].get("freeze", False)),
                ),
                stop=bool(r["stop"]),
                text=r.get("text", ""),
                degraded=bool(r.get("degraded", False)),
            )
            for r in data["rules"]
        ],
    )


class CompileService:
    def __init__(self, orchestrator: CompileOrchestrator) -> None:
        self._orchestrator = orchestrator

    async def compile(self, ruleset_raw: dict[str, Any]) -> Ruleset:
        try:
            return await self._orchestrator.compile_ruleset(ruleset_raw)
        except Exception as exc:
            logger.exception("Ruleset compilation crashed: %s", exc)
            raise CompilationFailedError(str(exc)) from exc
