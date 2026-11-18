"""Окружение Alembic: общая схема для CLI и для запуска из приложения.

Миграции обязаны работать в двух режимах одинаково:

* ``alembic upgrade head`` из терминала (разработчик, CI, продакшен-релиз);
* ``core.database.init_db()`` при старте FastAPI (демо и тесты).

Поэтому URL и метаданные берутся из настроек приложения, а не из ``alembic.ini``:
иначе ``DATABASE_URL`` и конфиг миграций разъедутся при первом же изменении.

Движок асинхронный (``aiosqlite`` / ``asyncpg``), как и всё приложение. Синхронный
URL тоже принимается — это нужно тестам, которые сравнивают схему через отражение.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig
from typing import Any

from alembic import context
from sqlalchemy import engine_from_config, pool
from sqlalchemy.engine import make_url

# Импортируются до чтения метаданных: без этого таблицы не попадут в Base.metadata.
from agentmyco import models  # noqa: F401
from agentmyco.config import get_settings
from agentmyco.core.database import Base

config = context.config

# Когда миграции запускает само приложение (core.migrations), логирование уже
# настроено: повторный fileConfig() отключил бы существующие логгеры.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Драйверы SQLAlchemy, требующие async-движок. В URL они идут после «+»:
# drivername == "sqlite+aiosqlite" -> driver == "aiosqlite".
_ASYNC_DRIVERS = frozenset({"aiosqlite", "asyncpg", "asyncmy", "aiomysql"})


def _url() -> str:
    """Строка подключения без экранирования.

    Приоритет: явно заданный URL (запуск из кода, ``alembic -x``), затем
    настройки приложения. ``alembic.ini`` намеренно не содержит URL, чтобы
    ``DATABASE_URL`` оставался единственным источником правды.
    """

    return config.get_main_option("sqlalchemy.url") or get_settings().database_url


def _is_async(url: str) -> bool:
    return make_url(url).drivername.partition("+")[2] in _ASYNC_DRIVERS


def run_migrations_offline() -> None:
    """Режим ``--sql``: SQL пишется в вывод, соединение не открывается."""

    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Any) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        # SQLite не умеет ALTER без пересоздания таблицы: batch-режим заставит
        # Alembic собрать новую таблицу, перенести данные и переименовать.
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Асинхронный путь: используется и из CLI, и из ``init_db()``."""

    from sqlalchemy.ext.asyncio import async_engine_from_config

    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    url = _url()
    # set_main_option интерполирует «%» как подстановку опции ConfigParser:
    # без экранирования пароль вида p%ss уронил бы разбор с NoSectionError.
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))

    if _is_async(url):
        asyncio.run(run_async_migrations())
        return

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        _do_run_migrations(connection)
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
