"""Живой сценарий Phase 3: три агента AgentMyco разбирают инцидент TechStore.

Запуск (внешний сервер не нужен):

    python scripts/scenario_incident.py
    python scripts/scenario_incident.py --lang en   # English output

Показывает контур «инцидент -> расследование -> план -> решение»:

  1. три агента зарегистрированы и накопили контекст;
  2. Support публикует критический инцидент;
  3. оркестратор (LangGraph, либо последовательный движок без langgraph)
     опрашивает аналитика и операциониста, LLM строит план;
  4. платформа сама подбирает исполнителя по требуемым компетенциям;
  5. решение возвращается в общий контекст и следующий инцидент стартует
     уже с этим знанием.

Сценарий работает и без Ollama (LLM_BACKEND=mock — по умолчанию): план тогда
собирается детерминированной заглушкой, но контур не ломается.
"""

from __future__ import annotations

import argparse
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

from agentmyco.ai.llm_client import (  # noqa: E402
    build_llm_client,
    get_llm_client,
    set_llm_client,
)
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
from agentmyco.services.tool_service import WarehouseTools  # noqa: E402
from agentmyco.services.workflow_service import (  # noqa: E402
    LANGGRAPH_AVAILABLE,
    WorkflowResult,
    run_incident_workflow,
)

# Локализация вывода: --lang en переключает заголовки и подписи на английский.
LANG = "ru"
T = {
    "ru": {
        "title": "AgentMyco Phase 3 — инцидент TechStore",
        "llm_client": "LLM-клиент",
        "embedder": "Эмбеддер",
        "orchestration": "Оркестрация",
        "step1": "1. Registry: три агента с разными компетенциями",
        "step2": "2. Support получает право ставить задачи (RBAC не обходим)",
        "step3": "3. Агенты накапливают контекст до инцидента",
        "step4": "4. Расследование: что находит Analytics по смыслу запроса?",
        "step5": "5. Оркестратор ведёт инцидент: расследование -> план -> маршрутизация",
        "step6": "6. Второй инцидент: сеть уже знает решение первого",
        "step7": "7. Audit trail: весь контур зафиксирован",
        "role": "роль",
        "rights": "прав Support",
        "examined": "просмотрено записей",
        "relevant": "релевантных",
        "incident_text": "Текст инцидента",
        "engine": "движок",
        "incident_context": "контекст инцидента",
        "evidence_found": "улик найдено",
        "llm_degraded": "LLM деградировала",
        "severity": "severity",
        "root_cause": "корневая причина",
        "confidence": "уверенность",
        "plan_source": "источник плана",
        "note": "примечание",
        "hypotheses": "гипотезы",
        "steps": "шаги",
        "required_capabilities": "нужны компетенции",
        "chain": "цепочка",
        "task": "задача",
        "assignee": "исполнитель",
        "escalation": "ЭСКАЛАЦИЯ",
        "resolution": "решение",
        "tool_call": "действие",
        "verification": "проверка",
        "plan_not_built": "План не построен",
        "scenario_done": "Сценарий выполнен. Данные: scenario_incident.db",
        "sequential_engine": "последовательный движок",
    },
    "en": {
        "title": "AgentMyco Phase 3 — TechStore incident",
        "llm_client": "LLM client",
        "embedder": "Embedder",
        "orchestration": "Orchestration",
        "step1": "1. Registry: three agents with different capabilities",
        "step2": "2. Support gets task submission rights (RBAC enforced)",
        "step3": "3. Agents accumulate context before the incident",
        "step4": "4. Investigation: what does Analytics find by query meaning?",
        "step5": "5. Orchestrator handles incident: investigate -> plan -> route",
        "step6": "6. Second incident: the network already knows the first resolution",
        "step7": "7. Audit trail: the entire loop is recorded",
        "role": "role",
        "rights": "Support rights",
        "examined": "records examined",
        "relevant": "relevant",
        "incident_text": "Incident text",
        "engine": "engine",
        "incident_context": "incident context",
        "evidence_found": "evidence found",
        "llm_degraded": "LLM degraded",
        "severity": "severity",
        "root_cause": "root cause",
        "confidence": "confidence",
        "plan_source": "plan source",
        "note": "note",
        "hypotheses": "hypotheses",
        "steps": "steps",
        "required_capabilities": "required capabilities",
        "chain": "chain",
        "task": "task",
        "assignee": "assignee",
        "escalation": "ESCALATION",
        "resolution": "resolution",
        "tool_call": "action",
        "verification": "verification",
        "plan_not_built": "Plan not built",
        "scenario_done": "Scenario completed. Data: scenario_incident.db",
        "sequential_engine": "sequential engine",
    },
}


def t(key: str) -> str:
    return T[LANG][key]


