"""Payment settlement worker: Redis Streams consumer group with acknowledgement,
pending-message recovery (XAUTOCLAIM), dead-lettering, backlog metrics and a
development-only pause / processing-delay control."""

from __future__ import annotations

import asyncio
import os
import socket
import time
import uuid
from typing import Any

from opentelemetry import propagate
from opentelemetry.instrumentation.utils import suppress_instrumentation
from opentelemetry.trace import SpanKind, Status, StatusCode
from pydantic import BaseModel, Field
from redis.exceptions import ResponseError
from sqlalchemy import update

from ..common import metrics as m
from ..common.config import ServiceSettings
from ..common.db import acquire, timed
from ..common.faults import FaultDefinition
from ..common.models import payments
from ..common.runtime import Runtime, create_service_app

settings = ServiceSettings().model_copy(update={"service_name": "payment-worker"})
SVC = settings.service_name
STREAM = settings.settlement_stream
GROUP = settings.settlement_group
DLQ = f"{STREAM}:dlq"
CONSUMER = f"{socket.gethostname()}-{os.getpid()}"
MAX_DELIVERIES = 5
RECLAIM_IDLE_MS = 30_000


class PausedParams(BaseModel):
    pass


class ProcessingDelayParams(BaseModel):
    delay_ms: int = Field(default=500, ge=0, le=2000)


state: dict[str, Any] = {"consumer_state": "starting", "processed": 0, "last_error": None}


async def startup(rt: Runtime) -> None:
    assert rt.redis is not None
    try:
        with suppress_instrumentation():
            await rt.redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise
    rt.background.append(asyncio.create_task(consume_loop(rt)))
    rt.background.append(asyncio.create_task(backlog_monitor(rt)))


app, runtime = create_service_app(settings, title="Payment Worker", use_db=True, use_redis=True,
                                  on_startup=startup)
runtime.extra_health = lambda: {"consumer": {"state": state["consumer_state"], "consumer_name": CONSUMER,
                                             "processed": state["processed"], "stream": STREAM, "group": GROUP}}
runtime.faults.register(FaultDefinition("paused", "Pauses message consumption (backlog builds up)", PausedParams))
runtime.faults.register(FaultDefinition("processing_delay", "Adds controlled per-message processing delay",
                                        ProcessingDelayParams))


async def process_message(rt: Runtime, message_id: str, fields: dict[str, str]) -> None:
    assert rt.engine is not None and rt.redis is not None
    ctx = propagate.extract(fields)
    started = time.perf_counter()
    with rt.tracer.start_as_current_span(
        "payment.settle", context=ctx, kind=SpanKind.CONSUMER,
        attributes={"messaging.system": "redis", "messaging.destination.name": STREAM,
                    "messaging.message.id": message_id, "messaging.consumer.group.name": GROUP},
    ) as span:
        try:
            delay = rt.faults.get("processing_delay")
            if isinstance(delay, ProcessingDelayParams):
                await asyncio.sleep(delay.delay_ms / 1000)
            payment_id = uuid.UUID(fields["payment_id"])
            async with acquire(rt.engine, SVC) as conn, timed(SVC, "settle_payment"), conn.begin():
                await conn.execute(update(payments).where(payments.c.id == payment_id)
                                   .values(status="settled", settled_at=_now()))
            await rt.redis.xack(STREAM, GROUP, message_id)
        except Exception as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            m.WORKER_PROCESSED.labels(SVC, "failed").inc()
            state["last_error"] = type(exc).__name__
            rt.log.error("message_processing_failed", f"settlement failed: {type(exc).__name__}",
                         stream=STREAM, error_type=type(exc).__name__)
            return  # left pending; reclaimed and retried later
        finally:
            m.WORKER_DURATION.labels(SVC).observe(time.perf_counter() - started)
        m.WORKER_PROCESSED.labels(SVC, "settled").inc()
        state["processed"] += 1
        enqueued_ms = int(fields.get("enqueued_at_ms", "0") or 0)
        delay_s = max(0.0, time.time() - enqueued_ms / 1000) if enqueued_ms else 0.0
        if enqueued_ms:
            m.SETTLEMENT_DELAY.labels(SVC).observe(delay_s)
        span.set_attribute("payment.settlement_delay_ms", round(delay_s * 1000))
        rt.log.info("payment_settled", "payment settled", settlement_delay_ms=round(delay_s * 1000))


def _now() -> Any:
    from datetime import UTC, datetime

    return datetime.now(UTC)


