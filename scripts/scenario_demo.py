"""Прогоняемый сценарий Phase 1: два агента обмениваются контекстом через платформу.

Запуск (внешний сервер не нужен):

    python scripts/scenario_demo.py

Показывает полный контур: регистрация -> публикация контекста -> RBAC-ограничение ->
семантический поиск -> маршрутизация задачи по возможностям -> результат -> audit trail.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Windows-консоль по умолчанию работает в cp1251 и падает на юникоде вывода.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Сценарий работает на изолированной БД, чтобы не затирать рабочую.
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./scenario_demo.db")
os.environ.setdefault("VECTOR_STORE", "memory")

from agentmesh.client import AgentMeshClient, ApiError  # noqa: E402


def step(title: str) -> None:
    print(f"\n{'=' * 72}\n{title}\n{'=' * 72}")


def reset_database() -> None:
    """Сценарий идемпотентен: каждый прогон начинается с чистой базы.

    Имена агентов уникальны, поэтому без очистки второй запуск упал бы на 409.
    """

    if os.getenv("AGENTMESH_URL"):
        return
    Path("scenario_demo.db").unlink(missing_ok=True)


async def main() -> None:
    reset_database()
    async with AgentMeshClient(base_url=os.getenv("AGENTMESH_URL")) as mesh:
        step("1. Agent Registry: регистрация агентов, права выдаются по роли")
        support = await mesh.register_agent(
            name="Support Agent",
            description="Обработка обращений клиентов TechStore",
            capabilities=["customer_communication", "ticket_analysis", "sentiment_detection"],
            role="worker",
        )
        analytics = await mesh.register_agent(
            name="Analytics Agent",
            description="Анализ данных и поиск аномалий",
            capabilities=["data_analysis", "anomaly_detection", "reporting"],
            role="worker",
        )
        support_id, support_key = support["agent"]["id"], support["api_key"]
        analytics_id, analytics_key = analytics["agent"]["id"], analytics["api_key"]
        print(f"  Support   : {support_id}  {support['agent']['capabilities']}")
        print(f"  Analytics : {analytics_id}  {analytics['agent']['capabilities']}")

        step("2. Support Agent публикует критический инцидент в общий контекст")
        published = await mesh.publish_context(
            api_key=support_key,
            content=(
                "КРИТИЧЕСКИЙ ИНЦИДЕНТ: за последний час получено 47 жалоб на медленную доставку. "
                "Среднее время доставки выросло с 2 до 7 дней, 83% жалоб из Московского региона. "
                "Клиенты угрожают отменой заказов."
            ),
            category="customer_complaints",
            priority="critical",
            access_control=[analytics_id],
            extra_metadata={"region": "moscow", "affected_orders": 47},
        )
        print(f"  Опубликован контекст {published['id']} (priority=critical)")
        print(f"  access_control: владелец + {analytics_id}")

        step("3. RBAC: право на постановку задач выдаётся отдельно")
        try:
            await mesh.submit_task(
                api_key=analytics_key,
                description="Проверить гипотезу о причинах задержки",
                required_capabilities=["data_analysis"],
            )
        except ApiError as error:
            print(
                f"  До выдачи права: HTTP {error.status_code} (роли worker нельзя ставить задачи)"
            )
        await mesh.grant(agent_id=analytics_id, permission="tasks:submit")
        print(f"  Выдано право tasks:submit -> {analytics_id}")

        outsider = await mesh.register_agent(name="Outsider Agent", capabilities=["data_analysis"])
        outsider_key = outsider["api_key"]
        closed = await mesh.query_context(
            api_key=outsider_key, query="задержка доставки жалобы", n_results=5
        )
        print(
            "  Запрос постороннего (право context:read есть, доступа нет): "
            f"найдено = {len(closed['hits'])}"
        )
        try:
            await mesh.publish_context(api_key=outsider_key, content="")
        except ApiError as error:
            print(
                f"  Валидация входа: HTTP {error.status_code} (Pydantic отклонил пустой контекст)"
            )

        step("4. Analytics Agent ищет по смыслу (не по точному совпадению слов)")
        hits = await mesh.query_context(
            api_key=analytics_key,
            query="клиенты недовольны сроками получения заказов",
            filters={"priority": "critical"},
            n_results=3,
        )
        if not hits["hits"]:
            raise SystemExit("Семантический поиск не вернул ничего — сценарий не выполнен")
        for hit in hits["hits"]:
            print(f"  distance={hit['distance']:.3f} от {hit['metadata']['agent_id']}")
            print(f"    {hit['content'][:88]}...")

        step("5. Discovery: кто умеет разбирать обращения и тональность?")
        for item in await mesh.discover(
            ["ticket_analysis", "sentiment_detection"], api_key=analytics_key
        ):
            print(
                f"  {item['agent']['name']:<14} score={item['match_score']:.3f} "
                f"покрыто={item['matched_capabilities']}"
            )

        step("6. Task Router: задача описана возможностями, исполнитель выбирает платформа")
        task = await mesh.submit_task(
            api_key=analytics_key,
            description="Найти первопричину задержек доставки в Московском регионе",
            required_capabilities=["ticket_analysis", "sentiment_detection"],
            priority="critical",
            context_refs=[published["id"]],
        )
        routed = await mesh.route_task(api_key=analytics_key, task_id=task["id"])
        print(
            f"  Задача {task['id']} назначена: {routed['assigned_to']} "
            f"(score={routed['match_score']})"
        )

        await mesh.start_task(api_key=support_key, task_id=task["id"])
        result = await mesh.submit_result(
            api_key=support_key,
            task_id=task["id"],
            result={
                "root_cause": "перегрузка сортировочного хаба МСК-4",
                "recommendation": "перераспределить 40% потока на склад Домодедово",
                "affected_orders": 47,
            },
        )
        print(f"  Статус: {result['status']}; вывод: {result['result']['root_cause']}")

        step("7. Отрицательный случай: задачу без исполнителя роутер не назначает")
        orphan = await mesh.submit_task(
            api_key=analytics_key,
            description="Починить Kubernetes-кластер",
            required_capabilities=["kubernetes", "helm"],
        )
        try:
            await mesh.route_task(api_key=analytics_key, task_id=orphan["id"])
        except ApiError as error:
            print(f"  Ожидаемый отказ: {error.body[:80]}")

        step("8. Audit trail: воспроизводимая цепочка событий инцидента")
        for entry in reversed(await mesh.audit_logs(limit=14)):
            print(f"  {entry['created_at']}  {entry['action']:<16} {entry.get('agent_id') or '-'}")

        print("\nСценарий выполнен успешно. Данные: scenario_demo.db")


if __name__ == "__main__":
    asyncio.run(main())
