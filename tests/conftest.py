"""pytest-фикстуры.

База для тестов — отдельный файл в системном tmp, векторное хранилище in-memory.
Переменные окружения задаются до импорта приложения, потому что ``get_settings``
кэшируется первым обращением.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

_TMP_DB = Path(tempfile.gettempdir()) / "agentmyco_tests.db"
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP_DB.as_posix()}"
os.environ["VECTOR_STORE"] = "memory"
os.environ["ADMIN_API_KEY"] = "am_admin_test-key"

ADMIN_KEY = os.environ["ADMIN_API_KEY"]


@pytest.fixture(autouse=True)
async def clean_state() -> AsyncIterator[None]:
    """Перед каждым тестом — чистая схема БД и пустое векторное хранилище."""

    from agentmyco.core.database import dispose_engine, init_db
    from agentmyco.embeddings import set_embedder
    from agentmyco.services.realtime import set_hub
    from agentmyco.vectorstore import InMemoryVectorStore, set_vector_store

    _TMP_DB.unlink(missing_ok=True)
    await init_db()
    set_vector_store(InMemoryVectorStore())
    set_hub(None)
    set_embedder(None)
    # LLM-клиент — singleton на процесс; сбрасываем, чтобы тесты не делили состояние.
    from agentmyco.ai.llm_client import set_llm_client as _set_llm_client

    _set_llm_client(None)
    try:
        yield
    finally:
        set_vector_store(None)
        set_hub(None)
        set_embedder(None)
        _set_llm_client(None)
        await dispose_engine()
        _TMP_DB.unlink(missing_ok=True)


@pytest.fixture
async def session():
    from agentmyco.core.database import get_session_factory

    async with get_session_factory()() as current:
        yield current


@pytest.fixture
async def client():
    """ASGI-клиент: тесты проходят через реальный HTTP-стек без запуска сервера."""

    import httpx

    from agentmyco.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=30.0
    ) as http_client:
        yield http_client


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {"X-API-Key": ADMIN_KEY}
