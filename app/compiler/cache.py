from __future__ import annotations

import logging
from typing import Any

from app.schemas.rules import CompiledRule, Outcome

logger = logging.getLogger(__name__)


class CompileCache:
    """In-memory SHA-256 text cache for compiled rule templates."""

    def __init__(self) -> None:
        self._cache: dict[str, dict[str, Any]] = {}

    def get(self, text_hash: str) -> dict[str, Any] | None:
        return self._cache.get(text_hash)

    def put(self, text_hash: str, template: dict[str, Any]) -> None:
        self._cache[text_hash] = template


def instantiate_rule(
    rule_meta: dict[str, Any], template: dict[str, Any], *, degraded: bool = False
) -> CompiledRule:
    then_raw = template["then"]
    return CompiledRule(
        id=rule_meta["id"],
        priority=rule_meta["priority"],
        enabled=rule_meta["enabled"],
        when=template["when"],
        then=Outcome(
            decision=then_raw["decision"],
            reason=then_raw["reason"],
            freeze=bool(then_raw.get("freeze", False)),
        ),
        stop=bool(template["stop"]),
        text=rule_meta["text"],
        degraded=degraded,
    )


def degraded_rule(rule_meta: dict[str, Any]) -> CompiledRule:
    """Never-matching fallback rule used only when all compilation fails."""
    logger.error("Using degraded never-matching rule for id=%s", rule_meta.get("id"))
    return CompiledRule(
        id=rule_meta["id"],
        priority=rule_meta["priority"],
        enabled=rule_meta["enabled"],
        when={"any": []},
        then=Outcome(decision="APPROVE", reason="NONE", freeze=False),
        stop=False,
        text=rule_meta["text"],
        degraded=True,
    )
