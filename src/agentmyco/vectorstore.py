"""Векторное хранилище контекста.

``VectorStore`` — интерфейс; ``InMemoryVectorStore`` работает без внешних
зависимостей (демо, тесты), ``ChromaVectorStore`` подключается одной настройкой
``VECTOR_STORE=chroma``.

Выбор бэкенда эмбеддингов: ``EMBEDDING_BACKEND`` в ``config.py``.
Векторное хранилище использует ``get_embedder()`` и гарантирует, что все
векторы одной размерности. При переключении бэкенда запустите
``python scripts/reindex_embeddings.py`` для пересчёта индекса.

Важное ограничение ChromaDB: метаданные скалярные, оператор ``$contains`` по
списку не работает. Поэтому access control нигде не фильтруется на стороне
векторного хранилища — он применяется в ``ContextService`` поверх результатов
поиска (см. ``services/context_service.py``).
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from agentmyco.embeddings import cosine_distance, embed, get_embedder, tokenize

logger = logging.getLogger("agentmyco.vectorstore")

__all__ = [
    "ChromaVectorStore",
    "InMemoryVectorStore",
    "VectorHit",
    "VectorStore",
    "cosine_distance",
    "embed",
    "get_vector_store",
    "set_vector_store",
    "tokenize",
]


@dataclass(slots=True)
class VectorHit:
    id: str
    content: str
    metadata: dict[str, Any] = field(default_factory=dict)
    distance: float = 0.0


class VectorStore(ABC):
    @abstractmethod
    async def add(self, id: str, content: str, metadata: dict[str, Any]) -> None: ...

    @abstractmethod
    async def delete(self, id: str) -> None: ...

    @abstractmethod
    async def query(
        self,
        query: str,
        limit: int,
        candidate_ids: set[str] | None = None,
    ) -> list[VectorHit]: ...

    @abstractmethod
    async def reset(self) -> None:
        """Удаляет индекс и фиксирует в нём текущий эмбеддер.

        Используется пересборкой индекса: хранилище производное, источник правды
        — таблицы БД, поэтому при смене бэкенда его нужно собрать заново.
        """

    @abstractmethod
    async def upsert_many(self, rows: list[tuple[str, str, list[float], dict[str, Any]]]) -> None:
        """Записывает уже посчитанные векторы пачкой (пересборка индекса)."""

    @abstractmethod
    def __len__(self) -> int: ...


class InMemoryVectorStore(VectorStore):
    """Хранит векторы в памяти процесса. Только для демо и тестов."""

    def __init__(self) -> None:
        self._docs: dict[str, tuple[str, list[float], dict[str, Any]]] = {}

    async def add(self, id: str, content: str, metadata: dict[str, Any]) -> None:
        vector = await _embed_async(content)
        self._docs[id] = (content, vector, dict(metadata))

    async def delete(self, id: str) -> None:
        self._docs.pop(id, None)

    async def query(
        self,
        query: str,
        limit: int,
        candidate_ids: set[str] | None = None,
    ) -> list[VectorHit]:
        if not self._docs:
            return []
        query_vector = await _embed_async(query)
        scored = [
            VectorHit(
                id=id_,
                content=content,
                metadata=metadata,
                distance=cosine_distance(query_vector, vector),
            )
            for id_, (content, vector, metadata) in self._docs.items()
            if candidate_ids is None or id_ in candidate_ids
        ]
        scored.sort(key=lambda hit: hit.distance)
        return scored[:limit]

    async def reset(self) -> None:
        self._docs.clear()

    async def upsert_many(self, rows: list[tuple[str, str, list[float], dict[str, Any]]]) -> None:
        for id_, content, vector, metadata in rows:
            self._docs[id_] = (content, list(vector), dict(metadata))

    def __len__(self) -> int:
        return len(self._docs)


class ChromaVectorStore(VectorStore):
    """Адаптер к ChromaDB. Импортируется лениво, чтобы не требовался в демо-режиме."""

    def __init__(self, collection_name: str = "agent_context") -> None:
        import chromadb  # локальный импорт: зависимость опциональна

        from agentmyco.config import get_settings

        settings = get_settings()
        self._client = chromadb.HttpClient(host=settings.chroma_host, port=settings.chroma_port)
        self._collection_name = collection_name
        self._collection = self._create_collection()

    def _create_collection(self) -> Any:
        """Коллекция с метаданными текущего эмбедера (создаётся заново при reset)."""

        embedder = get_embedder()
        metadata: dict[str, Any] = {
            "hnsw:space": "cosine",
            "embedding_backend": embedder.backend,
            "embedding_model": embedder.model_id,
        }
        if embedder.dim is not None:
            metadata["embedding_dim"] = embedder.dim
        return self._client.get_or_create_collection(name=self._collection_name, metadata=metadata)

    def _ensure_compatible(self) -> None:
        """Запрещает смешивать в одной коллекции векторы разных бэкендов.

        Проверка в пути чтения/записи, а не в конструкторе: иначе скрипт
        пересборки не смог бы открыть коллекцию, чтобы её починить.
        """

        recorded = (self._collection.metadata or {}).get("embedding_backend")
        current = get_embedder().backend
        if recorded is not None and recorded != current:
            from agentmyco.core.exceptions import EmbeddingBackendError

            raise EmbeddingBackendError(
                f"Коллекция {self._collection_name!r} построена бэкендом {recorded!r}, а сейчас "
                f"{current!r}. Выполните python scripts/reindex_embeddings.py "
                "или укажите другой CHROMA_COLLECTION."
            )

    async def add(self, id: str, content: str, metadata: dict[str, Any]) -> None:
        self._ensure_compatible()
        vector = await _embed_async(content)
        self._collection.upsert(
            ids=[id],
            documents=[content],
            embeddings=[vector],
            metadatas=[_flatten_metadata(metadata)],
        )

    async def delete(self, id: str) -> None:
        self._collection.delete(ids=[id])

    async def query(
        self,
        query: str,
        limit: int,
        candidate_ids: set[str] | None = None,
    ) -> list[VectorHit]:
        # candidate_ids применяется постфактум: в Chroma нет фильтра "id in (...)",
        # а доступ на чтение считается по access_control, а не по вектору.
        self._ensure_compatible()
        query_vector = await _embed_async(query)
        result = self._collection.query(
            query_embeddings=[query_vector],
            n_results=min(max(limit * 4, limit), max(self._collection.count(), 1)),
        )
        ids = (result.get("ids") or [[]])[0]
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        hits = [
            VectorHit(id=id_, content=document, metadata=metadata or {}, distance=distance)
            # strict=False: Chroma может вернуть пустые metadatas для части документов.
            for id_, document, metadata, distance in zip(
                ids, documents, metadatas, distances, strict=False
            )
            if candidate_ids is None or id_ in candidate_ids
        ]
        return hits[:limit]

    async def reset(self) -> None:
        """Пересоздаёт коллекцию: Chroma помнит размерность при создании.

        Простого удаления документов мало — вставка векторов другой размерности
        в «очищенную» коллекцию отклоняется сервером. Поэтому индекс собирается
        заново под текущий эмбеддер.
        """

        try:
            self._client.delete_collection(self._collection_name)
        except Exception as error:  # noqa: BLE001 — NotFoundError без зависимости не импортировать
            logger.debug("Коллекция %s не существовала: %s", self._collection_name, error)
        self._collection = self._create_collection()

    async def upsert_many(self, rows: list[tuple[str, str, list[float], dict[str, Any]]]) -> None:
        if not rows:
            return
        self._collection.upsert(
            ids=[row[0] for row in rows],
            documents=[row[1] for row in rows],
            embeddings=[row[2] for row in rows],
            metadatas=[_flatten_metadata(row[3]) for row in rows],
        )

    def __len__(self) -> int:
        return self._collection.count()


def _flatten_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Chroma принимает только скалярные значения; списки и словари сериализуются."""

    import json

    flat: dict[str, Any] = {}
    for key, value in metadata.items():
        if isinstance(value, (str, int, float, bool)) or value is None:
            flat[key] = value
        else:
            flat[key] = json.dumps(value, ensure_ascii=False, default=str)
    return flat


_store: VectorStore | None = None


def get_vector_store() -> VectorStore:
    """Возвращает настроенное хранилище (singleton на процесс)."""

    global _store
    if _store is None:
        from agentmyco.config import get_settings

        settings = get_settings()
        _store = (
            ChromaVectorStore(settings.chroma_collection)
            if settings.vector_store == "chroma"
            else InMemoryVectorStore()
        )
    return _store


def set_vector_store(store: VectorStore | None) -> None:
    """Инжекция хранилища (тесты, сценарии)."""

    global _store
    _store = store


async def _embed_async(text: str) -> list[float]:
    """Вектор текста без блокировки event loop для модельных бэкендов."""

    from agentmyco.embeddings import embed_text

    return await embed_text(text)
