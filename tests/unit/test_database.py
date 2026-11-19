"""Подключение к БД: каталог для файла SQLite и поиск корня миграций.

Регрессия на поломку первого запуска: в контейнере том монтируется в
``/app/data``, а приложение работает под непривилегированным пользователем.
Если каталога нет, SQLite падает с ``unable to open database file`` — именно
это ломало ``docker compose up api``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agentmyco.config import get_settings
from agentmyco.core import database as db
from agentmyco.core.migrations import _find_repo_root


class TestEnsureSqliteDir:
    def test_creates_missing_parents(self, tmp_path: Path) -> None:
        target = tmp_path / "data" / "nested" / "agentmyco.db"

        db._ensure_sqlite_dir(f"sqlite+aiosqlite:///{target.as_posix()}")

        assert target.parent.is_dir()

    def test_keeps_existing_directory(self, tmp_path: Path) -> None:
        (tmp_path / "data").mkdir()
        target = tmp_path / "data" / "agentmyco.db"

        db._ensure_sqlite_dir(f"sqlite+aiosqlite:///{target.as_posix()}")

        assert target.parent.is_dir()

    @pytest.mark.parametrize(
        "url",
        [
            "sqlite+aiosqlite:///:memory:",
            "sqlite+aiosqlite:///agentmyco.db",
            "postgresql+asyncpg://agentmyco:secret@localhost:5432/agentmyco",
        ],
    )
    def test_leaves_other_urls_alone(self, url: str, tmp_path: Path) -> None:
        db._ensure_sqlite_dir(url)  # не должно падать и ничего не создаёт


class TestRepoRoot:
    def test_finds_directory_with_alembic_ini(self) -> None:
        root = _find_repo_root()

        assert (root / "alembic.ini").is_file()
        assert (root / "migrations" / "env.py").is_file()


async def test_init_db_creates_missing_database_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Первый запуск на чистом каталоге (контейнер, ноутбук жюри) не падает."""

    target = tmp_path / "fresh" / "agentmyco.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{target.as_posix()}")
    await db.dispose_engine()
    get_settings.cache_clear()

    try:
        await db.init_db()
        assert target.is_file()
    finally:
        await db.dispose_engine()
        monkeypatch.undo()
        # Кэш настроек сброшен, чтобы следующие тесты вернулись к conftest-базе.
        get_settings.cache_clear()
