"""Качество семантического поиска: измеримый recall на фиксированной выборке.

Выборка маленькая и аннотирована вручную — это базовая линия для регрессий,
а не замена полноценной оценке на 50 запросах (план — в docs/ROLES.md).

Замеренные значения (12 документов, 12 переформулированных запросов):

| Бэкенд                        | top-1 | recall@3 |
| ----------------------------- | ----- | -------- |
| ``hash``                      | 3/12  | 6/12     |
| ``ollama`` (nomic-embed-text) | 3/12  | 6/12     |
| ``sentence-transformers``     | 6/12  | 10/12    |

Hash-проекция ловит только пересечение слов, поэтому перефразированный запрос
(«покупатели недовольны сроками» против «жалобы на задержку доставки») она
промахивается. Это и есть аргумент в пользу модельных бэкендов.

Запуск:

    pytest tests/unit/test_retrieval_quality.py -q
    AGENTMYCO_RUN_MODEL_TESTS=1 pytest tests/unit/test_retrieval_quality.py -q

Второй режим скачивает модель и обращается к Ollama, поэтому по умолчанию
выключен: CI не должен зависеть от сети и гигабайтов весов.
"""

from __future__ import annotations

import os

import pytest

from agentmyco.embeddings import HashEmbedder, cosine_distance

# Документ-эталон: id -> текст контекста, как его публикует агент.
CORPUS: dict[str, str] = {
    "delivery": (
        "47 жалоб клиентов на задержку доставки, срок вырос с 2 до 7 дней " "в Московском регионе"
    ),
    "warehouse": "Перегрузка сортировочного хаба МСК-4, очередь обработки выросла втрое",
    "payment": "Платежный шлюз отвечает ошибкой 502, транзакции не проводятся",
    "db": "Отказ основной базы данных, реплика не поднялась автоматически",
    "k8s": "Кластер Kubernetes завершил плановое обновление без инцидентов",
    "pricing": "Обновлён прайс-лист на услуги логистики, действует с первого числа",
    "churn": "Отток клиентов в сегменте SMB вырос на 3 процента за квартал",
    "support": "Среднее время ответа поддержки сократилось до 4 минут",
    "fraud": "Обнаручена схема мошеннических заказов с оплатой при получении",
    "stock": "Остатки на складе Домодедово ниже минимального порога по 12 SKU",
    "api": "Скорость ответа API выросла после включения кэша редис",
    "salary": "Проведена индексация заработных плат сотрудников склада",
}

# Запрос -> id релевантного документа. Формулировка намеренно не совпадает
# дословно с текстом: это проверка поиска по смыслу, а не по словам.
QUERIES: list[tuple[str, str]] = [
    ("покупатели недовольны сроками получения заказов", "delivery"),
    ("какие проблемы на сортировочном центре", "warehouse"),
    ("оплата не проходит у клиентов", "payment"),
    ("причина сбоя базы данных", "db"),
    ("что с производственным кластером", "k8s"),
    ("сколько стоят перевозки сейчас", "pricing"),
    ("почему малый бизнес уходит от нас", "churn"),
    ("как быстро отвечают операторы", "support"),
    ("недобросовестные заказы и обман", "fraud"),
    ("закончились товары на складе", "stock"),
    ("замедлился ответ сервиса", "api"),
    ("изменились выплаты персоналу склада", "salary"),
]

# Запросы с явным пересечением лексики: здесь обязан угадать даже hash.
# Падение этого теста — баг векторизации, а не особенность выборки.
LEXICAL_QUERIES: list[tuple[str, str]] = [
    ("причина сбоя базы данных", "db"),
    ("закончились товары на складе", "stock"),
]

RECALL_AT = 3
# Замеренная базовая линия hash (см. таблицу в докстринге).
HASH_RECALL_FLOOR = 0.5
MODELS_ENV = "AGENTMYCO_RUN_MODEL_TESTS"


def _vectors_for(embedder, corpus_ids: list[str]) -> dict[str, list[float]]:
    encoded = embedder.embed_many([CORPUS[doc_id] for doc_id in corpus_ids])
    return dict(zip(corpus_ids, encoded, strict=True))


def _ranked(embedder, query: str, vectors: dict[str, list[float]]) -> list[str]:
    query_vector = embedder.embed(query)
    return sorted(vectors, key=lambda doc_id: cosine_distance(query_vector, vectors[doc_id]))


def _recall(embedder, corpus_ids: list[str]) -> float:
    """Доля запросов, чей эталонный документ попал в топ-``RECALL_AT``."""

    vectors = _vectors_for(embedder, corpus_ids)
    hits = sum(
        expected in _ranked(embedder, query, vectors)[:RECALL_AT] for query, expected in QUERIES
    )
    return hits / len(QUERIES)


class TestHashBaseline:
    def test_recall_at_three(self) -> None:
        recall = _recall(HashEmbedder(), list(CORPUS))
        assert (
            recall >= HASH_RECALL_FLOOR
        ), f"recall@{RECALL_AT}={recall:.2f} ниже базовой линии {HASH_RECALL_FLOOR}"

    def test_lexical_overlap_query_wins(self) -> None:
        embedder = HashEmbedder()
        vectors = _vectors_for(embedder, list(CORPUS))
        for query, expected in LEXICAL_QUERIES:
            assert (
                _ranked(embedder, query, vectors)[0] == expected
            ), f"{query!r}: топ-1 не {expected!r}"

    def test_query_without_shared_words_still_ranks(self) -> None:
        """Нулевое пересечение слов не должно ронять поиск."""

        embedder = HashEmbedder()
        vectors = _vectors_for(embedder, list(CORPUS))
        ranked = _ranked(embedder, "совершенно посторонний текст фортань", vectors)
        assert len(ranked) == len(CORPUS)


_MODEL_BACKENDS = [
    pytest.param("sentence-transformers"),
    pytest.param("ollama"),
]


@pytest.mark.skipif(
    not os.environ.get(MODELS_ENV),
    reason=f"установите {MODELS_ENV}=1 (нужен интернет для модели или запущенный ollama)",
)
class TestModelBackends:
    @pytest.mark.parametrize("backend", _MODEL_BACKENDS)
    def test_not_worse_than_hash(self, backend: str) -> None:
        from agentmyco.embeddings import build_embedder

        embedder = build_embedder(backend)
        hash_recall = _recall(HashEmbedder(), list(CORPUS))
        model_recall = _recall(embedder, list(CORPUS))
        assert (
            model_recall >= hash_recall
        ), f"{backend}: recall@{RECALL_AT}={model_recall:.2f} хуже hash {hash_recall:.2f}"

    def test_multilingual_model_reaches_target_recall(self) -> None:
        """Целевая метрика ТЗ: recall > 0.8 на переформулированных запросах."""

        from agentmyco.embeddings import SentenceTransformerEmbedder

        embedder = SentenceTransformerEmbedder(
            "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
        )
        recall = _recall(embedder, list(CORPUS))
        assert recall > 0.8, f"recall@{RECALL_AT}={recall:.2f}, ожидается > 0.8"
