"""Order Service: checkout orchestration (User Service -> PostgreSQL -> Payment Service)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import insert, select, update

from ..common.config import ServiceSettings
from ..common.db import acquire, timed
from ..common.faults import FaultDefinition, MemoryPressure, MemoryPressureParams
from ..common.models import create_table, orders
from ..common.runtime import Runtime, create_service_app, downstream_health

settings = ServiceSettings().model_copy(update={"service_name": "order-service"})
SVC = settings.service_name


class OrderItem(BaseModel):
    sku: str = Field(pattern=r"^[A-Z0-9-]{3,32}$")
    quantity: int = Field(ge=1, le=10)
    unit_price_cents: int = Field(ge=1, le=1_000_000)


class OrderCreate(BaseModel):
    user_id: int = Field(ge=1, le=10_000_000)
    items: list[OrderItem] = Field(min_length=1, max_length=20)


async def startup(rt: Runtime) -> None:
    assert rt.engine is not None
    await create_table(rt.engine, orders)
    rt.checks["user-service"] = lambda: downstream_health(rt, settings.user_service_url)
    rt.checks["payment-service"] = lambda: downstream_health(rt, settings.payment_service_url)


app, runtime = create_service_app(settings, title="Order Service", use_db=True, use_http=True, on_startup=startup)

memory = MemoryPressure(settings.memory_pressure_max_mb)
runtime.faults.register(
    FaultDefinition(
        name="memory_pressure",
        description="SIMULATED bounded memory pressure (page-touched allocations + churn thread)",
        params_model=MemoryPressureParams,
        on_activate=lambda p: memory.activate(p),
        on_deactivate=memory.release,
    )
)


async def _fetch_user(user_id: int) -> dict[str, Any]:
    """GET is idempotent: retry up to 2 extra times on connection errors/timeouts."""
    assert runtime.http is not None
    url = f"{settings.user_service_url}/users/{user_id}"
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            resp = await runtime.http.get(url, timeout=3.0)
        except (httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout) as exc:
            last_exc = exc
            event = "connection_refused" if isinstance(exc, httpx.ConnectError) else "downstream_timeout"
            runtime.log.warning(event, f"user-service call failed: {type(exc).__name__}", downstream="user-service",
                                attempt=attempt + 1)
            await asyncio.sleep(0.1 * (attempt + 1))
            continue
        if resp.status_code == 404:
            raise HTTPException(status_code=422, detail="unknown user")
        if resp.status_code >= 500:
            runtime.log.error("downstream_http_error", f"user-service returned HTTP {resp.status_code}",
                              downstream="user-service", status_code=resp.status_code)
            raise HTTPException(status_code=502, detail="user-service error")
        return resp.json()
    runtime.log.error("retry_exhausted", "user-service unreachable after 3 attempts", downstream="user-service",
                      error_type=type(last_exc).__name__)
    raise HTTPException(status_code=503, detail="user-service unavailable")


async def _authorize_payment(order_id: uuid.UUID, body: OrderCreate, total: int) -> dict[str, Any]:
    """POST is not idempotent by itself; the Idempotency-Key (order id) makes one
    retry on a *connection* error safe. Timeouts are never retried."""
    assert runtime.http is not None
    payload = {"order_id": str(order_id), "user_id": body.user_id, "amount_cents": total,
               "item_count": len(body.items)}
    headers = {"Idempotency-Key": str(order_id)}
    for attempt in range(2):
        try:
            resp = await runtime.http.post(f"{settings.payment_service_url}/payments", json=payload, headers=headers)
        except httpx.ConnectError:
            runtime.log.warning("connection_refused", "payment-service connection refused",
                                downstream="payment-service", attempt=attempt + 1)
            await asyncio.sleep(0.2)
            continue
        except httpx.TimeoutException:
            runtime.log.error("downstream_timeout", "payment-service call timed out", downstream="payment-service",
                              timeout_seconds=settings.http_timeout_seconds)
            raise HTTPException(status_code=504, detail="payment-service timeout") from None
        if resp.status_code >= 500:
            runtime.log.error("downstream_http_error", f"payment-service returned HTTP {resp.status_code}",
                              downstream="payment-service", status_code=resp.status_code)
            raise HTTPException(status_code=502, detail="payment-service error")
        if resp.status_code >= 400:
            raise HTTPException(status_code=422, detail="payment rejected")
        return resp.json()
    runtime.log.error("retry_exhausted", "payment-service unreachable after 2 attempts", downstream="payment-service")
    raise HTTPException(status_code=503, detail="payment-service unavailable")


async def _set_status(order_id: uuid.UUID, status: str, payment_id: uuid.UUID | None = None) -> None:
    assert runtime.engine is not None
    values: dict[str, Any] = {"status": status}
    if payment_id is not None:
        values["payment_id"] = payment_id
    async with acquire(runtime.engine, SVC) as conn, timed(SVC, "update_order"), conn.begin():
        await conn.execute(update(orders).where(orders.c.id == order_id).values(**values))


@app.post("/orders", status_code=201)
async def create_order(body: OrderCreate) -> dict[str, Any]:
    assert runtime.engine is not None
    user = await _fetch_user(body.user_id)
    if user.get("status") != "active":
        raise HTTPException(status_code=422, detail="user is not active")
    total = sum(i.quantity * i.unit_price_cents for i in body.items)
    order_id = uuid.uuid4()
    async with acquire(runtime.engine, SVC) as conn, timed(SVC, "insert_order"), conn.begin():
        await conn.execute(
            insert(orders).values(id=order_id, user_id=body.user_id, status="pending", total_cents=total,
                                  item_count=len(body.items))
        )
    try:
        payment = await _authorize_payment(order_id, body, total)
    except HTTPException:
        await _set_status(order_id, "payment_failed")
        raise
    await _set_status(order_id, "payment_authorized", uuid.UUID(payment["id"]))
    runtime.log.info("order_created", "order created and payment authorized", order_total_cents=total,
                     item_count=len(body.items))
    return {"id": str(order_id), "status": "payment_authorized", "total_cents": total, "payment_id": payment["id"]}


@app.get("/orders/{order_id}")
async def get_order(order_id: uuid.UUID) -> dict[str, Any]:
    assert runtime.engine is not None
    async with acquire(runtime.engine, SVC) as conn, timed(SVC, "select_order"):
        row = (await conn.execute(select(orders).where(orders.c.id == order_id))).first()
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    data = dict(row._mapping)
    return {k: (str(v) if v is not None and k in {"id", "payment_id", "created_at", "updated_at"} else v)
            for k, v in data.items()}