# Тексты инцидентов и фон depend on language. RU — исходный демо-сценарий,
# EN — для английской версии видео (см. --lang en). Выбор — в main() по LANG.
INCIDENTS = {
    "ru": (
        "КРИТИЧЕСКИЙ ИНЦИДЕНТ: за последний час получено 47 жалоб на медленную доставку. "
        "Среднее время доставки выросло с 2 до 7 дней, 83% жалоб из Московского региона. "
        "Клиенты угрожают отменой заказов."
    ),
    "en": (
        "CRITICAL INCIDENT: 47 complaints about slow delivery received in the last hour. "
        "Average delivery time grew from 2 to 7 days, 83% of complaints from the Moscow region. "
        "Customers threaten to cancel orders."
    ),
}

SECOND_INCIDENTS = {
    "ru": (
        "ИНЦИДЕНТ: повторный рост жалоб на доставку в Московском регионе, "
        "задержка заказов до 5 дней за последние два часа."
    ),
    "en": (
        "INCIDENT: repeat surge of delivery complaints in the Moscow region, "
        "order delays up to 5 days in the last two hours."
    ),
}

QUERIES = {
    "ru": "заказы приходят слишком долго, клиенты недовольны сроками",
    "en": "orders take too long, customers unhappy with delivery times",
}

# Знания, накопленные агентами ДО инцидента. Именно их найдёт расследование,
# поэтому у LLM появляются реальные улики и реальные исполнители.
BACKGROUND = {
    "ru": [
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
    ],
    "en": [
        (
            "Analytics Agent",
            "Anomaly: average delivery time in the Moscow region grew from 2.1 to 6.8 days "
            "in a week. MSK-4 sorting hub is at 118% of design capacity, dispatch queue growing.",
            "anomaly_report",
        ),
        (
            "Ops Agent",
            "Warehouse network plan: Domodedovo warehouse reserve can absorb 40% of MSK-4 flow. "
            "Carrier schedules are revised via a vendor request, approval takes one day.",
            "capacity_plan",
        ),
        (
            "Support Agent",
            "Ticket summary: delivery-time complaints at a record high, 83% of geography "
            "is Moscow. Sentiment sharply negative, customers demand compensation.",
            "customer_complaints",
        ),
        (
            "Analytics Agent",
            "Reporting policy: warehouse throughput is calculated monthly using template FR-12.",
            "reporting_policy",
        ),
    ],
}


def step(title: str) -> None:
    print(f"\n{'=' * 74}\n{title}\n{'=' * 74}")


def reset_database() -> None:
    """Каждый прогон начинается с чистой базы: имена агентов уникальны."""

    Path("scenario_incident.db").unlink(missing_ok=True)


def print_plan(result: WorkflowResult) -> None:
    plan = result.plan
    if plan is None:
        print(f"  {t('plan_not_built')}")
        return
    print(f"  {t('severity'):<20}: {plan.severity} (task: priority={plan.task_priority})")
    print(f"  {t('root_cause'):<20}: {plan.root_cause}")
    print(f"  {t('confidence'):<20}: {plan.confidence:.2f}")
    print(f"  {t('plan_source'):<20}: {plan.grounded_by}; LLM backend: {result.plan_source}")
    if plan.note:
        print(f"  {t('note'):<20}: {plan.note}")
    print(f"  {t('hypotheses')}:")
    for index, hypothesis in enumerate(plan.hypotheses, start=1):
        print(f"    {index}. {hypothesis}")
    print(f"  {t('steps')}:")
    for action in plan.actions:
        owner = f" -> {action.capability}" if action.capability else ""
        print(f"    [{action.title}]{owner}")
    print(f"  {t('required_capabilities'):<20}: {', '.join(plan.required_capabilities) or '—'}")


def print_workflow_result(result: WorkflowResult) -> None:
    print(f"  {t('engine'):<20}: {result.engine}")
    print(f"  {t('incident_context'):<20}: {result.incident_context_id}")
    print(f"  {t('evidence_found'):<20}: {len(result.evidence)}")
    if result.degraded:
        print(f"  {t('llm_degraded'):<20}: {result.llm_error}")
    print_plan(result)
    print(f"  {t('chain')}:")
    for line in result.trace:
        print(f"    - {line}")
    print(f"  {t('task'):<20}: {result.task_id}")
    print(f"  {t('assignee'):<20}: {', '.join(result.assignees) or '—'}")
    if result.escalation:
        print(f"  {t('escalation'):<20}: {result.escalation}")
    if result.resolution:
        print(f"  {t('resolution')}:")
        for key, value in result.resolution.items():
            if key in {"tool_call", "verification"}:
                continue
            print(f"    {key}: {value}")
    if result.tool_call:
        call = result.tool_call
        args = call.get("arguments", {})
        before = call.get("detail", {}).get("before", {})
        after = call.get("detail", {}).get("after", {})
        share = int(round(float(args.get("share", 0)) * 100))
        print(
            f"  {t('tool_call'):<20}: {call.get('by_name')} -> {call.get('tool')} "
            f"{args.get('source')} -> {args.get('target')} {share}%: "
            f"{_hubs_text(before)} -> {_hubs_text(after)}"
        )
    if result.verification:
        check = result.verification
        hubs = check.get("detail", {}).get("hubs", {})
        status = "ok" if check.get("ok") else "FAILED"
        print(
            f"  {t('verification'):<20}: {check.get('by_name')} -> {check.get('tool')} "
            f"{status} ({_hubs_text(hubs)})"
        )


