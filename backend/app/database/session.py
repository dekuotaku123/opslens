"""Database engines: read/write (application) and read-only (agent diagnostics)."""

from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings


class Database:
    def __init__(self, settings: Settings) -> None:
        self.engine: AsyncEngine = create_async_engine(
            settings.database_url, pool_size=10, max_overflow=5, pool_pre_ping=True, pool_recycle=1800
        )
        # Dedicated pool for the read-only diagnostic role used by agent tools.
        self.readonly_engine: AsyncEngine = create_async_engine(
            settings.diagnostics_database_url,
            pool_size=2,
            max_overflow=0,
            pool_pre_ping=True,
            connect_args={"server_settings": {"default_transaction_read_only": "on"}},
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.readonly_sessions = async_sessionmaker(self.readonly_engine, expire_on_commit=False)

    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.sessions() as session:
            yield session

    async def dispose(self) -> None:
        await self.engine.dispose()
        await self.readonly_engine.dispose()
