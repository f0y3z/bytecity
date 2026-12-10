from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class EventLog:
    """Append-only JSONL log per session with non-blocking async queue writer."""

    def __init__(self, log_dir: str) -> None:
        self._dir = Path(log_dir)
        self._queue: asyncio.Queue[tuple[str, dict[str, Any]]] | None = None
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning("Could not create log dir %s: %s", self._dir, exc)
            return
        self._queue = asyncio.Queue()
        self._task = asyncio.create_task(self._writer_loop())

    async def stop(self) -> None:
        if self._task is not None and self._queue is not None:
            await self._queue.join()
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def append(self, session_id: str, record: dict[str, Any]) -> None:
        if self._queue is not None:
            self._queue.put_nowait((session_id, record))

    async def _writer_loop(self) -> None:
        assert self._queue is not None
        while True:
            session_id, record = await self._queue.get()
            try:
                safe_name = "".join(
                    c if c.isalnum() or c in "-_." else "_" for c in session_id
                )
                path = self._dir / f"{safe_name}.jsonl"
                line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
                await asyncio.to_thread(self._write_line, path, line)
            except Exception as exc:
                logger.warning("Event log write failed for %s: %s", session_id, exc)
            finally:
                self._queue.task_done()

    @staticmethod
    def _write_line(path: Path, line: str) -> None:
        with path.open("a", encoding="utf-8") as f:
            f.write(line)

    def load_all(self) -> list[list[dict[str, Any]]]:
        """Read all JSONL session files on startup for crash recovery."""
        if not self._dir.exists():
            return []
        sessions: list[list[dict[str, Any]]] = []
        for path in sorted(self._dir.glob("*.jsonl")):
            records: list[dict[str, Any]] = []
            try:
                with path.open("r", encoding="utf-8") as f:
                    for raw_line in f:
                        line = raw_line.strip()
                        if not line:
                            continue
                        records.append(json.loads(line))
            except Exception as exc:
                logger.warning("Failed reading log %s: %s", path, exc)
            if records:
                sessions.append(records)
        return sessions
