"""Эмбеддеры: превращение текста в вектор для семантического поиска.

Три реализации за одним интерфейсом ``Embedder`` — выбор одной настройкой
``EMBEDDING_BACKEND``:

* ``hash`` — bag-of-words хеш-проекция (дефолт: без зависимостей и сети);
* ``sentence-transformers`` — локальная модель, первый вызов грузит веса;
* ``ollama`` — эмбеддинги из локального Ollama, сеть не выходит за контур.

Модель загружается лениво: импорт модуля и создание инстанса не читают веса и
не обращаются к Ollama. Это сохраняет быстрый запуск демо и позволяет
тестировать выбор бэкенда без установленной модели.

Размерность вектора — свойство конкретного эмбедера, поэтому хранилище обязано
проверять совместимость: смешать 256-мерные hash-векторы с 384-мерными модельными
в одной коллекции нельзя, поиск по такому индексу бессмыслен (см. ``vectorstore``).
"""

from __future__ import annotations

import logging
import math
import re
from abc import ABC, abstractmethod
from collections import OrderedDict
from typing import Any

logger = logging.getLogger("agentmyco.embeddings")

HASH_DIM = 256
TOKEN_RE = re.compile(r"[a-zA-Zа-яА-ЯёЁ0-9]+")


def tokenize(text: str) -> list[str]:
    return [token.lower() for token in TOKEN_RE.findall(text)]


def embed(text: str, dim: int = HASH_DIM) -> list[float]:
    """Хеш-ембединг: bag-of-words, спроецианный в ``dim`` измерений.

    Детерминированный и не требует модели, поэтому демо поднимается без
    скачивания весов. Точность семантики ниже настоящей модели — для
    качественного поиска выберите ``EMBEDDING_BACKEND`` по вкусу.
    """

    vector = [0.0] * dim
    tokens = tokenize(text)
    for token in tokens:
        # Встроенный hash() солтён PYTHONHASHSEED и неустойчив между процессами,
        # поэтому подпись токена считается детерминированным sha256.
        index = _stable_hash(token) % dim
        vector[index] += 1.0
    # Подпись документа (порядок слов) добавляется слабым весом, чтобы разные
    # перестановки одних и тех же слов не давали идентичный вектор.
    for position, token in enumerate(tokens[:8]):
        vector[_stable_hash(f"{token}{position}") % dim] += 0.25
    return _normalize(vector)


def _stable_hash(value: str) -> int:
    import hashlib

    return int.from_bytes(hashlib.sha256(value.encode("utf-8")).digest()[:8], "big")


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [value / norm for value in vector]


def cosine_distance(a: list[float], b: list[float]) -> float:
    """Расстояние косинуса для нормированных векторов (0 — идентичные)."""

    if len(a) != len(b):
        from agentmyco.core.exceptions import EmbeddingBackendError

        raise EmbeddingBackendError(
            f"Несовместимая размерность векторов: {len(a)} и {len(b)}. "
            "Индекс построен другим эмбеддером — выполните python scripts/reindex_embeddings.py"
        )
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return 1.0 - dot


class Embedder(ABC):
    """Интерфейс эмбедера: текст на входе, нормированный вектор на выходе."""

    backend = "unknown"

    def __init__(self, cache_size: int = 2048) -> None:
        # Кэш нужен для модельных бэкендов: эмбеддинг запроса стоит десятки
        # миллисекунд, а типовые запросы в демо повторяются.
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self._cache_size = max(0, cache_size)

    @property
    def model_id(self) -> str:
        """Идентичность модели для диагностики и метаданных коллекции."""

        return self.backend

    @property
    def dim(self) -> int | None:
        """Размерность вектора; ``None`` — пока не известна (модель не загружена)."""

        return None

    @property
    def is_local_model(self) -> bool:
        """Требует ли эмбеддинг тяжёлой работы (весы модели или HTTP-вызов).

        Хранилище уводит такие вызовы в отдельный поток, чтобы не блокировать
        event loop FastAPI во время загрузки модели.
        """

        return True

    def describe(self) -> str:
        return f"{self.backend}:{self.model_id}"

    @abstractmethod
    def _encode(self, texts: list[str]) -> list[list[float]]:
        """Считать векторы без кэша. Реализация может блокировать поток."""

    def embed(self, text: str) -> list[float]:
        return self.embed_many([text])[0]

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        """Векторы для списка текстов; повторы считаются один раз.

        Дедупликация нужна для пакетной пересборки индекса: в corpus бывают
        идентичные тексты, а запрос к модели стоит десятки миллисекунд.
        """

        if not texts:
            return []
        results: dict[int, list[float]] = {}
        # position -> текст, который реально надо посчитать (уникальные и не из кэша)
        pending: dict[str, list[int]] = {}
        for position, text in enumerate(texts):
            cached = self._cache.get(text)
            if cached is not None:
                self._cache.move_to_end(text)
                results[position] = cached
            else:
                pending.setdefault(text, []).append(position)

        if pending:
            unique = list(pending)
            vectors = self._encode(unique)
            if len(vectors) != len(unique):
                from agentmyco.core.exceptions import EmbeddingBackendError

                raise EmbeddingBackendError(
                    f"{self.describe()} вернул {len(vectors)} векторов "
                    f"на {len(unique)} запросов"
                )
            for text, vector in zip(unique, vectors, strict=True):
                for position in pending[text]:
                    results[position] = vector
                self._remember(text, vector)

        return [results[position] for position in range(len(texts))]

    def _remember(self, text: str, vector: list[float]) -> None:
        if not self._cache_size:
            return
        self._cache[text] = vector
        self._cache.move_to_end(text)
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)

    def clear_cache(self) -> None:
        self._cache.clear()


