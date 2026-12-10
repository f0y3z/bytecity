from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class HoldCapacity:
    capacity_per_hour: int
    used: dict[str, int] = field(default_factory=dict)

    def has_capacity(self, hour_key: str) -> bool:
        return self.used.get(hour_key, 0) < self.capacity_per_hour

    def consume(self, hour_key: str) -> None:
        self.used[hour_key] = self.used.get(hour_key, 0) + 1
