"""Нагрузочное тестирование ключевых ручек API.

Запуск (внешний сервер не нужен):

    python scripts/load_test.py
    python scripts/load_test.py --contexts 2000 --requests 500 --concurrency 25
    python scripts/load_test.py --base-url http://localhost:8000   # по сети
    python scripts/load_test.py --vector-store chroma --seed-concurrency 4
    python scripts/load_test.py --json load.json                  # машинный отчёт

Показывает p50/p95/p99, пропускную способность и долю ошибок для чтения,
семантического поиска, записи контекста и маршрутизации задачи. Это ответ на
пункт ТЗ «load testing» и на вопрос жюри про масштабируемость.

Читайте цифры честно: по умолчанию запросы идут через ASGI-транспорт прямо в
приложение — без сети и uvicorn. Такой замер показывает стоимость самой
платформы (SQLite, RBAC, векторный поиск, аудит), а не лимит HTTP-фронта. Что
было видно именно клиенту, измеряйте с поднятым сервером и ``--base-url``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Windows-консоль по умолчанию работает в cp1251 и падает на юникоде вывода.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Настройки задаются до импорта приложения: get_settings() кэшируется первым
# обращением, поэтому база обязана быть изолированной до первой запроса.
ADMIN_KEY = "am_admin_load-key"
CAPABILITIES = [
    "ticket_analysis",
    "sentiment_detection",
    "data_analysis",
    "anomaly_detection",
    "reporting",
    "customer_communication",
    "transport_scheduling",
    "warehouse_management",
    "system_monitoring",
]
QUERY = "клиенты жалуются на задержку доставки заказов"

# Шаблоны вместо одного текста: индекс должен содержать разные документы, иначе
# поиск измеряется на дубликате и цифра получается оптимистичной.
CONTENT_TEMPLATES = [
    "Задержка доставки заказа {n}: клиент из региона {r} ждёт {d} дня вместо 2.",
    "Волна жалоб в поддержку: {n} обращений за час, тон негативный, тема — сроки.",
    "Аномалия в метриках склада {r}: очередь обработки выросла в {d} раза.",
    "Отчёт по региону {r}: отток {n} клиентов после нарушения SLA по доставке.",
    "Инцидент платёжного шлюза: {n} транзакций отклонено за {d} минут.",
    "Прогноз загрузки склада {r}: пик {n} заказов ожидается через {d} дней.",
]


@dataclass
class Scenario:
    """Один замер: латентности успешных ответов, ошибки и wall-clock прогона."""

    name: str
    seconds: float
    latencies: list[float] = field(default_factory=list)
    errors: int = 0

    @property
    def requests(self) -> int:
        return len(self.latencies) + self.errors

    @property
    def rps(self) -> float:
        return self.requests / self.seconds if self.seconds else 0.0

    def percentile(self, p: float) -> float:
        """Процентиль методом ближайшего ранга (консервативнее интерполяции)."""

        if not self.latencies:
            return 0.0
        ordered = sorted(self.latencies)
        rank = max(1, math.ceil(p / 100 * len(ordered)))
        return ordered[rank - 1]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Нагрузочное тестирование AgentMyco")
    parser.add_argument(
        "--requests", type=int, default=200, metavar="N", help="запросов на сценарий (200)"
    )
    parser.add_argument(
        "--concurrency", type=int, default=10, metavar="N", help="одновременных клиентов (10)"
    )
    parser.add_argument(
        "--warmup", type=int, default=20, metavar="N", help="прогревочных запросов (20)"
    )
    parser.add_argument(
        "--agents", type=int, default=8, metavar="N", help="зарегистрированных агентов (8)"
    )
    parser.add_argument(
        "--contexts", type=int, default=500, metavar="N", help="записей контекста в базе (500)"
    )
    parser.add_argument(
        "--embedding",
        default="hash",
        help="EMBEDDING_BACKEND для замера: hash, sentence-transformers, ollama",
    )
    parser.add_argument(
        "--vector-store",
        default="memory",
        help="VECTOR_STORE: memory (in-memory cosine) или chroma (sqlite-файл)",
    )
    parser.add_argument(
        "--seed-concurrency",
        type=int,
        default=8,
        metavar="N",
        help="параллельность наполнения базы (не влияет на замер: он идёт своим пулом)",
    )
    parser.add_argument(
        "--db",
        default=None,
        metavar="PATH",
        help="файл SQLite (по умолчанию временный, чтобы не трогать рабочую базу)",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        metavar="URL",
        help="мерить по сети против запущенного сервера, а не in-process",
    )
    parser.add_argument("--json", default=None, metavar="PATH", help="сохранить отчёт в JSON")
    return parser.parse_args()


def build_client(base_url: str | None):
    import httpx

    if base_url:
        return httpx.AsyncClient(base_url=base_url, timeout=60.0)
    from agentmyco.main import app

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://loadtest", timeout=60.0
    )


async def seed_load_data(
    client: Any, *, agents: int, contexts: int, concurrency: int = 8
) -> tuple[str, list[str]]:
    """Регистрирует агентов и наполняет контекст — данные, на которых меряем.

    Параллельность наполнения ограничена и отделена от параллельности замера:
    SQLite берёт блокировку на весь файл, а при повышении read-блокировки до
    write не дожидается её до ``busy_timeout``, а сразу отвечает
    ``database is locked``. Двадцать одновременных писателей упираются в это
    ограничение на самых больших базах; на качество замера это не влияет —
    замер начинается после наполнения и идёт своим пулом.
    """

    from agentmyco.core.database import init_db

    await init_db()

    registered = await client.post(
        "/api/v1/agents/register",
        headers={"X-API-Key": ADMIN_KEY},
        json={
            "name": "Load Agent 01",
            # Первые четыре компетенции включают пару из сценария submit+route,
            # поэтому роутер находит исполнителя даже при --agents 1.
            "capabilities": CAPABILITIES[:4],
            "role": "worker",
            "extra_metadata": {},
        },
    )
    registered.raise_for_status()
    worker_key = registered.json()["api_key"]
    worker_id = registered.json()["agent"]["id"]

    agent_ids = [worker_id]
    for index in range(2, agents + 1):
        offset = index % len(CAPABILITIES)
        response = await client.post(
            "/api/v1/agents/register",
            headers={"X-API-Key": ADMIN_KEY},
            json={
                "name": f"Load Agent {index:02d}",
                "capabilities": [
                    CAPABILITIES[offset % len(CAPABILITIES)],
                    CAPABILITIES[(offset + 1) % len(CAPABILITIES)],
                    CAPABILITIES[(offset + 2) % len(CAPABILITIES)],
                ],
                "role": "worker",
                "extra_metadata": {},
            },
        )
        response.raise_for_status()
        agent_ids.append(response.json()["agent"]["id"])

    # Право на постановку задач роль worker не даёт — выдаём явно, как в сценарии.
    grant = await client.post(
        "/api/v1/permissions/grant",
        headers={"X-API-Key": ADMIN_KEY},
        json={"agent_id": worker_id, "permission": "tasks:submit"},
    )
    grant.raise_for_status()

    semaphore = asyncio.Semaphore(concurrency)
    regions = ["moscow", "spb", "ekb", "nsk", "krd"]

    async def publish(index: int) -> None:
        template = CONTENT_TEMPLATES[index % len(CONTENT_TEMPLATES)]
        content = template.format(n=index + 1, r=regions[index % len(regions)], d=index % 9 + 1)
        async with semaphore:
            response = await client.post(
                "/api/v1/context/publish",
                headers={"X-API-Key": worker_key},
                json={
                    "content": content,
                    "category": "load_test",
                    "priority": "normal",
                    "access_control": ["*"],
                    "extra_metadata": {"batch": index // 100},
                },
            )
            response.raise_for_status()

    await asyncio.gather(*(publish(index) for index in range(contexts)))
    return worker_key, agent_ids


async def run_scenario(
    name: str,
    client: Any,
    call: Callable[[Any], Awaitable[None]],
    *,
    requests: int,
    concurrency: int,
    warmup: int,
) -> Scenario:
    """Прогон сценария пулом воркеров; латентности собираются по воркерам."""

    async def worker(total: int) -> tuple[list[float], int]:
        latencies: list[float] = []
        errors = 0
        for _ in range(total):
            started = time.perf_counter()
            try:
                await call(client)
            except Exception:  # noqa: BLE001 - ошибка сама является результатом замера
                errors += 1
            else:
                latencies.append(time.perf_counter() - started)
        return latencies, errors

    for _ in range(warmup):
        await call(client)

    # Каждый воркер ведёт свои латентности: общий список требовал бы блокировки
    # и исказил бы измеряемое время.
    started = time.perf_counter()
    results = await asyncio.gather(
        *(
            worker(requests // concurrency + (i < requests % concurrency))
            for i in range(concurrency)
        )
    )
    seconds = time.perf_counter() - started

    latencies: list[float] = []
    errors = 0
    for worker_latencies, worker_errors in results:
        latencies.extend(worker_latencies)
        errors += worker_errors
    return Scenario(name=name, seconds=seconds, latencies=latencies, errors=errors)


def build_scenarios(worker_key: str) -> dict[str, Callable[[Any], Awaitable[None]]]:
    """Набор измеряемых ручек. Значение — один «шаг» нагрузки на клиента."""

    from agentmyco.config import get_settings

    admin = {"X-API-Key": get_settings().admin_api_key or ADMIN_KEY}
    agent = {"X-API-Key": worker_key}

    async def health(client: Any) -> None:
        (await client.get("/health")).raise_for_status()

    async def list_agents(client: Any) -> None:
        (await client.get("/api/v1/agents", headers=admin)).raise_for_status()

    async def audit_logs(client: Any) -> None:
        response = await client.get("/api/v1/audit/logs", params={"limit": 50}, headers=admin)
        response.raise_for_status()

    async def context_query(client: Any) -> None:
        response = await client.post(
            "/api/v1/context/query",
            headers=agent,
            json={"query": QUERY, "filters": {}, "n_results": 5},
        )
        response.raise_for_status()

    async def context_publish(client: Any) -> None:
        response = await client.post(
            "/api/v1/context/publish",
            headers=agent,
            json={
                "content": "Нагрузочная публикация: проверка записи контекста и аудита",
                "category": "load_test",
                "priority": "normal",
                "access_control": ["*"],
                "extra_metadata": {},
            },
        )
        response.raise_for_status()

    async def task_submit_route(client: Any) -> None:
        """Два запроса: постановка задачи и подбор исполнителей (set cover)."""

        # Фиксированные capabilities — они покрыты первыми агентами при любом
        # значении ``--agents``, поэтому роутер всегда найдёт исполнителей.
        required = ["data_analysis", "anomaly_detection"]
        submit = await client.post(
            "/api/v1/tasks/submit",
            headers=agent,
            json={
                "description": "Нагрузочная задача: найти причину задержек",
                "required_capabilities": required,
                "priority": "normal",
                "context_refs": [],
            },
        )
        submit.raise_for_status()
        route = await client.post(f"/api/v1/tasks/{submit.json()['id']}/route", headers=agent)
        route.raise_for_status()

    return {
        "GET  /health": health,
        "GET  /api/v1/agents": list_agents,
        "GET  /api/v1/audit/logs": audit_logs,
        "POST /api/v1/context/query": context_query,
        "POST /api/v1/context/publish": context_publish,
        "POST /tasks/submit + route": task_submit_route,
    }


def report(scenarios: list[Scenario], *, concurrency: int, base_url: str | None) -> None:
    header = (
        f"{'ручка':<30} {'n':>5} {'p50':>9} {'p95':>9} {'p99':>9} {'max':>9} "
        f"{'RPS':>8} {'err':>5}"
    )
    print(f"\n{header}")
    print("-" * 92)
    for scenario in scenarios:
        print(
            f"{scenario.name:<30} {scenario.requests:>5} "
            f"{scenario.percentile(50) * 1000:>7.2f}ms "
            f"{scenario.percentile(95) * 1000:>7.2f}ms "
            f"{scenario.percentile(99) * 1000:>7.2f}ms "
            f"{max(scenario.latencies, default=0.0) * 1000:>7.2f}ms "
            f"{scenario.rps:>8.0f} {scenario.errors:>5}"
        )
    print("-" * 92)
    print(
        f"режим: {'сеть ' + base_url if base_url else 'in-process ASGI (без сети и uvicorn)'}"
        f"   параллельность: {concurrency}"
    )
    print(
        "RPS считается по wall-clock прогона, поэтому для сценария из двух запросов "
        "он ниже вдвое — это пары «submit+route», а не одна ручка."
    )


def to_json(scenarios: list[Scenario]) -> list[dict[str, Any]]:
    return [
        {
            "endpoint": scenario.name,
            "requests": scenario.requests,
            "errors": scenario.errors,
            "seconds": round(scenario.seconds, 4),
            "rps": round(scenario.rps, 2),
            "p50_ms": round(scenario.percentile(50) * 1000, 3),
            "p95_ms": round(scenario.percentile(95) * 1000, 3),
            "p99_ms": round(scenario.percentile(99) * 1000, 3),
        }
        for scenario in scenarios
    ]


async def main() -> int:
    arguments = parse_args()
    db_path = Path(arguments.db) if arguments.db else Path(tempfile.gettempdir()) / "load_test.db"
    if not arguments.base_url:
        # В сетевом режиме базой владеет запущенный сервер: удалять её нельзя.
        db_path.unlink(missing_ok=True)

    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    os.environ["VECTOR_STORE"] = arguments.vector_store
    os.environ["EMBEDDING_BACKEND"] = arguments.embedding
    os.environ["ADMIN_API_KEY"] = ADMIN_KEY
    os.environ["REINDEX_ON_STARTUP"] = "false"
    os.environ["LOG_LEVEL"] = "WARNING"
    if arguments.vector_store == "chroma":
        # Имя коллекции с меткой времени: иначе предыдущий прогон оставил бы в
        # Chroma свои векторы, и поиск мерился бы на раздутом индексе.
        os.environ["CHROMA_COLLECTION"] = f"loadtest_{int(time.time())}"

    # httpx пишет INFO на каждый запрос, а их тысячи: лог заглушаем, иначе
    # таблица результатов тонет в логе.
    import logging

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    logging.disable(logging.INFO)

    from agentmyco.config import get_settings

    settings = get_settings()
    print(
        f"Профиль: embedding={settings.embedding_backend} vector_store={settings.vector_store} "
        f"база={db_path.name}\n"
        f"Наполнение: {arguments.agents} агентов, {arguments.contexts} записей контекста..."
    )

    scenarios: list[Scenario] = []
    async with build_client(arguments.base_url) as client:
        worker_key, _ = await seed_load_data(
            client,
            agents=arguments.agents,
            contexts=arguments.contexts,
            concurrency=arguments.seed_concurrency,
        )
        print("Готово. Прогрев и замер...\n")
        for name, call in build_scenarios(worker_key).items():
            scenarios.append(
                await run_scenario(
                    name,
                    client,
                    call,
                    requests=arguments.requests,
                    concurrency=arguments.concurrency,
                    warmup=arguments.warmup,
                )
            )

    report(scenarios, concurrency=arguments.concurrency, base_url=arguments.base_url)

    if arguments.json:
        Path(arguments.json).write_text(
            json.dumps(to_json(scenarios), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"Отчёт сохранён: {arguments.json}")

    if any(scenario.errors for scenario in scenarios):
        print("\nЕсть ошибки в замерах — цифру RPS по такой ручке читать нельзя.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
