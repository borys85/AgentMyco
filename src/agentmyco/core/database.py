"""Асинхронное подключение к БД и сессии SQLAlchemy.

По умолчанию используется SQLite (aiosqlite), чтобы проект запускался без
внешних сервисов. Для продакшена достаточно поменять `DATABASE_URL` на
`postgresql+asyncpg://...` — код от этого не меняется.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from agentmyco.config import get_settings

logger = logging.getLogger(__name__)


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

# SQLite блокирует базу на уровне файла, поэтому второй параллельный писатель без
# ожидания получает ``database is locked`` немедленно. busy_timeout даёт ему
# столько миллисекунд на ожидание блокировки, а WAL дополнительно разрешает
# чтение во время записи. Нагрузочный тест на 20 параллельных публикации
# контекста падал без этих настроек уже на наполнении базы.
_SQLITE_BUSY_TIMEOUT_MS = 5000


def _apply_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    """Включает WAL и ожидание блокировки на каждом новом соединении SQLite.

    ``synchronous=NORMAL`` безопасен в WAL: база не портится при падении процесса,
    теряются лишь последние транзакции незакрытого момента. Для ``:memory:`` базы
    pragma ``journal_mode`` сама отвечает ``memory`` — это ожидаемо и не ошибка.
    """

    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute(f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}")
    finally:
        cursor.close()


def _enable_sqlite_concurrency(engine: AsyncEngine, database_url: str) -> None:
    """Навешивает pragma-обработчик, если подключены SQLite, а не Postgres."""

    if not make_url(database_url).drivername.startswith("sqlite"):
        return
    event.listen(engine.sync_engine, "connect", _apply_sqlite_pragmas)


def _ensure_sqlite_dir(database_url: str) -> None:
    """Создаёт каталог для файла SQLite, если его ещё нет.

    SQLite не создаёт промежуточные каталоги: при ``DATABASE_URL`` вида
    ``sqlite+aiosqlite:///./data/agentmyco.db`` подключение падает с
    ``unable to open database file``, если ``data/`` отсутствует. В контейнере
    так выглядит первый запуск с пустым томом, на ноутбуке жюри — запуск из
    чистого клона. Каталог создаётся заранее, чтобы ошибка не зависела от
    способа доставки приложения.
    """

    url = make_url(database_url)
    if not url.drivername.startswith("sqlite") or not url.database:
        return
    if url.database == ":memory:":
        return

    path = Path(url.database)
    if path.parent == Path(""):
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        # Права на каталог — не повод падать здесь: пусть подключение сообщит
        # точную причину, вместо невнятной ошибки создания каталога.
        logger.warning("Каталог для SQLite не создан (%s): %s", path.parent, error)


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        database_url = get_settings().database_url
        _ensure_sqlite_dir(database_url)
        _engine = create_async_engine(database_url, echo=False, future=True)
        _enable_sqlite_concurrency(_engine, database_url)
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
