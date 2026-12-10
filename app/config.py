from __future__ import annotations

import os
import re
from dataclasses import dataclass, field


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _load_gemini_keys() -> list[tuple[str, str]]:
    """Collect every non-empty GEMINI_API_KEY_<n> environment variable."""
    pattern = re.compile(r"^GEMINI_API_KEY_(\d+)$")
    found: list[tuple[int, str, str]] = []
    for k, v in os.environ.items():
        m = pattern.match(k)
        if not m:
            continue
        val = v.strip()
        if not val or val.startswith("replace-with-key"):
            continue
        found.append((int(m.group(1)), k, val))
    found.sort(key=lambda item: (item[0], item[1]))
    return [(name, val) for _, name, val in found]


@dataclass(slots=True)
class Settings:
    gemini_keys: list[tuple[str, str]] = field(default_factory=list)
    gemini_model_primary: str = "gemini-3.5-flash-lite"
    gemini_model_fallback: str = "gemini-3-flash-preview"

    gemini_timeout_seconds: float = 4.0
    gemini_hedge_after_seconds: float = 2.0
    compile_deadline_seconds: float = 5.0
    request_deadline_seconds: float = 6.5

    key_cooldown_seconds: float = 30.0
    key_max_inflight: int = 4
    breaker_failures: int = 3
    breaker_window_seconds: float = 30.0
    breaker_open_seconds: float = 60.0

    session_ttl_minutes: int = 30
    event_log_dir: str = "logs"
    log_level: str = "info"

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            gemini_keys=_load_gemini_keys(),
            gemini_model_primary=os.environ.get("GEMINI_MODEL_PRIMARY", "").strip()
            or "gemini-3.5-flash-lite",
            gemini_model_fallback=os.environ.get("GEMINI_MODEL_FALLBACK", "").strip()
            or "gemini-3-flash-preview",
            gemini_timeout_seconds=_env_float("GEMINI_TIMEOUT_SECONDS", 4.0),
            gemini_hedge_after_seconds=_env_float("GEMINI_HEDGE_AFTER_SECONDS", 2.0),
            compile_deadline_seconds=_env_float("COMPILE_DEADLINE_SECONDS", 5.0),
            request_deadline_seconds=_env_float("REQUEST_DEADLINE_SECONDS", 6.5),
            key_cooldown_seconds=_env_float("KEY_COOLDOWN_SECONDS", 30.0),
            key_max_inflight=_env_int("KEY_MAX_INFLIGHT", 4),
            breaker_failures=_env_int("BREAKER_FAILURES", 3),
            breaker_window_seconds=_env_float("BREAKER_WINDOW_SECONDS", 30.0),
            breaker_open_seconds=_env_float("BREAKER_OPEN_SECONDS", 60.0),
            session_ttl_minutes=_env_int("SESSION_TTL_MINUTES", 30),
            event_log_dir=os.environ.get("EVENT_LOG_DIR", "").strip() or "logs",
            log_level=os.environ.get("LOG_LEVEL", "").strip() or "info",
        )
