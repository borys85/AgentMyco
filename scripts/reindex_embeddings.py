"""Пересборка векторного индекса текущим эмбеддером.

Запуск:

    python scripts/reindex_embeddings.py

Нужен при смене ``EMBEDDING_BACKEND`` (hash -> sentence-transformers -> ollama):
векторы разных моделей имеют разную размерность и несопоставимы, поэтому старые
векторы нельзя оставлять рядом с новыми.

Скрипт читает настройки из ``.env`` (``DATABASE_URL``, ``VECTOR_STORE``,
``EMBEDDING_BACKEND``), очищает хранилище и пересчитывает векторы всех живых
записей контекста.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Windows-консоль по умолчанию работает в cp1251 и падает на юникоде вывода.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


async def main() -> None:
    from agentmyco.config import get_settings
    from agentmyco.core.database import dispose_engine, get_session_factory, init_db
    from agentmyco.embeddings import get_embedder
    from agentmyco.services.context_service import ContextService

    settings = get_settings()
    embedder = get_embedder()

    print(f"Бэкенд векторизации : {settings.vector_store}")
    print(f"Эмбеддер            : {embedder.describe()}")
    if embedder.dim is not None:
        print(f"Размерность вектора : {embedder.dim}")
    print("Пересчитываю векторы живых записей контекста...")

    started = time.perf_counter()
    await init_db()
    try:
        async with get_session_factory()() as session:
            indexed = await ContextService(session).reindex()
    except EmbeddingBackendError as error:
        print(f"Эмбеддер недоступен: {error.message}", file=sys.stderr)
        raise SystemExit(1) from error
    finally:
        await dispose_engine()

    elapsed = time.perf_counter() - started
    print(f"Готово: {indexed} записей за {elapsed:.1f} с")


if __name__ == "__main__":
    from agentmyco.core.exceptions import EmbeddingBackendError

    asyncio.run(main())
