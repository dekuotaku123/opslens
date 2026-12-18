"""Async SQLAlchemy engine with instrumented connection acquisition."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
from sqlalchemy import exc as sa_exc
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from . import metrics as m
from .config import ServiceSettings


class PoolTimeoutError(RuntimeError):
    """No pooled database connection became available within the pool timeout."""


def create_engine(settings: ServiceSettings) -> AsyncEngine:
    engine = create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        pool_pre_ping=True,
        pool_recycle=1800,
    )
    pool = engine.sync_engine.pool
    svc = settings.service_name
    m.DB_POOL_SIZE.labels(svc).set(settings.db_pool_size)
    m.DB_POOL_CAPACITY.labels(svc).set(settings.db_pool_size + settings.db_max_overflow)
    m.DB_POOL_CHECKED_OUT.labels(svc).set_function(lambda: pool.checkedout())  # type: ignore[attr-defined]
    m.DB_POOL_CHECKED_IN.labels(svc).set_function(lambda: pool.checkedin())  # type: ignore[attr-defined]
    m.DB_POOL_OVERFLOW.labels(svc).set_function(lambda: max(pool.overflow(), 0))  # type: ignore[attr-defined]
    return engine


@asynccontextmanager
async def acquire(engine: AsyncEngine, service: str) -> AsyncIterator[AsyncConnection]:
    """Check out a connection, recording wait time as a metric and a span."""
    tracer = trace.get_tracer(service)
    conn = engine.connect()
    started = time.perf_counter()
    with tracer.start_as_current_span("db.connection.acquire", attributes={"db.system": "postgresql"}) as span:
        try:
            await conn.start()
        except sa_exc.TimeoutError as exc:
            m.DB_POOL_TIMEOUTS.labels(service).inc()
            span.set_status(Status(StatusCode.ERROR, "pool acquisition timeout"))
            raise PoolTimeoutError(str(exc).splitlines()[0]) from exc
        finally:
            waited = time.perf_counter() - started
            m.DB_POOL_ACQUIRE.labels(service).observe(waited)
            span.set_attribute("db.pool.wait_ms", round(waited * 1000, 2))
    try:
        yield conn
    finally:
        await conn.close()


@asynccontextmanager
async def timed(service: str, operation: str) -> AsyncIterator[None]:
    started = time.perf_counter()
    try:
        yield
    finally:
        m.DB_OPERATION.labels(service, operation).observe(time.perf_counter() - started)
