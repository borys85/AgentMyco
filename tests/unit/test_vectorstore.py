"""Тесты векторного хранилища: пакетная запись, очистка, пересборка индекса.

Отдельно проверяется защита от смешивания размерностей в ChromaDB: коллекция
помнит бэкенд, которым её создали, и не принимает векторы другого бэкенда молча.
"""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from agentmyco.core.exceptions import EmbeddingBackendError
from agentmyco.embeddings import Embedder
from agentmyco.vectorstore import (
    ChromaVectorStore,
    InMemoryVectorStore,
    set_vector_store,
)


class FixedVectorEmbedder(Embedder):
    """Эмбеддер с фиксированным вектором: позволяет ловить смену размерности."""

    backend = "stub"

    def __init__(self, dim: int) -> None:
        super().__init__(cache_size=0)
        self._dim = dim

    @property
    def model_id(self) -> str:
        return f"stub-{self._dim}"

    @property
    def dim(self) -> int | None:
        return self._dim

    @property
    def is_local_model(self) -> bool:
        return False

    def _encode(self, texts):
        return [[1.0] + [0.0] * (self._dim - 1) for _ in texts]


class TestInMemoryStore:
    async def test_add_query_and_delete(self) -> None:
        store = InMemoryVectorStore()
        await store.add("ctx_1", "задержка доставки", {"priority": "critical"})
        await store.add("ctx_2", "кластер обновлён", {"priority": "low"})

        hits = await store.query("задержка доставки", limit=1)
        assert [hit.id for hit in hits] == ["ctx_1"]
        assert hits[0].metadata["priority"] == "critical"

        await store.delete("ctx_1")
        assert len(store) == 1

    async def test_candidate_ids_filter_is_applied(self) -> None:
        store = InMemoryVectorStore()
        await store.add("ctx_1", "текст", {})
        await store.add("ctx_2", "текст", {})

        hits = await store.query("текст", limit=5, candidate_ids={"ctx_2"})
        assert {hit.id for hit in hits} == {"ctx_2"}

    async def test_reset_empties_the_store(self) -> None:
        store = InMemoryVectorStore()
        await store.add("ctx_1", "текст", {})
        await store.reset()
        assert len(store) == 0

    async def test_upsert_many_stores_precomputed_vectors(self) -> None:
        store = InMemoryVectorStore()
        await store.upsert_many(
            [
                ("ctx_1", "текст", [1.0, 0.0], {"a": 1}),
                ("ctx_2", "другой", [0.0, 1.0], {"a": 2}),
            ]
        )
        assert len(store) == 2
        # Проверяем, что векторы сохранены с правильными метаданными.
        # (query использует глобальный эмбеддер из conftest — размерность 256,
        # поэтому проверку поиска делаем через доступ к внутреннему состоянию.)
        assert store._docs["ctx_1"][2]["a"] == 1
        assert store._docs["ctx_2"][2]["a"] == 2


class TestDimensionMismatch:
    async def test_query_across_dimensions_raises_actionable_error(self) -> None:
        """Индекс построен одной размерностью, запрос пришёл другой — понятная ошибка."""

        store = InMemoryVectorStore()
        set_vector_store(store)
        from agentmyco.embeddings import set_embedder

        set_embedder(FixedVectorEmbedder(8))
        await store.add("ctx_1", "текст", {})

        set_embedder(FixedVectorEmbedder(16))
        with pytest.raises(EmbeddingBackendError, match="reindex_embeddings"):
            await store.query("текст", limit=1)
        set_embedder(None)
        set_vector_store(None)


class FakeCollection:
    """Коллекция Chroma в памяти.

    Ключевая семантика, которую нужно воспроизвести: metadata задаются только при
    создании коллекции, повторный get_or_create_collection их не перезаписывает.
    """

    def __init__(self, metadata: dict[str, object] | None) -> None:
        self._metadata = dict(metadata or {})
        self.docs: dict[str, tuple[str, list[float], dict[str, Any]]] = {}
        self.dimensions: set[int] = set()

    @property
    def metadata(self) -> dict[str, object]:
        return self._metadata

    def count(self) -> int:
        return len(self.docs)

    def upsert(self, ids, documents, embeddings, metadatas) -> None:
        for id_, document, vector, metadata in zip(
            ids, documents, embeddings, metadatas, strict=True
        ):
            # Chroma отклоняет вектор другой размерности — это и проверяется ниже.
            if self.dimensions and len(vector) not in self.dimensions:
                raise InvalidArgumentError(
                    f"Collection expecting embedding with dimension of "
                    f"{self.dimensions}, got {len(vector)}"
                )
            self.dimensions.add(len(vector))
            self.docs[id_] = (document, list(vector), dict(metadata))

    def get(self, include=None) -> dict[str, list[str]]:
        return {"ids": list(self.docs)}

    def delete(self, ids=None) -> None:
        for id_ in ids or []:
            self.docs.pop(id_, None)

    def query(self, query_embeddings, n_results) -> dict[str, list[list[Any]]]:
        ids = list(self.docs)[:n_results]
        return {
            "ids": [ids],
            "documents": [[self.docs[i][0] for i in ids]],
            "metadatas": [[self.docs[i][2] for i in ids]],
            "distances": [[0.1 for _ in ids]],
        }


