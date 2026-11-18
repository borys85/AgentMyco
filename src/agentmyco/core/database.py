"""Асинхронное подключение к БД и сессии SQLAlchemy.

По умолчанию используется SQLite (aiosqlite), чтобы проект запускался без
внешних сервисов. Для продакшена достаточно поменять `DATABASE_URL` на
`postgresql+asyncpg://...` — код от этого не меняется.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from agentmyco.config import get_settings


def utcnow() -> datetime:
    """Текущее время в UTC.

    SQLite не хранит смещение часового пояса, поэтому время сохраняется как
    *naive* UTC — одинаково для SQLite и PostgreSQL, расхождений не будет.
    """

    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_async_engine(get_settings().database_url, echo=False, future=True)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _session_factory


async def init_db() -> None:
    """Приводит схему БД к последней ревизии Alembic.

    ``create_all`` здесь больше не используется: схема описывается только
    миграциями, иначе демо, тесты и CI получают разные наборы таблиц.
    """

    from agentmyco.core.migrations import apply_migrations

    await apply_migrations(get_engine())


async def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI-зависимость: одна сессия на запрос, откат при ошибке."""

    async with get_session_factory()() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
