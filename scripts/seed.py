"""Seed baseline deployment history (idempotent).

Usage (from the backend virtualenv):  python scripts/seed.py
Requires DATABASE_URL (opslens_app role) and an up-to-date schema (alembic upgrade head).
Only inserts rows when deployment_events is empty; never deletes data.
"""

from __future__ import annotations

import asyncio
import secrets
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.database.models import DeploymentEvent  # noqa: E402
from app.database.session import Database  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

HISTORY = [
    ("user-service", "1.7.2", 13, "Bump connection pool recycle interval"),
    ("user-service", "1.8.0", 6, "Add user status field to lookup response"),
    ("order-service", "3.1.4", 11, "Retry policy for user lookups (max 3 attempts)"),
    ("order-service", "3.2.0", 4, "Idempotency key on payment authorisation"),
    ("payment-service", "2.4.0", 9, "Upgrade provider SDK wrapper"),
    ("payment-service", "2.4.1", 3, "Fix rounding of amount_cents in receipts"),
    ("payment-worker", "2.4.1", 3, "Dead-letter stream for repeatedly failing settlements"),
]


async def main() -> None:
    db = Database(get_settings())
    try:
        async with db.sessions() as session, session.begin():
            count = (await session.execute(select(func.count()).select_from(DeploymentEvent))).scalar_one()
            if count:
                print(f"deployment_events already has {count} rows; nothing to do")
                return
            now = datetime.now(UTC)
            for service, version, days_ago, summary in HISTORY:
                session.add(DeploymentEvent(service_name=service, version=version,
                                            deployment_timestamp=now - timedelta(days=days_ago, hours=3),
                                            commit_sha=secrets.token_hex(6), change_summary=summary))
            print(f"seeded {len(HISTORY)} historical deployments")
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
