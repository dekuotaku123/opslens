"""Payment Service: authorises payments, persists them and enqueues settlement
messages on a Redis Stream (with W3C trace context in the message fields)."""

from __future__ import annotations

import asyncio
import random
import time
import uuid
from typing import Any

from fastapi import Header, HTTPException
from fastapi.responses import JSONResponse
from opentelemetry import propagate
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import insert, select, text

from ..common import metrics as m
from ..common.config import ServiceSettings
from ..common.db import acquire, timed
from ..common.faults import FaultDefinition
from ..common.models import create_table, payments
from ..common.runtime import Runtime, create_service_app

settings = ServiceSettings().model_copy(update={"service_name": "payment-service"})
SVC = settings.service_name
BASELINE_VERSION = settings.version  # 2.4.1

# Releases this service can run. 2.5.0 adds per-rule fraud screening that issues
# one database query per rule (an N+1 pattern) - the controlled slow path used by
# the deployment-regression scenario. The per-rule pg_sleep models rule CPU cost.
RELEASES: dict[str, dict[str, Any]] = {
    BASELINE_VERSION: {"fraud_rules": 0},
    "2.5.0": {"fraud_rules": 8, "rule_cost_seconds": 0.03},
}
FRAUD_RULES = ["velocity_1h", "velocity_24h", "amount_spike", "geo_mismatch", "card_reuse",
               "merchant_risk", "refund_ratio", "device_change"]
_state = {"version": BASELINE_VERSION}


class ProviderLatencyParams(BaseModel):
    delay_ms: int = Field(default=1500, ge=0, le=5000)
    jitter_ms: int = Field(default=300, ge=0, le=1000)


class DbHoldParams(BaseModel):
    hold_ms: int = Field(default=800, ge=10, le=3000)


class ReleaseParams(BaseModel):
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")

    @field_validator("version")
    @classmethod
    def known_release(cls, value: str) -> str:
        if value not in RELEASES:
            raise ValueError(f"unknown release; available: {sorted(RELEASES)}")
        return value


class PaymentCreate(BaseModel):
    order_id: uuid.UUID
    user_id: int = Field(ge=1, le=10_000_000)
    amount_cents: int = Field(ge=1, le=100_000_000)
    item_count: int = Field(default=1, ge=1, le=20)


async def startup(rt: Runtime) -> None:
    assert rt.engine is not None
    await create_table(rt.engine, payments)


app, runtime = create_service_app(
    settings, title="Payment Service", use_db=True, use_redis=True,
    version_getter=lambda: _state["version"], on_startup=startup,
)


def _set_release(params: Any) -> None:
    _state["version"] = params.version


def _revert_release() -> None:
    _state["version"] = BASELINE_VERSION


runtime.faults.register(FaultDefinition("provider_latency", "Adds latency to payment provider authorisation",
                                        ProviderLatencyParams))
runtime.faults.register(FaultDefinition("db_hold", "Holds the DB transaction open longer (pool contention)",
                                        DbHoldParams))
runtime.faults.register(FaultDefinition("release", "Switches the running release (simulated deployment)",
                                        ReleaseParams, on_activate=_set_release, on_deactivate=_revert_release))


async def _authorize_with_provider() -> float:
    """Simulated external payment-provider call (no real network endpoint exists)."""
    with runtime.tracer.start_as_current_span("payment.provider.authorize",
                                              attributes={"peer.service": "card-provider-sim"}) as span:
        started = time.perf_counter()
        delay = random.uniform(0.015, 0.045)
        fault = runtime.faults.get("provider_latency")
        if isinstance(fault, ProviderLatencyParams):
            delay += (fault.delay_ms + random.uniform(-fault.jitter_ms, fault.jitter_ms)) / 1000
        await asyncio.sleep(max(delay, 0))
        elapsed = time.perf_counter() - started
        span.set_attribute("payment.provider.duration_ms", round(elapsed * 1000, 1))
    if elapsed > 1.0:
        runtime.log.warning("provider_authorization_slow",
                            f"payment provider authorisation took {elapsed * 1000:.0f} ms",
                            duration_ms=round(elapsed * 1000), threshold_ms=1000)
    return elapsed