class HashEmbedder(Embedder):
    """Базовый эмбеддер без зависимостей: bag-of-words + хеш-проекция."""

    backend = "hash"

    def __init__(self, dim: int = HASH_DIM, cache_size: int = 0) -> None:
        super().__init__(cache_size=cache_size)
        self._dim = dim

    @property
    def model_id(self) -> str:
        return f"sha256-projection-{self._dim}"

    @property
    def dim(self) -> int | None:
        return self._dim

    @property
    def is_local_model(self) -> bool:
        return False

    def _encode(self, texts: list[str]) -> list[list[float]]:
        return [embed(text, self._dim) for text in texts]


class SentenceTransformerEmbedder(Embedder):
    """Локальная модель Sentence Transformers, загрузка отложена до первого вызова."""

    backend = "sentence-transformers"

    def __init__(self, model_name: str, cache_size: int = 2048) -> None:
        super().__init__(cache_size=cache_size)
        self._model_name = model_name
        self._model: Any = None

    @property
    def model_id(self) -> str:
        return self._model_name

    @property
    def dim(self) -> int | None:
        if self._model is None:
            return None
        # sentence-transformers >= 5 переименовал метод; поддерживаем обе версии.
        getter = getattr(self._model, "get_embedding_dimension", None)
        if getter is None:
            getter = self._model.get_sentence_embedding_dimension
        return int(getter())

    def _load(self) -> Any:
        if self._model is not None:
            return self._model
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:  # зависимость опциональна
            from agentmyco.core.exceptions import EmbeddingBackendError

            raise EmbeddingBackendError(
                "Бэкенд sentence-transformers требует зависимость: "
                'pip install -e ".[embeddings]"'
            ) from exc
        logger.info("Загрузка эмбеддинг-модели %s", self._model_name)
        self._model = SentenceTransformer(self._model_name)
        logger.info("Модель %s загружена (dim=%s)", self._model_name, self.dim)
        return self._model

    def _encode(self, texts: list[str]) -> list[list[float]]:
        vectors = self._load().encode(
            texts,
            normalize_embeddings=True,
            convert_to_numpy=False,
            show_progress_bar=False,
        )
        return [[float(value) for value in vector] for vector in vectors]


