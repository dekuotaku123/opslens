"""Shared FastAPI application factory for the synthetic services."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx
import psutil
import redis.asyncio as aioredis
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from opentelemetry import trace
from opentelemetry.instrumentation.utils import suppress_instrumentation
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from . import metrics as m
from .config import ServiceSettings
from .db import PoolTimeoutError, create_engine
from .faults import FaultManager, build_admin_router
from .logs import EventLogger, request_id_var
from .telemetry import Telemetry

_RID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
HealthCheck = Callable[[], Awaitable[dict[str, Any]]]


@dataclass
class Runtime:
    settings: ServiceSettings
    telemetry: Telemetry
    log: EventLogger
    faults: FaultManager
    engine: AsyncEngine | None = None
    redis: aioredis.Redis | None = None
    http: httpx.AsyncClient | None = None
    checks: dict[str, HealthCheck] = field(default_factory=dict)
    extra_health: Callable[[], dict[str, Any]] | None = None
    version_getter: Callable[[], str] = lambda: "0.0.0"
    background: list[asyncio.Task[Any]] = field(default_factory=list)

    @property
    def tracer(self) -> trace.Tracer:
        return self.telemetry.tracer


class RequestIdMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = dict(scope.get("headers") or []).get(b"x-request-id", b"").decode("latin-1")
        rid = incoming if _RID.match(incoming) else uuid.uuid4().hex
        token = request_id_var.set(rid)

        async def send_wrapper(message: Any) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append((b"x-request-id", rid.encode()))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            request_id_var.reset(token)


async def _inject_request_id(request: httpx.Request) -> None:
    rid = request_id_var.get()
    if rid:
        request.headers["X-Request-ID"] = rid


def create_service_app(
    settings: ServiceSettings,
    *,
    title: str,
    use_db: bool = True,
    use_redis: bool = False,
    use_http: bool = False,
    version_getter: Callable[[], str] | None = None,
    on_startup: Callable[[Runtime], Awaitable[None]] | None = None,
    on_shutdown: Callable[[Runtime], Awaitable[None]] | None = None,
) -> tuple[FastAPI, Runtime]:
    telemetry = Telemetry(settings)
    getter = version_getter or (lambda: settings.version)
    log = EventLogger(settings.service_name, getter, telemetry.otel_logger, settings.log_level)
    runtime = Runtime(
        settings=settings,
        telemetry=telemetry,
        log=log,
        faults=FaultManager(settings, log),
        version_getter=getter,
    )
    svc = settings.service_name
    if use_db:
        runtime.engine = create_engine(settings)

        async def db_check() -> dict[str, Any]:
            assert runtime.engine is not None
            with suppress_instrumentation():
                async with runtime.engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
            return {"status": "ok"}

        runtime.checks["postgres"] = db_check
    if use_redis:
        runtime.redis = aioredis.Redis.from_url(
            settings.redis_url, decode_responses=True, socket_timeout=5, socket_connect_timeout=3
        )

        async def redis_check() -> dict[str, Any]:
            assert runtime.redis is not None
            with suppress_instrumentation():
                await runtime.redis.ping()
            return {"status": "ok"}

        runtime.checks["redis"] = redis_check

    proc = psutil.Process()
    m.PROCESS_RSS.labels(svc).set_function(lambda: proc.memory_info().rss)

    async def resource_monitor() -> None:
        last_warn = 0.0
        proc.cpu_percent(interval=None)
        current_version = None
        while True:
            m.PROCESS_CPU.labels(svc).set(proc.cpu_percent(interval=None))
            version = getter()
            if version != current_version:
                if current_version is not None:
                    m.BUILD_INFO.remove(svc, current_version)
                m.BUILD_INFO.labels(svc, version).set(1)
                current_version = version
            rss_mb = proc.memory_info().rss / (1024 * 1024)
            if rss_mb > settings.memory_warn_threshold_mb and time.time() - last_warn > 15:
                last_warn = time.time()
                log.warning(
                    "memory_high_watermark",
                    f"resident memory {rss_mb:.0f} MB exceeds {settings.memory_warn_threshold_mb} MB threshold",
                    rss_mb=round(rss_mb, 1),
                    threshold_mb=settings.memory_warn_threshold_mb,
                )
            await asyncio.sleep(5)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if use_http:
            runtime.http = httpx.AsyncClient(
                timeout=httpx.Timeout(settings.http_timeout_seconds, connect=2.0),
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
                event_hooks={"request": [_inject_request_id]},
            )
        runtime.faults.start()
        runtime.background.append(asyncio.create_task(resource_monitor()))
        if on_startup:
            await on_startup(runtime)
        log.info("service_started", f"{svc} started", faults_enabled=settings.faults_allowed)
        try:
            yield
        finally:
            log.info("service_stopping", f"{svc} stopping")
            if on_shutdown:
                await on_shutdown(runtime)
            for task in runtime.background:
                task.cancel()
            await runtime.faults.stop()
            if runtime.http:
                await runtime.http.aclose()
            if runtime.redis:
                await runtime.redis.aclose()
            if runtime.engine:
                await runtime.engine.dispose()
            telemetry.shutdown()

    # FastAPI >=0.16x ships native OTel; disable it explicitly - the contrib
    # instrumentation below (with excluded URLs and hooks) is the single source of spans.
    app = FastAPI(title=title, version=settings.version, lifespan=lifespan,
                  telemetry={"tracing": False, "metrics": False, "logs": False})
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(MetricsMiddleware_factory(svc))  # type: ignore[arg-type]
    telemetry.instrument(app, engine=runtime.engine, redis=use_redis, version_getter=getter)

    @app.exception_handler(PoolTimeoutError)
    async def pool_timeout_handler(request: Request, exc: PoolTimeoutError) -> JSONResponse:
        span = trace.get_current_span()
        span.record_exception(exc)
        log.error(
            "db_pool_timeout",
            "timed out waiting for a database connection from the pool",
            route=request.url.path,
            pool_timeout_seconds=settings.db_pool_timeout_seconds,
        )
        return JSONResponse(status_code=503, content={"error": "db_pool_timeout", "request_id": request_id_var.get()})

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        trace.get_current_span().record_exception(exc)
        log.error(
            "request_failed",
            f"unhandled {type(exc).__name__} -> HTTP 500",
            route=request.url.path,
            error_type=type(exc).__name__,
        )
        return JSONResponse(status_code=500, content={"error": "internal_error", "request_id": request_id_var.get()})

    @app.get("/metrics", include_in_schema=False)
    async def metrics_endpoint() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/health")
    async def health() -> JSONResponse:
        async def run(name: str, check: HealthCheck) -> tuple[str, dict[str, Any]]:
            started = time.perf_counter()
            try:
                result = await asyncio.wait_for(check(), timeout=2.0)
            except Exception as exc:  # health checks report, never raise
                result = {"status": "down", "error": f"{type(exc).__name__}: {str(exc)[:160]}"}
            result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
            return name, result

        results = dict(await asyncio.gather(*(run(n, c) for n, c in runtime.checks.items())))
        statuses = {r["status"] for r in results.values()}
        overall = "ok" if statuses <= {"ok"} else ("down" if "down" in statuses else "degraded")
        body: dict[str, Any] = {
            "service": svc,
            "version": getter(),
            "status": overall,
            "checks": results,
        }
        if runtime.extra_health:
            body.update(runtime.extra_health())
        return JSONResponse(status_code=200 if overall != "down" else 503, content=body)

    if settings.faults_allowed:
        app.include_router(build_admin_router(runtime.faults, settings))
    return app, runtime


def MetricsMiddleware_factory(service: str) -> Any:  # returns a middleware class bound to the service
    class _Bound(m.MetricsMiddleware):
        def __init__(self, app: Any) -> None:
            super().__init__(app, service, ("/metrics", "/health", "/admin", "/docs", "/openapi.json"))

    return _Bound


async def downstream_health(runtime: Runtime, base_url: str) -> dict[str, Any]:
    assert runtime.http is not None
    with suppress_instrumentation():
        resp = await runtime.http.get(f"{base_url.rstrip('/')}/health", timeout=1.5)
    status = resp.json().get("status", "unknown") if resp.status_code < 500 else "down"
    return {"status": "ok" if status == "ok" else ("down" if status == "down" else "degraded")}
