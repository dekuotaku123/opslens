"""OpsLens backend entrypoint: uvicorn app.main:app"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx
import redis.asyncio as aioredis
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.agents.runner import InvestigationService
from app.api.routes import router
from app.core.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.database.session import Database
from app.diagnostics.registry import ToolRegistry
from app.diagnostics.tools import build_registry
from app.observability.logging import configure_logging
from app.services.platform import PlatformService
from app.services.scenarios import ScenarioManager

log = logging.getLogger("opslens")


@dataclass
class Container:
    settings: Settings
    db: Database
    http: httpx.AsyncClient
    cache: aioredis.Redis
    registry: ToolRegistry
    investigations: InvestigationService
    scenarios: ScenarioManager
    platform: PlatformService


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(settings)
        http = httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=3.0),
                                 limits=httpx.Limits(max_connections=64, max_keepalive_connections=16))
        cache = aioredis.Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=3)
        registry = build_registry(settings.agent_tool_timeout_seconds)
        investigations = InvestigationService(settings, db, http, registry)
        container = Container(settings, db, http, cache, registry, investigations,
                              ScenarioManager(settings, db, http, investigations),
                              PlatformService(settings, db, http, cache))
        app.state.container = container
        try:
            recovered = await investigations.recover_interrupted()
            if recovered:
                log.warning("marked %d interrupted investigation(s) as failed", recovered)
        except Exception:
            log.exception("could not recover interrupted investigations (is PostgreSQL up and migrated?)")
        log.info("OpsLens backend started (agent_mode=%s, model=%s, faults=%s)", settings.agent_mode.value,
                 settings.ollama_model, settings.faults_allowed)
        try:
            yield
        finally:
            await container.scenarios.shutdown()
            await investigations.shutdown()
            await http.aclose()
            await cache.aclose()
            await db.dispose()

    app = FastAPI(title="OpsLens API", version="0.1.0", lifespan=lifespan,
                  description="Agentic production incident investigation (local LLM via Ollama). Read-only.",
                  telemetry={"tracing": False, "metrics": False, "logs": False})
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origin_list, allow_methods=["GET", "POST"],
                       allow_headers=["Content-Type"], allow_credentials=False)
    install_error_handlers(app)
    app.include_router(router)
    return app


app = create_app()