class OllamaEmbedder(Embedder):
    """Эмбеддинги из локального Ollama: данные не покидают контур.

    Ollama отдаёт эмбеддинги двумя эндпоинтами — новым ``/api/embed`` и legacy
    ``/api/embeddings``. Используется первый, при 404 происходит откат на второй:
    это позволяет работать со старой версией сервера без отдельной настройки.
    """

    backend = "ollama"

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model_name: str = "nomic-embed-text",
        timeout: float = 30.0,
        cache_size: int = 2048,
    ) -> None:
        super().__init__(cache_size=cache_size)
        self._base_url = base_url.rstrip("/")
        self._model_name = model_name
        self._timeout = timeout
        self._client: Any = None
        self._endpoint: str | None = "/api/embed"
        self._dim: int | None = None

    @property
    def model_id(self) -> str:
        return self._model_name

    @property
    def dim(self) -> int | None:
        return self._dim

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client(base_url=self._base_url, timeout=self._timeout)
        return self._client

    def _encode(self, texts: list[str]) -> list[list[float]]:
        import httpx

        client = self._get_client()
        try:
            vectors = self._request(client, texts)
        except httpx.HTTPStatusError as error:
            from agentmyco.core.exceptions import EmbeddingBackendError

            body = error.response.text[:200]
            if "not found" in body.lower():
                raise EmbeddingBackendError(
                    f"Ollama не знает модель {self._model_name!r}: "
                    f"выполните ollama pull {self._model_name}"
                ) from error
            raise EmbeddingBackendError(
                f"Ollama {self._base_url} отклонила запрос на эмбеддинг "
                f"({error.response.status_code}): {body}"
            ) from error
        except httpx.HTTPError as error:
            from agentmyco.core.exceptions import EmbeddingBackendError

            raise EmbeddingBackendError(
                f"Ollama недоступна по адресу {self._base_url} — проверьте, что сервер "
                "запущен (ollama serve), или верните EMBEDDING_BACKEND=hash"
            ) from error

        normalized = [[float(value) for value in vector] for vector in vectors]
        if normalized:
            self._dim = len(normalized[0])
        return normalized

    def _request(self, client: Any, texts: list[str]) -> list[list[float]]:
        if self._endpoint == "/api/embed":
            response = client.post("/api/embed", json={"model": self._model_name, "input": texts})
            if response.status_code == 404:
                # Legacy-эндпоинт принимает по одному тексту за запрос.
                self._endpoint = "/api/embeddings"
                return [self._request(client, [text])[0] for text in texts]
            response.raise_for_status()
            return list(response.json()["embeddings"])

        vectors: list[list[float]] = []
        for text in texts:
            response = client.post(
                "/api/embeddings", json={"model": self._model_name, "prompt": text}
            )
            response.raise_for_status()
            vectors.append(list(response.json()["embedding"]))
        return vectors


SUPPORTED_BACKENDS = ("hash", "sentence-transformers", "ollama")


def build_embedder(
    backend: str = "hash",
    *,
    model_name: str | None = None,
    ollama_base_url: str = "http://localhost:11434",
    ollama_model: str = "nomic-embed-text",
    cache_size: int = 2048,
) -> Embedder:
    """Создаёт эмбеддер по имени бэкенда; тяжёлые зависимости грузятся лениво."""

    normalized = backend.strip().lower()
    if normalized == "hash":
        return HashEmbedder(cache_size=cache_size)
    if normalized == "sentence-transformers":
        return SentenceTransformerEmbedder(
            model_name=model_name or "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
            cache_size=cache_size,
        )
    if normalized == "ollama":
        return OllamaEmbedder(
            base_url=ollama_base_url,
            model_name=model_name or ollama_model,
            cache_size=cache_size,
        )
    from agentmyco.core.exceptions import EmbeddingBackendError

    raise EmbeddingBackendError(
        f"Неизвестный EMBEDDING_BACKEND {backend!r}. Доступны: {', '.join(SUPPORTED_BACKENDS)}"
    )


_embedder: Embedder | None = None


def get_embedder() -> Embedder:
    """Эмбеддер из настроек (singleton на процесс)."""

    global _embedder
    if _embedder is None:
        from agentmyco.config import get_settings

        settings = get_settings()
        _embedder = build_embedder(
            settings.embedding_backend,
            model_name=(
                settings.ollama_embedding_model
                if settings.embedding_backend == "ollama"
                else settings.embedding_model
            ),
            ollama_base_url=settings.ollama_base_url,
            ollama_model=settings.ollama_embedding_model,
            cache_size=settings.embedding_cache_size,
        )
        logger.info("Эмбеддер: %s", _embedder.describe())
    return _embedder


def set_embedder(embedder: Embedder | None) -> None:
    """Инжекция эмбедера (тесты, сценарии)."""

    global _embedder
    _embedder = embedder


async def embed_text(text: str) -> list[float]:
    """Вектор текста без блокировки event loop для модельных бэкендов."""

    embedder = get_embedder()
    if embedder.is_local_model:
        import asyncio

        return await asyncio.to_thread(embedder.embed, text)
    return embedder.embed(text)


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Пакетное векторизование (переиндексация, массовая публикация)."""

    embedder = get_embedder()
    if embedder.is_local_model:
        import asyncio

        return await asyncio.to_thread(embedder.embed_many, texts)
    return embedder.embed_many(texts)
