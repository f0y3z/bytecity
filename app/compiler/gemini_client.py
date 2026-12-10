from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from app.compiler.key_pool import KeyPool, KeySlot
from app.compiler.prompt import SYSTEM_PROMPT, build_batch_prompt
from app.config import Settings

logger = logging.getLogger(__name__)

_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiCallError(Exception):
    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind  # rate_limit | dead | transient | parse


class GeminiClient:
    """Async Gemini REST client using KeyPool."""

    def __init__(self, settings: Settings, pool: KeyPool) -> None:
        self._settings = settings
        self._pool = pool
        self._http = httpx.AsyncClient(timeout=settings.gemini_timeout_seconds)

    async def close(self) -> None:
        await self._http.aclose()

    async def compile_batch(
        self, rules: list[dict[str, Any]], slot: KeySlot
    ) -> list[dict[str, Any]]:
        url = f"{_GEMINI_BASE_URL}/{slot.model}:generateContent"
        gen_cfg: dict[str, Any] = {
            "temperature": 0,
            "responseMimeType": "application/json",
        }
        if "gemini-3" in slot.model:
            gen_cfg["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": build_batch_prompt(rules)}]}],
            "generationConfig": gen_cfg,
        }
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": slot.api_key,
        }

        try:
            resp = await self._http.post(
                url,
                json=body,
                headers=headers,
                timeout=self._settings.gemini_timeout_seconds,
            )
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            self._pool.record_transient_failure(slot, type(exc).__name__)
            raise GeminiCallError("transient", type(exc).__name__) from exc

        if resp.status_code in (401, 403):
            self._pool.mark_dead(slot, f"HTTP {resp.status_code}")
            raise GeminiCallError("dead", f"HTTP {resp.status_code}")

        if resp.status_code == 429:
            lower_body = resp.text.lower()
            if (
                "perday" in lower_body
                or "daily" in lower_body
                or ("quota_limit_value" in lower_body and "0" in lower_body)
            ):
                self._pool.mark_dead(slot, "daily quota 429")
                raise GeminiCallError("dead", "daily quota")
            retry_after: float | None = None
            raw_ra = resp.headers.get("Retry-After")
            if raw_ra:
                try:
                    retry_after = float(raw_ra)
                except ValueError:
                    retry_after = None
            self._pool.mark_rate_limited(slot, retry_after)
            raise GeminiCallError("rate_limit", "HTTP 429")

        if resp.status_code == 404 or (
            resp.status_code == 400
            and ("api_key" in resp.text.lower() or "api key" in resp.text.lower())
        ):
            self._pool.mark_dead(slot, f"HTTP {resp.status_code}")
            raise GeminiCallError("dead", f"HTTP {resp.status_code}")

        if resp.status_code >= 500:
            self._pool.record_transient_failure(slot, f"HTTP {resp.status_code}")
            raise GeminiCallError("transient", f"HTTP {resp.status_code}")

        if resp.status_code >= 400:
            self._pool.record_transient_failure(slot, f"HTTP {resp.status_code}")
            raise GeminiCallError("transient", f"HTTP {resp.status_code}")

        try:
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(text)
        except Exception as exc:
            raise GeminiCallError("parse", str(exc)) from exc

        if isinstance(parsed, dict) and "rules" in parsed and isinstance(parsed["rules"], list):
            parsed = parsed["rules"]
        if not isinstance(parsed, list):
            raise GeminiCallError("parse", "expected JSON array")

        self._pool.mark_success(slot)
        return parsed

    async def self_test_keys(self) -> None:
        """Startup background self-test of each key (never logs key values)."""
        for slot in self._pool.slots:
            url = f"{_GEMINI_BASE_URL}/{slot.model}:generateContent"
            try:
                resp = await self._http.post(
                    url,
                    json={
                        "contents": [{"role": "user", "parts": [{"text": "Reply with []"}]}],
                        "generationConfig": {"temperature": 0, "maxOutputTokens": 8},
                    },
                    headers={"Content-Type": "application/json", "x-goog-api-key": slot.api_key},
                    timeout=3.0,
                )
                if resp.status_code in (401, 403, 404) or (
                    resp.status_code == 400
                    and ("api_key" in resp.text.lower() or "api key" in resp.text.lower())
                ):
                    self._pool.mark_dead(slot, f"self-test HTTP {resp.status_code}")
                elif resp.status_code == 429:
                    self._pool.mark_rate_limited(slot)
                elif resp.status_code == 200:
                    logger.info("Key self-test OK: %s (%s)", slot.key_name, slot.model)
                else:
                    logger.warning(
                        "Key self-test status %d for %s (%s)",
                        resp.status_code,
                        slot.key_name,
                        slot.model,
                    )
            except Exception as exc:
                logger.warning(
                    "Key self-test error for %s (%s): %s",
                    slot.key_name,
                    slot.model,
                    type(exc).__name__,
                )
