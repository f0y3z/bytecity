from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class StoredResponse:
    payload_hash: str
    status: int
    body: dict[str, Any]


@dataclass(slots=True)
class ResponseRepo:
    responses: dict[int, StoredResponse] = field(default_factory=dict)

    def get(self, seq: int) -> StoredResponse | None:
        return self.responses.get(seq)

    def store(self, seq: int, payload_hash: str, status: int, body: dict[str, Any]) -> None:
        self.responses[seq] = StoredResponse(
            payload_hash=payload_hash,
            status=status,
            body=body,
        )
