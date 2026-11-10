"""Векторное хранилище контекста.

``VectorStore`` — интерфейс; ``InMemoryVectorStore`` работает без внешних
зависимостей (демо, тесты), ``ChromaVectorStore`` подключается одной настройкой
``VECTOR_STORE=chroma``.

Важное ограничение ChromaDB: метаданные скалярные, оператор ``$contains`` по
списку не работает. Поэтому access control нигде не фильтруется на стороне
векторного хранилища — он применяется в ``ContextService`` поверх результатов
поиска (см. ``services/context_service.py``).
"""

from __future__ import annotations

import math
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

_TOKEN_RE = re.compile(r"[a-zA-Zа-яА-ЯёЁ0-9]+")


def tokenize(text: str) -> list[str]:
    return [token.lower() for token in _TOKEN_RE.findall(text)]


def embed(text: str, dim: int = 256) -> list[float]:
    """Хеш-ембединг: bag-of-words, спроецианный в ``dim`` измерений.

    Детерминированный и не требует модели, поэтому демо поднимается без
    скачивания весов. Точность семантики ниже настоящей модели — в Phase 2
    заменяется на Sentence Transformers / Ollama (интерфейс позволяет).
    """

    vector = [0.0] * dim
    for token in tokenize(text):
        index = hash(token) % dim
        vector[index] += 1.0
    # Подпись документа (порядок слов) добавляется слабым весом, чтобы разные
    # перестановки одних и тех же слов не давали идентичный вектор.
    for position, token in enumerate(tokenize(text)[:8]):
        vector[(hash(token + str(position)) % dim)] += 0.25
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [value / norm for value in vector]


def cosine_distance(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return 1.0 - dot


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


class InMemoryVectorStore(VectorStore):
    """Хранит векторы в памяти процесса. Только для демо и тестов."""

    def __init__(self) -> None:
        self._docs: dict[str, tuple[str, list[float], dict[str, Any]]] = {}

    async def add(self, id: str, content: str, metadata: dict[str, Any]) -> None:
        self._docs[id] = (content, embed(content), dict(metadata))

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
        query_vector = embed(query)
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

    def __len__(self) -> int:
        return len(self._docs)


class ChromaVectorStore(VectorStore):
    """Адаптер к ChromaDB. Импортируется лениво, чтобы не требовался в демо-режиме."""

    def __init__(self, collection_name: str = "agent_context") -> None:
        import chromadb  # локальный импорт: зависимость опциональна

        from agentmyco.config import get_settings

        settings = get_settings()
        client = chromadb.HttpClient(host=settings.chroma_host, port=settings.chroma_port)
        self._collection = client.get_or_create_collection(
            name=collection_name, metadata={"hnsw:space": "cosine"}
        )

    async def add(self, id: str, content: str, metadata: dict[str, Any]) -> None:
        self._collection.upsert(
            ids=[id],
            documents=[content],
            embeddings=[embed(content)],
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
        result = self._collection.query(
            query_embeddings=[embed(query)],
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