def _hubs_text(hubs: dict) -> str:
    return ", ".join(f"{name} {load}%" for name, load in hubs.items())


async def main() -> None:
    global LANG
    parser = argparse.ArgumentParser(description="AgentMyco incident scenario")
    parser.add_argument("--lang", choices=["ru", "en"], default="ru", help="output language")
    args = parser.parse_args()
    LANG = args.lang

    # Английский прогон: пересоздаём LLM-клиент с lang="en", чтобы сообщения об
    # ошибках Ollama и детерминированная заглушка (фолбэк) были на английском.
    if LANG == "en":
        cfg = get_settings()
        set_llm_client(
            build_llm_client(
                cfg.llm_backend,
                model=cfg.llm_model,
                base_url=cfg.ollama_base_url,
                timeout=cfg.llm_timeout,
                max_tokens=cfg.llm_max_tokens,
                lang="en",
            )
        )

    reset_database()
    await init_db()

    settings = get_settings()

    print(t("title"))
    engine = "langgraph" if LANGGRAPH_AVAILABLE else t("sequential_engine")
    print(f"{t('llm_client'):<20}: {get_llm_client().describe()}")
    print(f"{t('embedder'):<20}: {settings.embedding_backend}")
    print(f"{t('orchestration'):<20}: {engine}")

    principals: dict[str, Principal] = {}
    try:
        async with get_session_factory()() as session:
            agents = AgentService(session)
            permissions = PermissionService(session)
            contexts = ContextService(session)

            step(t("step1"))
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
                print(f"  {name:<16} {agent.id}  {t('role')}={role}")
                print(f"  {'':<16} {capabilities}")

            step(t("step2"))
            support_agent = next(agent for agent, _ in registered if agent.name == "Support Agent")
            await permissions.grant(support_agent.id, "tasks:submit", granted_by="admin")
            print(f"  tasks:submit -> {support_agent.id}")

            # Principal кэширует права на момент создания, поэтому читаем их после
            # выдачи: иначе оркестратор увидел бы устаревший набор и ушёл в эскалацию.
            for agent, role in registered:
                principals[agent.name] = await permissions.principal(agent.id, agent.name, role)
            support = principals["Support Agent"]
            print(f"  {t('rights')}: {sorted(await permissions.permissions_of(support.agent_id))}")

            step(t("step3"))
            for owner, content, category in BACKGROUND[LANG]:
                record = await contexts.publish(
                    principals[owner],
                    ContextPublishRequest(
                        content=content, category=category, priority="normal", access_control=["*"]
                    ),
                )
                print(f"  {owner:<16} {record.id}  [{category}] {content[:56]}...")

            step(t("step4"))
            hits, examined = await contexts.query(
                principals["Analytics Agent"],
                ContextQueryRequest(
                    query=QUERIES[LANG],
                    n_results=3,
                ),
            )
            print(f"  {t('examined')}: {examined}, {t('relevant')}: {len(hits)}")
            for hit in hits:
                print(f"    distance={hit['distance']:.3f}  {hit['content'][:64]}...")

            step(t("step5"))
            # Демонстрационная среда сети хабов общая на оба инцидента: эффект первого
            # действия виден во втором (состояние «до/после» не сбрасывается).
            network = WarehouseTools()
            incident_text = INCIDENTS[LANG]
            print(f"  {t('incident_text')}: {incident_text[:96]}...")
            first = await run_incident_workflow(
                session,
                incident=incident_text,
                reporter=support,
                investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
                priority="critical",
                category="customer_complaints",
                lang=LANG,
                tools=network,
            )
            print_workflow_result(first)

            step(t("step6"))
            repeated = await run_incident_workflow(
                session,
                incident=SECOND_INCIDENTS[LANG],
                reporter=principals["Ops Agent"],
                investigators=[principals["Support Agent"], principals["Analytics Agent"]],
                priority="high",
                category="customer_complaints",
                lang=LANG,
                tools=network,
            )
            print_workflow_result(repeated)

            step(t("step7"))
            for entry in reversed(await AuditService(session).search(limit=200)):
                if entry.action.startswith(("context.", "task.", "workflow.")):
                    print(
                        f"  {entry.created_at}  {entry.action:<18} {entry.outcome:<9} "
                        f"{entry.agent_id or '-'}"
                    )

            print(f"\n{t('scenario_done')}")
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
