"""Юнит-тесты эмбеддеров: выбор бэкенда, ленивая загрузка, фолбэки Ollama.

Сеть и тяжёлые модели в unit-контуре не используются: Ollama проверяется через
mock-транспорт httpx, а Sentence Transformers — только фактом отсутствия
зависимости (качество поиска на живой модели — в ``test_retrieval_quality.py``).
"""

from __future__ import annotations

import httpx
import pytest

from agentmyco.core.exceptions import EmbeddingBackendError
from agentmyco.embeddings import (
    HashEmbedder,
    OllamaEmbedder,
    SentenceTransformerEmbedder,
    build_embedder,
    cosine_distance,
    embed,
)


class TestBackendSelection:
    def test_hash_is_default_and_needs_no_model(self) -> None:
        embedder = build_embedder("hash")
        assert isinstance(embedder, HashEmbedder)
        assert embedder.dim == 256
        # Хеш-эмбеддер не должен уводиться в поток: он микросекундный.
        assert embedder.is_local_model is False

    def test_backend_name_is_case_insensitive(self) -> None:
        assert build_embedder("  HASH ").backend == "hash"

    def test_unknown_backend_is_reported_clearly(self) -> None:
        with pytest.raises(EmbeddingBackendError, match="Неизвестный EMBEDDING_BACKEND"):
            build_embedder("openai")

    def test_describe_names_the_backend_and_model(self) -> None:
        assert build_embedder("ollama").describe().startswith("ollama:")

    def test_get_embedder_follows_settings(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from agentmyco import config
        from agentmyco.embeddings import get_embedder, set_embedder

        set_embedder(None)
        monkeypatch.delenv("EMBEDDING_BACKEND", raising=False)
        monkeypatch.setattr(config, "get_settings", lambda: config.Settings())
        assert get_embedder().backend == "hash"
        set_embedder(None)


class TestLazyLoading:
    def test_sentence_transformer_is_not_loaded_on_construction(self) -> None:
        embedder = SentenceTransformerEmbedder("some/model")
        assert embedder._model is None
        # Размерность неизвестна, пока модель не загружена, — но импорт не occurs.
        assert embedder.dim is None

    def test_ollama_client_is_not_created_on_construction(self) -> None:
        embedder = OllamaEmbedder()
        assert embedder._client is None
        assert embedder.dim is None

    def test_missing_sentence_transformers_dependency_gives_actionable_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import sys

        # Блокируем импорт библиотеки: так проверяется путь без неё.
        monkeypatch.setitem(sys.modules, "sentence_transformers", None)
        embedder = SentenceTransformerEmbedder("some/model")
        with pytest.raises(EmbeddingBackendError, match=r"\[embeddings\]"):
            embedder.embed("текст")


class TestOllamaEmbedder:
    def _embedder(self, handler, *, base_url: str = "http://ollama.test") -> OllamaEmbedder:
        embedder = OllamaEmbedder(base_url=base_url, model_name="test-embed")
        # Клиент подменяется сразу: реальных обращений к сети в юните быть не должно.
        embedder._client = httpx.Client(base_url=base_url, transport=httpx.MockTransport(handler))
        return embedder

    def test_modern_embed_endpoint_is_used_first(self) -> None:
        seen: list[tuple[str, dict]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            seen.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"embeddings": [[0.1, 0.2, 0.3]]})

        vector = self._embedder(handler).embed("привет")
        assert vector == [0.1, 0.2, 0.3]
        assert seen == [("/api/embed", {"model": "test-embed", "input": ["привет"]})]

    def test_falls_back_to_legacy_embeddings_endpoint(self) -> None:
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            if request.url.path == "/api/embed":
                return httpx.Response(404, json={"error": "not found"})
            return httpx.Response(200, json={"embedding": [0.5, 0.5]})

        embedder = self._embedder(handler)
        assert embedder.embed("текст") == [0.5, 0.5]
        assert embedder.embed("другой") == [0.5, 0.5]
        # Первый вызов пробует новый эндпоинт, дальше идёт сразу в legacy.
        assert paths.count("/api/embed") == 1
        assert paths.count("/api/embeddings") == 2

    def test_dim_is_learned_from_response(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"embeddings": [[0.0] * 8]})

        embedder = self._embedder(handler)
        assert embedder.dim is None
        embedder.embed("текст")
        assert embedder.dim == 8

    def test_missing_model_mentions_ollama_pull(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"error": "model 'test-embed' not found"})

        with pytest.raises(EmbeddingBackendError, match="ollama pull test-embed"):
            self._embedder(handler).embed("текст")

    def test_unreachable_server_mentions_hash_fallback(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        with pytest.raises(EmbeddingBackendError, match="EMBEDDING_BACKEND=hash"):
            self._embedder(handler).embed("текст")


class TestEmbeddingCache:
    def test_repeated_text_is_encoded_once(self) -> None:
        calls: list[list[str]] = []

        class Counting(HashEmbedder):
            def _encode(self, texts):
                calls.append(list(texts))
                return super()._encode(texts)

        embedder = Counting(cache_size=10)
        first = embedder.embed_many(["a", "b", "a"])
        assert first[0] == first[2]
        assert calls == [["a", "b"]]

    def test_cache_is_bounded(self) -> None:
        embedder = HashEmbedder(cache_size=2)
        for text in ("x", "y", "z"):
            embedder.embed(text)
        assert len(embedder._cache) == 2
        assert "x" not in embedder._cache

    def test_batch_size_mismatch_is_an_error(self) -> None:
        class Broken(HashEmbedder):
            def _encode(self, texts):
                return []

        with pytest.raises(EmbeddingBackendError, match="вернул 0 векторов на 1"):
            Broken().embed("текст")


class TestVectorCompatibility:
    def test_mismatched_dimensions_raise_instead_of_crashing(self) -> None:
        with pytest.raises(EmbeddingBackendError, match="reindex_embeddings"):
            cosine_distance([1.0, 0.0], [1.0, 0.0, 0.0])

    def test_hash_embedding_is_stable_across_processes(self) -> None:
        """Векторы попадают в персистентный индекс, поэтому не должны зависеть
        от солта встроенного hash(): проверка в отдельном процессе с другим
        PYTHONHASHSEED."""

        import os
        import subprocess
        import sys

        code = (
            "import sys; sys.path.insert(0, 'src'); from agentmyco.embeddings import embed;"
            "print(sum(round(v, 6) for v in embed('клиенты жалуются на доставку')))"
        )
        environment = {"PYTHONHASHSEED": "", "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
        results = set()
        for seed in ("0", "1", "42"):
            environment["PYTHONHASHSEED"] = seed
            output = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                env=environment,
                check=True,
            )
            results.add(output.stdout.strip())
        assert len(results) == 1, "хеш-эмбеддинг зависит от PYTHONHASHSEED"

    def test_embed_rejects_nothing_on_empty_text(self) -> None:
        assert len(embed("")) == 256
