from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from app.api.errors import install_error_handlers
from app.api.routes_decide import router as decide_router
from app.api.routes_health import router as health_router
from app.compiler.cache import CompileCache
from app.compiler.gemini_client import GeminiClient
from app.compiler.key_pool import KeyPool
from app.compiler.orchestrator import CompileOrchestrator
from app.config import Settings
from app.repositories.event_log import EventLog
from app.repositories.session_repo import SessionRepo
from app.services.compile_service import CompileService
from app.services.decision_service import DecisionService
from app.services.session_service import SessionService


async def _ttl_purge_loop(sessions: SessionRepo, interval_seconds: float = 60.0) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        sessions.purge_expired()


def create_app(
    settings: Settings | None = None,
    *,
    compiler_client: Any = None,
    run_startup_tasks: bool = True,
) -> FastAPI:
    cfg = settings or Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    sessions = SessionRepo(ttl_minutes=cfg.session_ttl_minutes)
    pool = KeyPool(cfg)
    gemini_client = compiler_client or GeminiClient(cfg, pool)
    cache = CompileCache()
    orchestrator = CompileOrchestrator(cfg, pool, gemini_client, cache=cache)
    compile_service = CompileService(orchestrator)
    event_log = EventLog(cfg.event_log_dir)
    session_service = SessionService(
        sessions=sessions,
        compile_service=compile_service,
        event_log=event_log,
        request_deadline_seconds=cfg.request_deadline_seconds,
    )
    decision_service = DecisionService(
        sessions=sessions,
        session_service=session_service,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        bg_tasks: list[asyncio.Task[Any]] = []
        if run_startup_tasks:
            event_log.start()
            session_service.replay_from_log(None)
            bg_tasks.append(asyncio.create_task(_ttl_purge_loop(sessions)))
            if pool.has_keys() and hasattr(gemini_client, "self_test_keys"):
                bg_tasks.append(asyncio.create_task(gemini_client.self_test_keys()))

        yield

        for t in bg_tasks:
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
        for sess in sessions.all_sessions():
            if sess.reorder is not None:
                sess.reorder.cancel_all_timers()
        if run_startup_tasks:
            await event_log.stop()
        if hasattr(gemini_client, "close"):
            await gemini_client.close()

    app = FastAPI(title="NightWatch", lifespan=lifespan)
    install_error_handlers(app)
    app.state.settings = cfg
    app.state.sessions = sessions
    app.state.pool = pool
    app.state.cache = cache
    app.state.event_log = event_log
    app.state.session_service = session_service
    app.state.decision_service = decision_service

    app.include_router(health_router)
    app.include_router(decide_router)
    return app


app = create_app()