class InvalidArgumentError(Exception):
    """Аналог chromadb.errors.InvalidArgumentError."""


class FakeChromaClient:
    def __init__(self, *args, **kwargs) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def get_or_create_collection(self, name, metadata=None) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection(metadata))

    def delete_collection(self, name: str) -> None:
        if name not in self.collections:
            raise InvalidArgumentError(f"Collection {name} does not exist")
        del self.collections[name]


def _fake_chroma(client: FakeChromaClient) -> types.ModuleType:
    module = types.ModuleType("chromadb")
    module.HttpClient = lambda *args, **kwargs: client  # type: ignore[attr-defined]
    module.errors = types.SimpleNamespace(InvalidArgumentError=InvalidArgumentError)
    return module


def _seeded_client(backend: str) -> FakeChromaClient:
    """Клиент с уже существующей коллекцией, созданной другим бэкендом."""

    client = FakeChromaClient()
    client.collections["agent_context"] = FakeCollection({"embedding_backend": backend})
    return client


class TestChromaCompatibility:
    async def test_vectors_from_other_backend_are_rejected(self, monkeypatch) -> None:
        monkeypatch.setitem(sys.modules, "chromadb", _fake_chroma(_seeded_client("hash")))
        from agentmyco.embeddings import set_embedder

        set_embedder(FixedVectorEmbedder(384))
        try:
            store = ChromaVectorStore("agent_context")
            with pytest.raises(EmbeddingBackendError, match="reindex_embeddings.py"):
                await store.query("текст", limit=1)
            with pytest.raises(EmbeddingBackendError, match="reindex_embeddings.py"):
                await store.add("ctx_1", "текст", {})
        finally:
            set_embedder(None)

    async def test_reset_recreates_collection_for_new_backend(self, monkeypatch) -> None:
        """Chroma помнит размерность коллекции, поэтому пересборка обязана
        пересоздать её: иначе вставка векторов другой размерности отклоняется."""

        client = _seeded_client("hash")
        # Старая коллекция уже содержит 256-мерные векторы.
        client.collections["agent_context"].upsert(
            ids=["ctx_old"], documents=["старый"], embeddings=[[0.0] * 256], metadatas=[{}]
        )
        monkeypatch.setitem(sys.modules, "chromadb", _fake_chroma(client))
        from agentmyco.embeddings import set_embedder

        set_embedder(FixedVectorEmbedder(8))
        try:
            store = ChromaVectorStore("agent_context")
            with pytest.raises(InvalidArgumentError, match="dimension"):
                await store.upsert_many([("ctx_1", "текст", [1.0] + [0.0] * 7, {})])

            await store.reset()
            await store.upsert_many([("ctx_1", "текст", [1.0] + [0.0] * 7, {"a": 1})])

            hits = await store.query("текст", limit=1)
            assert [hit.id for hit in hits] == ["ctx_1"]
            assert store._collection.metadata["embedding_backend"] == "stub"
            assert store._collection.metadata["embedding_dim"] == 8
        finally:
            set_embedder(None)


class TestReindex:
    async def test_reindex_restores_vectors_from_database(self, session) -> None:
        from agentmyco.core.security import Principal
        from agentmyco.models import Agent, new_id
        from agentmyco.schemas import ContextPublishRequest
        from agentmyco.services.context_service import ContextService

        agent_id = new_id("agt")
        session.add(
            Agent(
                id=agent_id,
                name="Support Agent",
                capabilities=["ticket_analysis"],
                api_key_hash="x",
            )
        )
        await session.commit()

        store = InMemoryVectorStore()
        set_vector_store(store)
        service = ContextService(session)

        principal = Principal(agent_id=agent_id, name="Support", permissions={"context:publish"})
        published = await service.publish(
            principal, ContextPublishRequest(content="47 жалоб на задержку доставки")
        )
        await service.publish(principal, ContextPublishRequest(content="перегрузка хаба МСК-4"))
        assert len(store) == 2

        # Индекс потерян — аналог рестарта процесса с in-memory хранилищем.
        await store.reset()
        assert len(store) == 0

        indexed = await service.reindex()
        assert indexed == 2
        assert len(store) == 2

        hits = await store.query("задержка доставки", limit=1)
        assert hits and hits[0].id == published.id
        set_vector_store(None)

    async def test_reindex_skips_expired_records(self, session) -> None:
        from agentmyco.core.security import Principal
        from agentmyco.models import Agent, new_id
        from agentmyco.schemas import ContextPublishRequest
        from agentmyco.services.context_service import ContextService
        from agentmyco.vectorstore import get_vector_store

        agent_id = new_id("agt")
        session.add(
            Agent(
                id=agent_id,
                name="Support Agent",
                capabilities=["x"],
                api_key_hash="x",
            )
        )
        await session.commit()

        principal = Principal(agent_id=agent_id, name="Support", permissions={"context:publish"})
        service = ContextService(session)
        await service.publish(principal, ContextPublishRequest(content="живой контекст"))
        await service.publish(
            principal,
            ContextPublishRequest(content="истёкший контекст", ttl_seconds=1),
        )
        # TTL проверяется на живых id: до истечения обе записи живые.
        assert await service.reindex() == 2

        import asyncio

        await asyncio.sleep(1.1)
        store = get_vector_store()
        assert await ContextService(session).reindex() == 1
        assert len(store) == 1
