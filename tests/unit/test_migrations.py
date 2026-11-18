"""Alembic: миграции создают ровно ту схему, что описана моделями.

Тесты намеренно синхронные: ``alembic upgrade`` сам управляет event loop
(внутри ``asyncio.run``), поэтому вызывать его из async-теста нельзя.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import create_async_engine

from agentmyco.core.database import Base
from agentmyco.core.migrations import alembic_config, apply_migrations, upgrade

_APP_TABLES = set(Base.metadata.tables)


def _sync_url(url: str) -> str:
    """Тот же файл БД, но синхронный драйвер — для отражения схемы."""

    return url.replace("+aiosqlite", "")


@contextmanager
def _engine(url: str) -> Iterator[Engine]:
    engine = create_engine(_sync_url(url))
    try:
        yield engine
    finally:
        engine.dispose()


def _head() -> str:
    script = ScriptDirectory.from_config(alembic_config())
    head = script.get_current_head()
    assert head is not None
    return head


def _tables(url: str) -> set[str]:
    with _engine(url) as engine:
        return set(inspect(engine).get_table_names())


def _version(url: str) -> str | None:
    with _engine(url) as engine, engine.connect() as conn:
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    """Асинхронный URL: миграции должны работать тем же драйвером, что и приложение."""

    return f"sqlite+aiosqlite:///{(tmp_path / 'migrated.db').as_posix()}"


class TestUpgrade:
    def test_creates_full_schema_and_marks_head(self, db_url: str) -> None:
        upgrade(db_url)

        assert _tables(db_url) == _APP_TABLES | {"alembic_version"}
        assert _version(db_url) == _head()

    def test_schema_has_no_drift_from_models(self, db_url: str) -> None:
        """Главная гарантия: миграция описывает то же, что ``Base.metadata``."""

        upgrade(db_url)

        with _engine(db_url) as engine, engine.connect() as conn:
            context = MigrationContext.configure(conn, opts={"compare_type": True})
            assert compare_metadata(context, Base.metadata) == []

    def test_second_upgrade_is_noop(self, db_url: str) -> None:
        upgrade(db_url)
        upgrade(db_url)

        assert _version(db_url) == _head()


class TestDowngrade:
    def test_base_removes_application_tables(self, db_url: str) -> None:
        upgrade(db_url)
        command.downgrade(alembic_config(db_url), "base")

        assert _tables(db_url) == {"alembic_version"}
        assert _version(db_url) is None


class TestInitDb:
    async def test_init_db_applies_migrations(self, session) -> None:
        """``init_db()`` (фикстура conftest) создаёт схему миграциями."""

        version = await session.scalar(text("SELECT version_num FROM alembic_version"))
        assert version == _head()

    async def test_legacy_schema_is_stamped(self, tmp_path: Path) -> None:
        """База, созданная прежним ``create_all``, принимается без пересоздания."""

        url = f"sqlite+aiosqlite:///{(tmp_path / 'legacy.db').as_posix()}"
        with _engine(url) as engine:
            Base.metadata.create_all(engine)

        engine = create_async_engine(url)
        try:
            await apply_migrations(engine)
        finally:
            await engine.dispose()

        assert _version(url) == _head()

    async def test_legacy_schema_with_drift_is_rejected(self, tmp_path: Path) -> None:
        """Проштамповать разъехавшуюся базу нельзя: это скрыло бы потерю схемы."""

        url = f"sqlite+aiosqlite:///{(tmp_path / 'drifted.db').as_posix()}"
        with _engine(url) as engine:
            Base.metadata.tables["agents"].create(engine)

        engine = create_async_engine(url)
        try:
            with pytest.raises(RuntimeError, match="отличается от моделей"):
                await apply_migrations(engine)
        finally:
            await engine.dispose()
