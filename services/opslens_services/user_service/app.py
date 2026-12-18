"""User Service: user lookups backed by PostgreSQL."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Path
from sqlalchemy import func, insert, select

from ..common.config import ServiceSettings
from ..common.db import acquire, timed
from ..common.models import create_table, users
from ..common.runtime import Runtime, create_service_app

SEED_USERS = 500

settings = ServiceSettings().model_copy(update={"service_name": "user-service"})


async def startup(rt: Runtime) -> None:
    assert rt.engine is not None
    await create_table(rt.engine, users)
    async with rt.engine.begin() as conn:
        count = (await conn.execute(select(func.count()).select_from(users))).scalar_one()
        if count == 0:
            rows = [
                {
                    "id": i,
                    "email": f"user{i}@example.test",
                    "name": f"Demo User {i}",
                    "status": "inactive" if i % 50 == 0 else "active",
                }
                for i in range(1, SEED_USERS + 1)
            ]
            await conn.execute(insert(users), rows)
            rt.log.info("users_seeded", f"seeded {SEED_USERS} demo users", count=SEED_USERS)


app, runtime = create_service_app(settings, title="User Service", use_db=True, on_startup=startup)


@app.get("/users/{user_id}")
async def get_user(user_id: int = Path(ge=1, le=10_000_000)) -> dict[str, Any]:
    assert runtime.engine is not None
    async with acquire(runtime.engine, settings.service_name) as conn, timed(settings.service_name, "select_user"):
        row = (
            await conn.execute(
                select(users.c.id, users.c.email, users.c.name, users.c.status).where(users.c.id == user_id))
        ).first()
    if row is None:
        runtime.log.info("user_not_found", "user lookup returned no row", user_id=user_id)
        raise HTTPException(status_code=404, detail="user not found")
    return dict(row._mapping)
