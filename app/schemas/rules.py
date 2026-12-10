from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class Outcome:
    decision: str
    reason: str
    freeze: bool = False


@dataclass(slots=True)
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    then: Outcome
    stop: bool
    text: str = ""
    degraded: bool = False


@dataclass(slots=True)
class Ruleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list[CompiledRule] = field(default_factory=list)
