"""Живой сценарий Phase 3: три агента AgentMyco разбирают инцидент TechStore.

Запуск (внешний сервер не нужен):

    python scripts/scenario_incident.py

Показывает контур «инцидент -> расследование -> план -> решение»:

  1. три агента зарегистрированы и накопили контекст;
  2. Support публикуует критический инцидент;
  3. оркестратор (LangGraph, либо последовательный движок без langgraph)
     опрашивает аналитика и операциониста, LLM строит план;
  4. платформа сама подбирает исполнителя по требуемым компетенциям;
  5. решение возвращается в общий контекст и следующий инцидент стартует
     уже с этим знанием.

Сценарий работает и без Ollama (LLM_BACKEND=mock — по умолчанию): план тогда
собирается детерминированной заглушкой, но контур не ломается.
"""

from __future__ import annotations

import asyncio
import gc
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Windows-консоль по умолчанию работает в cp1251 и падает на юникоде вывода.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Изолированная БД: прогон не затирает рабочую базу demo-сценария.
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///./scenario_incident.db")
os.environ.setdefault("VECTOR_STORE", "memory")
os.environ.setdefault("EMBEDDING_BACKEND", "hash")
os.environ.setdefault("LLM_BACKEND", "mock")

from agentmyco.ai.llm_client import get_llm_client  # noqa: E402
from agentmyco.config import get_settings  # noqa: E402
from agentmyco.core.database import dispose_engine, get_session_factory, init_db  # noqa: E402
from agentmyco.core.security import Principal  # noqa: E402
from agentmyco.schemas import (  # noqa: E402
    AgentRegisterRequest,
    ContextPublishRequest,
    ContextQueryRequest,
)
from agentmyco.services.agent_service import AgentService  # noqa: E402
from agentmyco.services.audit_service import AuditService  # noqa: E402
from agentmyco.services.context_service import ContextService  # noqa: E402
from agentmyco.services.permission_service import PermissionService  # noqa: E402
from agentmyco.services.workflow_service import (  # noqa: E402
    LANGGRAPH_AVAILABLE,
    WorkflowResult,
    run_incident_workflow,
)

INCIDENT = (
    "КРИТИЧЕСКИЙ ИНЦИДЕНТ: за последний час получено 47 жалоб на медленную доставку. "
    "Среднее время доставки выросло с 2 до 7 дней, 83% жалоб из Московского региона. "
    "Клиенты угрожают отменой заказов."
)

# Знания, накопленные агентами ДО инцидента. Именно их найдёт расследование,
# поэтому у LLM появляются реальные улики и реальные исполнители.
BACKGROUND = [
    (
        "Analytics Agent",
        "Аномалия: среднее время доставки в Московском регионе выросло с 2.1 до 6.8 дня "
        "за неделю. Загрузка сортировочного хаба МСК-4 — 118% проектной мощности, "
        "очередь на выдаче растёт.",
        "anomaly_report",
    ),
    (
        "Ops Agent",
        "План складской сети: резерв склада Домодедово позволяет принять 40% потока МСК-4. "
        "Графики перевозчиков пересматриваются заявкой у вендора, согласование — один день.",
        "capacity_plan",
    ),
    (
        "Support Agent",
        "Сводка обращений: жалобы на сроки доставки бьют рекорд, 83% географии — Москва. "
        "Тональность резко отрицательная, клиенты требуют компенсаций.",
        "customer_complaints",
    ),
    (
        "Analytics Agent",
        "Регламент отчётности: обороты склада считаются ежемесячно по шаблону FR-12.",
        "reporting_policy",
    ),
]


def step(title: str) -> None:
    print(f"\n{'=' * 74}\n{title}\n{'=' * 74}")


def reset_database() -> None:
    """Каждый прогон начинается с чистой базы: имена агентов уникальны."""

    Path("scenario_incident.db").unlink(missing_ok=True)


def print_plan(result: WorkflowResult) -> None:
    plan = result.plan
    if plan is None:
        print("  План не построен")
        return
    print(f"  severity            : {plan.severity} (задача: priority={plan.task_priority})")
    print(f"  корневая причина    : {plan.root_cause}")
    print(f"  уверенность         : {plan.confidence:.2f}")
    print(f"  источник плана      : {plan.grounded_by}; LLM-бэкенд: {result.plan_source}")
    if plan.note:
        print(f"  примечание          : {plan.note}")
    print("  гипотезы:")
    for index, hypothesis in enumerate(plan.hypotheses, start=1):
        print(f"    {index}. {hypothesis}")
    print("  шаги:")
    for action in plan.actions:
        owner = f" -> {action.capability}" if action.capability else ""
        print(f"    [{action.title}]{owner}")
    print(f"  нужны компетенции   : {', '.join(plan.required_capabilities) or '—'}")


def print_workflow_result(result: WorkflowResult) -> None:
    print(f"  движок              : {result.engine}")
    print(f"  контекст инцидента  : {result.incident_context_id}")
    print(f"  улик найдено        : {len(result.evidence)}")
    if result.degraded:
        print(f"  LLM деградировала   : {result.llm_error}")
    print_plan(result)
    print("  цепочка:")
    for line in result.trace:
        print(f"    - {line}")
    print(f"  задача              : {result.task_id}")
    print(f"  исполнитель         : {', '.join(result.assignees) or '—'}")
    if result.escalation:
        print(f"  ЭСКАЛАЦИЯ           : {result.escalation}")
    if result.resolution:
        print("  решение:")
        for key, value in result.resolution.items():
            print(f"    {key}: {value}")