async def _reclaim(rt: Runtime) -> None:
    """Re-deliver messages that stayed pending (consumer crash / failure) and
    dead-letter those that exceeded MAX_DELIVERIES."""
    assert rt.redis is not None
    with suppress_instrumentation():
        pending = await rt.redis.xpending_range(STREAM, GROUP, min="-", max="+", count=50, idle=RECLAIM_IDLE_MS)
    for entry in pending:
        if entry["times_delivered"] >= MAX_DELIVERIES:
            with suppress_instrumentation():
                msgs = await rt.redis.xrange(STREAM, min=entry["message_id"], max=entry["message_id"])
                if msgs:
                    await rt.redis.xadd(DLQ, msgs[0][1], maxlen=1000, approximate=True)
                await rt.redis.xack(STREAM, GROUP, entry["message_id"])
            m.WORKER_PROCESSED.labels(SVC, "dead_lettered").inc()
            rt.log.error("message_dead_lettered", "settlement message exceeded max deliveries",
                         stream=STREAM, deliveries=entry["times_delivered"])
    with suppress_instrumentation():
        result = await rt.redis.xautoclaim(STREAM, GROUP, CONSUMER, min_idle_time=RECLAIM_IDLE_MS, count=20)
    for message_id, fields in result[1]:
        if fields:
            await process_message(rt, message_id, fields)


async def consume_loop(rt: Runtime) -> None:
    assert rt.redis is not None
    last_reclaim = 0.0
    while True:
        paused = rt.faults.get("paused") is not None
        new_state = "paused" if paused else "consuming"
        if new_state != state["consumer_state"]:
            if new_state == "paused":
                rt.log.warning("worker_paused", "settlement consumer paused; messages will accumulate",
                               stream=STREAM, group=GROUP)
            elif state["consumer_state"] == "paused":
                rt.log.info("worker_resumed", "settlement consumer resumed", stream=STREAM, group=GROUP)
            state["consumer_state"] = new_state
        m.WORKER_ACTIVE.labels(SVC).set(0 if paused else 1)
        if paused:
            await asyncio.sleep(0.5)
            continue
        try:
            if time.time() - last_reclaim > 10:
                last_reclaim = time.time()
                await _reclaim(rt)
            with suppress_instrumentation():
                batches = await rt.redis.xreadgroup(GROUP, CONSUMER, {STREAM: ">"}, count=20, block=1000)
            for _stream, messages in batches or []:
                for message_id, fields in messages:
                    await process_message(rt, message_id, fields)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state["last_error"] = type(exc).__name__
            rt.log.error("redis_error", f"consumer loop error: {type(exc).__name__}", stream=STREAM,
                         error_type=type(exc).__name__)
            await asyncio.sleep(2)


async def backlog_monitor(rt: Runtime) -> None:
    """Every 5 s: XLEN, consumer-group pending + lag, age of oldest unprocessed entry."""
    assert rt.redis is not None
    last_warn = 0.0
    while True:
        try:
            with suppress_instrumentation():
                length = await rt.redis.xlen(STREAM)
                groups = await rt.redis.xinfo_groups(STREAM)
                group = next((g for g in groups if g["name"] == GROUP), None)
                pending = int(group["pending"]) if group else 0
                lag = group.get("lag") if group else None
                last_delivered = group["last-delivered-id"] if group else "0-0"
                oldest_ms: int | None = None
                summary = await rt.redis.xpending(STREAM, GROUP)
                if summary and summary.get("pending"):
                    oldest_ms = int(str(summary["min"]).split("-")[0])
                undelivered = await rt.redis.xrange(STREAM, min=f"({last_delivered}", max="+", count=1)
                if undelivered:
                    first_ms = int(undelivered[0][0].split("-")[0])
                    oldest_ms = first_ms if oldest_ms is None else min(oldest_ms, first_ms)
            lag_value = int(lag) if lag is not None else (1 if undelivered else 0)
            age = max(0.0, time.time() - oldest_ms / 1000) if oldest_ms else 0.0
            m.STREAM_LENGTH.labels(SVC, STREAM).set(length)
            m.STREAM_PENDING.labels(SVC, STREAM, GROUP).set(pending)
            m.STREAM_LAG.labels(SVC, STREAM, GROUP).set(lag_value)
            m.STREAM_OLDEST_AGE.labels(SVC, STREAM, GROUP).set(age)
            if age > 30 and time.time() - last_warn > 15:
                last_warn = time.time()
                rt.log.warning("settlement_backlog_growing",
                               f"oldest unprocessed settlement message is {age:.0f}s old",
                               stream=STREAM, lag=lag_value, pending=pending, oldest_age_seconds=round(age))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            rt.log.error("redis_error", f"backlog monitor error: {type(exc).__name__}", stream=STREAM,
                         error_type=type(exc).__name__)
        await asyncio.sleep(5)
