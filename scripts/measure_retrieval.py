"""Сравнение качества поиска между эмбеддинг-бэкендами на фиксированной выборке.

Запуск (выборка живёт в ``tests/unit/test_retrieval_quality.py``):

    python scripts/measure_retrieval.py                 # только hash
    python scripts/measure_retrieval.py --backends hash,sentence-transformers,ollama

Показывает top-1, recall@3 и промахи по запросам — это цифры для питча и
осознанный выбор модели, а не абстрактное «стало лучше».
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

RECALL_AT = 3


def load_sample() -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Загружает CORPUS/QUERIES из теста, чтобы выборка была в одном месте."""

    path = Path(__file__).resolve().parents[1] / "tests/unit/test_retrieval_quality.py"
    spec = importlib.util.spec_from_file_location("retrieval_sample", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"Не удалось загрузить выборку из {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.CORPUS, module.QUERIES


def measure(embedder, corpus: dict[str, str], queries: list[tuple[str, str]]) -> None:
    from agentmyco.embeddings import cosine_distance

    ids = list(corpus)
    started = time.perf_counter()
    vectors = dict(zip(ids, embedder.embed_many([corpus[i] for i in ids]), strict=True))
    encode_seconds = time.perf_counter() - started

    top1 = 0
    recall = 0
    print(f"\n=== {embedder.describe()} (dim={embedder.dim}) ===")
    for query, expected in queries:
        query_vector = embedder.embed(query)
        ranked = sorted(ids, key=lambda doc_id: cosine_distance(query_vector, vectors[doc_id]))
        is_top1 = ranked[0] == expected
        in_top = expected in ranked[:RECALL_AT]
        top1 += is_top1
        recall += in_top
        mark = "OK " if is_top1 else "   " + ("r3 " if in_top else "   ")
        print(f"  {mark}{query[:44]:<44} exp={expected:<10} got={ranked[0]}")

    per_query = encode_seconds / max(len(ids), 1)
    print(
        f"  top-1 = {top1}/{len(queries)}   "
        f"recall@{RECALL_AT} = {recall}/{len(queries)}   "
        f"эмбеддинг ~{per_query * 1000:.1f} мс/текст"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--backends",
        default="hash",
        help="список через запятую: hash, sentence-transformers, ollama",
    )
    parser.add_argument("--model", default=None, help="имя модели для выбранного бэкенда")
    arguments = parser.parse_args()

    from agentmyco.core.exceptions import EmbeddingBackendError
    from agentmyco.embeddings import build_embedder

    corpus, queries = load_sample()
    for backend in (name.strip() for name in arguments.backends.split(",")):
        try:
            measure(build_embedder(backend, model_name=arguments.model), corpus, queries)
        except EmbeddingBackendError as error:
            print(f"\n=== {backend}: пропущен — {error.message}", file=sys.stderr)


if __name__ == "__main__":
    main()