async def main() -> None:
    reset_database()
    await init_db()

    settings = get_settings()

    print("AgentMyco Phase 3 — инцидент TechStore")
    engine = "langgraph" if LANGGRAPH_AVAILABLE else "последовательный движок"
    print(f"LLM-клиент            : {get_llm_client().describe()}")
    print(f"Эмбеддер              : {settings.embedding_backend}")
    print(f"Оркестрация           : {engine}")

    principals: dict[str, Principal] = {}
    try:
        async with get_session_factory()() as session:
            agents = AgentService(session)
            permissions = PermissionService(session)
            contexts = ContextService(session)

            step("1. Registry: три агента с разными компетенциями")
            specs = [
                (
                    "Support Agent",
                    ["customer_communication", "sentiment_detection", "ticket_analysis"],
                    "worker",
                ),
                (
                    "Analytics Agent",
                    ["anomaly_detection", "data_analysis", "kpi_monitoring", "reporting"],
                    "analyst",
                ),
                (
                    "Ops Agent",
                    ["logistics_optimization", "transport_scheduling", "warehouse_management"],
                    "manager",
                ),
            ]
            registered = []
            for name, capabilities, role in specs:
                agent, _ = await agents.register(
                    AgentRegisterRequest(name=name, capabilities=capabilities, role=role)
                )
                registered.append((agent, role))
                print(f"  {name:<16} {agent.id}  роль={role}")
                print(f"  {'':<16} {capabilities}")

            step("2. Support получает право ставить задачи (RBAC не обходим)")
            support_agent = next(agent for agent, _ in registered if agent.name == "Support Agent")
            await permissions.grant(support_agent.id, "tasks:submit", granted_by="admin")
            print(f"  tasks:submit -> {support_agent.id}")

            # Principal кэширует права на момент создания, поэтому читаем их после
            # выдачи: иначе оркестратор увидел бы устаревший набор и ушёл в эскалацию.
            for agent, role in registered:
                principals[agent.name] = await permissions.principal(agent.id, agent.name, role)
            support = principals["Support Agent"]
            print(f"  прав Support: {sorted(await permissions.permissions_of(support.agent_id))}")

            step("3. Агенты накапливают контекст до инцидента")
            for owner, content, category in BACKGROUND:
                record = await contexts.publish(
                    principals[owner],
                    ContextPublishRequest(
                        content=content, category=category, priority="normal", access_control=["*"]
                    ),
                )
                print(f"  {owner:<16} {record.id}  [{category}] {content[:56]}...")

            step("4. Расследование: что находит Analytics по смыслу запроса?")
            hits, examined = await contexts.query(
                principals["Analytics Agent"],
                ContextQueryRequest(
                    query="заказы приходят слишком долго, клиенты недовольны сроками",
                    n_results=3,
                ),
            )
            print(f"  просмотрено записей: {examined}, релевантных: {len(hits)}")
            for hit in hits:
                print(f"    distance={hit['distance']:.3f}  {hit['content'][:64]}...")

            step("5. Оркестратор ведёт инцидент: расследование -> план -> маршрутизация")
            print(f"  Текст инцидента: {INCIDENT[:96]}...")
            first = await run_incident_workflow(
                session,
                incident=INCIDENT,
                reporter=support,
                investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
                priority="critical",
                category="customer_complaints",
            )
            print_workflow_result(first)

            step("6. Второй инцидент: сеть уже знает решение первого")
            repeated = await run_incident_workflow(
                session,
                incident=(
                    "ИНЦИДЕНТ: повторный рост жалоб на доставку в Московском регионе, "
                    "задержка заказов до 5 дней за последние два часа."
                ),
                reporter=principals["Ops Agent"],
                investigators=[principals["Support Agent"], principals["Analytics Agent"]],
                priority="high",
                category="customer_complaints",
            )
            print_workflow_result(repeated)

            step("7. Audit trail: весь контур зафиксирован")
            for entry in reversed(await AuditService(session).search(limit=200)):
                if entry.action.startswith(("context.", "task.", "workflow.")):
                    print(
                        f"  {entry.created_at}  {entry.action:<18} {entry.outcome:<9} "
                        f"{entry.agent_id or '-'}"
                    )

            print("\nСценарий выполнен. Данные: scenario_incident.db")
    finally:
        # httpx-клиент Ollama держит соединения: без явного закрытия транспорт
        # собирается уже после остановки цикла и печатает «Event loop is closed»
        # поверх итога прогона (видно на записи демо).
        await get_llm_client().aclose()
        await dispose_engine()
        # Windows: транспорт aiosqlite иногда собирается уже после закрытия цикла,
        # и его __del__ печатает «RuntimeError: Event loop is closed» поверх итога
        # прогона. Даём соединениям завершиться и собираем мусор, пока цикл жив.
        await asyncio.sleep(0.2)
        gc.collect()


if __name__ == "__main__":
    asyncio.run(main())