async def _fraud_screening(conn: Any, user_id: int, release: dict[str, Any]) -> None:
    rules = FRAUD_RULES[: release["fraud_rules"]]
    if not rules:
        return
    started = time.perf_counter()
    for rule in rules:
        with runtime.tracer.start_as_current_span("fraud.rule.evaluate", attributes={"fraud.rule": rule}):
            async with timed(SVC, "fraud_rule_query"):
                await conn.execute(
                    text("SELECT count(*), coalesce(sum(amount_cents), 0), pg_sleep(:cost) FROM payments "
                         "WHERE user_id = :uid AND created_at > now() - interval '1 day'"),
                    {"uid": user_id, "cost": release["rule_cost_seconds"]},
                )
    runtime.log.info("fraud_screening_completed", f"evaluated {len(rules)} fraud rules",
                     rules_evaluated=len(rules), duration_ms=round((time.perf_counter() - started) * 1000))


async def _enqueue_settlement(payment_id: uuid.UUID) -> bool:
    assert runtime.redis is not None
    fields: dict[str, str] = {"payment_id": str(payment_id), "enqueued_at_ms": str(int(time.time() * 1000))}
    propagate.inject(fields)  # adds traceparent (+ tracestate) for the worker
    try:
        await runtime.redis.xadd(settings.settlement_stream, fields,  # type: ignore[arg-type]
                                 maxlen=settings.settlement_stream_maxlen, approximate=True)
        return True
    except Exception as exc:  # broker failure must not 500 an already-authorised payment
        m.ENQUEUE_FAILURES.labels(SVC).inc()
        runtime.log.error("queue_publish_failed", f"settlement enqueue failed: {type(exc).__name__}",
                          stream=settings.settlement_stream, error_type=type(exc).__name__)
        return False


@app.post("/payments", status_code=201)
async def create_payment(body: PaymentCreate, idempotency_key: str | None = Header(default=None, max_length=80)):
    assert runtime.engine is not None
    key = idempotency_key or str(body.order_id)
    release = RELEASES[_state["version"]]
    await _authorize_with_provider()
    payment_id = uuid.uuid4()
    async with acquire(runtime.engine, SVC) as conn, conn.begin():
        async with timed(SVC, "select_payment_by_key"):
            existing = (await conn.execute(
                select(payments.c.id, payments.c.status).where(payments.c.idempotency_key == key))).first()
        if existing is not None:
            return JSONResponse(status_code=200, content={"id": str(existing.id), "status": existing.status,
                                                          "idempotent_replay": True})
        await _fraud_screening(conn, body.user_id, release)
        async with timed(SVC, "insert_payment"):
            await conn.execute(insert(payments).values(
                id=payment_id, order_id=body.order_id, user_id=body.user_id, amount_cents=body.amount_cents,
                status="authorized", idempotency_key=key, release_version=_state["version"]))
        hold = runtime.faults.get("db_hold")
        if isinstance(hold, DbHoldParams):
            with runtime.tracer.start_as_current_span("payment.ledger.write"):
                async with timed(SVC, "ledger_write"):
                    await conn.execute(text("SELECT pg_sleep(:s)"), {"s": hold.hold_ms / 1000})
    queued = await _enqueue_settlement(payment_id)
    runtime.log.info("payment_authorized", "payment authorised", amount_cents=body.amount_cents,
                     settlement_queued=queued)
    return {"id": str(payment_id), "status": "authorized", "settlement_queued": queued}


@app.get("/payments/{payment_id}")
async def get_payment(payment_id: uuid.UUID) -> dict[str, Any]:
    assert runtime.engine is not None
    async with acquire(runtime.engine, SVC) as conn, timed(SVC, "select_payment"):
        row = (await conn.execute(select(payments).where(payments.c.id == payment_id))).first()
    if row is None:
        raise HTTPException(status_code=404, detail="payment not found")
    return {k: (str(v) if v is not None and not isinstance(v, int) else v) for k, v in row._mapping.items()}
