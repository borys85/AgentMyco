"""Применение Alembic-миграций из кода приложения.

Единственный источник истины о схеме — каталог ``migrations/versions``.
``Base.metadata.create_all`` больше не используется: при старте FastAPI
(``core.database.init_db``) выполняется ровно та же команда, что и в CI,
Docker и продакшене (``alembic upgrade head``). Иначе демо, тесты и релиз
легко получают разные наборы таблиц.

Alembic синхронный, приложение — асинхронное, поэтому ``upgrade`` уходит в
рабочий поток: внутри активного event loop внутренний ``asyncio.run`` из
``migrations/env.py`` упал бы с RuntimeError.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncEngine

from agentmyco import models  # noqa: F401  — регистрирует модели в Base.metadata
from agentmyco.core.database import Base

logger = logging.getLogger(__name__)


def _find_repo_root() -> Path:
    """Каталог, где лежат ``alembic.ini`` и ``migrations/``.

    Поиск вверх от файла модуля, а не фиксированный ``parents[3]``: глубина
    зависит от способа установки (editable из ``src/``, ``site-packages``,
    ``/app`` в образе), и жёсткий индекс ломался бы при смене упаковки.
    """

    for candidate in Path(__file__).resolve().parents:
        if (candidate / "alembic.ini").is_file():
            return candidate
    return Path(__file__).resolve().parents[3]


# В образе это /app: Dockerfile копирует репозиторий целиком.
_REPO_ROOT = _find_repo_root()
_ALEMBIC_INI = _REPO_ROOT / "alembic.ini"


def alembic_config(database_url: str | None = None, *, configure_logger: bool = False) -> Config:
    """Конфиг Alembic, нацеленный на конкретную БД.

    URL передаётся явно, чтобы приложение и миграции гарантированно смотрели
    на одну и ту же базу. ``%`` экранируется: ConfigParser интерполирует его
    как подстановку опции, и пароль вида ``p%ss`` иначе сломал бы разбор.
    """

    if not _ALEMBIC_INI.exists():
        raise RuntimeError(
            f"alembic.ini не найден: {_ALEMBIC_INI}. "
            "Миграции запускаются из корня репозитория (см. README)."
        )

    config = Config(str(_ALEMBIC_INI))
    # Путь к ревизиям — абсолютный: иначе каталог migrations искался бы
    # относительно текущего каталога процесса (uvicorn из другого места).
    config.set_main_option("script_location", str(_REPO_ROOT / "migrations"))
    # Логирование приложения уже настроено: повторный fileConfig() из env.py
    # отключил бы существующие логгеры при каждом старте.
    config.attributes["configure_logger"] = configure_logger
    if database_url is not None:
        config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def upgrade(database_url: str) -> None:
    """Синхронно применяет все ревизии (``alembic upgrade head``)."""

    command.upgrade(alembic_config(database_url), "head")


def _script_directory() -> ScriptDirectory:
    return ScriptDirectory.from_config(alembic_config())


def _has_legacy_schema(sync_conn: Any) -> bool:
    """Таблицы приложения уже есть, а ``alembic_version`` — нет.

    Так выглядит база, созданная прежним ``create_all()``: миграции про неё
    не знают и попытались бы создать существующие таблицы заново.
    """

    tables = set(sa_inspect(sync_conn).get_table_names())
    if "alembic_version" in tables:
        return False
    return bool(tables & set(Base.metadata.tables))


def _stamp_head(sync_conn: Any) -> None:
    """Помечает существующую схему как текущую ревизию (``alembic stamp head``).

    Перед этим схема сверяется с моделями: молча проштамповать разъехавшуюся
    базу нельзя — недостающие колонки проявились бы позже ошибками запросов.
    """

    context = MigrationContext.configure(sync_conn, opts={"compare_type": True})
    diff = compare_metadata(context, Base.metadata)
    if diff:
        raise RuntimeError(
            "База создана без Alembic и отличается от моделей "
            f"({len(diff)} расхождений). Пересоздайте её или перенесите данные вручную."
        )
    script = _script_directory()
    context.stamp(script, script.get_current_head())


async def _stamp_legacy_schema(engine: AsyncEngine) -> None:
    """Приводит унаследованную схему к ревизии ``head``."""

    async with engine.connect() as conn:
        if not await conn.run_sync(_has_legacy_schema):
            return
        await conn.run_sync(_stamp_head)
        await conn.commit()
    logger.warning(
        "Схема БД создана без Alembic: отмечена как head. "
        "Дальнейшие изменения схемы применяются миграциями."
    )


async def apply_migrations(engine: AsyncEngine) -> None:
    """Доводит схему БД до ``head`` на движке приложения."""

    await _stamp_legacy_schema(engine)
    url = engine.url.render_as_string(hide_password=False)
    await asyncio.to_thread(upgrade, url)
