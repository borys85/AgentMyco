"""Интеграционные тесты оркестрации: «инцидент → расследование → решение».

Проверяют ключевые гарантии ТЗ:
- контур доходит до решения на трёх агентах и без запущенной Ollama;
- сбой LLM превращается в план платформы, а не в аварию;
- права RBAC не обходятся, а отсутствие исполнителя становится эскалацией;
- план строится и на LangGraph, и на последовательном движке.
"""

from __future__ import annotations

import httpx

from agentmyco.ai.llm_client import MockLLMClient, OllamaLLMClient
from agentmyco.core.security import Principal
from agentmyco.schemas import AgentRegisterRequest, ContextPublishRequest, ContextQueryRequest
from agentmyco.services.agent_service import AgentService
from agentmyco.services.audit_service import AuditService
from agentmyco.services.context_service import ContextService
from agentmyco.services.permission_service import PermissionService
from agentmyco.services.workflow_service import run_incident_workflow

SPECS = [
    ("Support Agent", ["ticket_analysis", "customer_communication"], "worker"),
    ("Analytics Agent", ["data_analysis", "anomaly_detection", "reporting"], "analyst"),
    ("Ops Agent", ["logistics_optimization", "warehouse_management"], "manager"),
]

BACKGROUND = [
    (
        "Analytics Agent",
        "Аномалия: время доставки в Московском регионе выросло с 2.1 до 6.8 дня, "
        "загрузка хаба МСК-4 — 118% мощности.",
        "anomaly_report",
    ),
    (
        "Ops Agent",
        "Резерв склада Домодедово позволяет принять 40% потока МСК-4.",
        "capacity_plan",
    ),
    (
        "Support Agent",
        "Жалобы клиентов на сроки доставки, 83% географии — Москва.",
        "customer_complaints",
    ),
]

INCIDENT = (
    "КРИТИЧЕСКИЙ ИНЦИДЕНТ: за последний час 47 жалоб на задержку доставки. "
    "Среднее время выросло с 2 до 7 дней, 83% жалоб — Московский регион."
)


async def build_mesh(session, *, with_background: bool = True) -> dict[str, Principal]:
    """Регистрирует трёх агентов и наполняет контекст их прошлыми находками."""

    agents = AgentService(session)
    permissions = PermissionService(session)
    contexts = ContextService(session)

    principals: dict[str, Principal] = {}
    for name, capabilities, role in SPECS:
        agent, _ = await agents.register(
            AgentRegisterRequest(name=name, capabilities=capabilities, role=role)
        )
        principals[name] = await permissions.principal(agent.id, agent.name, role)

    if with_background:
        for owner, content, category in BACKGROUND:
            await contexts.publish(
                principals[owner],
                ContextPublishRequest(
                    content=content, category=category, priority="normal", access_control=["*"]
                ),
            )
    return principals


async def grant_submit(session, principal: Principal) -> Principal:
    await PermissionService(session).grant(principal.agent_id, "tasks:submit", "admin")
    # Перечитываем права — Principal кэширует set в момент создания.
    return await PermissionService(session).principal(
        principal.agent_id, principal.name, principal.role
    )


def dead_ollama() -> OllamaLLMClient:
    """Ollama-клиент, у которого соединение всегда отбивается."""

    client = OllamaLLMClient(base_url="http://ollama.dead:11434", timeout=1.0)
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: (_ for _ in ()).throw(
                httpx.ConnectError("connection refused", request=request)
            )
        ),
        base_url="http://ollama.dead:11434",
    )
    return client


class TestHappyPath:
    async def test_three_agents_resolve_incident(self, session) -> None:
        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
            priority="critical",
            category="customer_complaints",
            llm=MockLLMClient(),
        )

        assert result.engine in {"langgraph", "sequential"}
        assert result.escalation is None
        assert result.resolved
        assert result.plan is not None
        assert result.plan.severity == "critical"
        assert result.plan.task_priority == "critical"
        # Компетенции для маршрута выбрала платформа: заглушка их не выдумывает.
        assert result.plan.grounded_by == "platform"
        assert result.plan.required_capabilities
        assert result.evidence
        assert result.task_id
        assert result.assignees
        assert result.resolution["root_cause"] == result.plan.root_cause
        assert result.trace[0].startswith("intake:")
        assert result.trace[-1].startswith("resolve:")

    async def test_resolution_stays_in_shared_context(self, session) -> None:
        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )

        hits, _ = await ContextService(session).query(
            principals["Analytics Agent"],
            ContextQueryRequest(query="РЕШЕНИЕ инцидента доставка", n_results=5),
        )
        assert any(hit["content"].startswith("РЕШЕНИЕ инцидента") for hit in hits)

    async def test_findings_are_published_back_to_network(self, session) -> None:
        """Расследование не держит знание при себе — находки уходят в контекст."""

        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )

        hits, _ = await ContextService(session).query(
            support, ContextQueryRequest(query="НАХОДКА расследование", n_results=8)
        )
        assert any(hit["content"].startswith("НАХОДКА") for hit in hits)

    async def test_incident_written_to_audit(self, session) -> None:
        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )

        entries = await AuditService(session).search(action="workflow.incident")
        assert len(entries) == 1
        assert entries[0].outcome == "success"
        assert entries[0].detail["severity"] == "critical"
        assert entries[0].detail["degraded"] is False
        assert entries[0].detail["engine"] in {"langgraph", "sequential"}

    async def test_second_incident_reuses_resolved_knowledge(self, session) -> None:
        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        first = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )
        assert first.resolved

        second = await run_incident_workflow(
            session,
            incident="Повторный рост жалоб на сроки доставки в Московском регионе.",
            reporter=principals["Ops Agent"],
            investigators=[principals["Support Agent"], principals["Analytics Agent"]],
            priority="high",
            llm=MockLLMClient(),
        )
        assert second.resolved
        contents = " ".join(item["content"] for item in second.evidence)
        assert "РЕШЕНИЕ инцидента" in contents or "НАХОДКА" in contents


class TestDegradedLLM:
    async def test_dead_ollama_still_resolves(self, session) -> None:
        """Приёмка: при выключенной Ollama инцидент всё равно разбирается."""

        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
            priority="critical",
            llm=dead_ollama(),
        )

        assert result.degraded is True
        assert "недоступна" in (result.llm_error or "")
        assert result.plan_source == "ollama"
        assert result.plan is not None
        assert result.plan.grounded_by == "platform"
        assert result.resolved
        assert result.escalation is None

    async def test_unparsable_answer_falls_back_to_platform_plan(self, session) -> None:
        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"]],
            priority="critical",
            llm=MockLLMClient(responder=lambda prompt: "не могу ответить"),
        )

        assert result.plan is not None
        assert "план собран без LLM" in result.plan.note
        assert result.plan.grounded_by == "platform"
        assert result.resolved

    async def test_plan_is_grounded_in_registered_capabilities(self, session) -> None:
        """Выдуманная моделью компетенция не уходит в маршрутизацию."""

        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        invented = (
            '{"severity": "high", "root_cause": "самопроизвольная деградация", '
            '"required_capabilities": ["quantum_teleportation"], "confidence": 0.9}'
        )

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"]],
            priority="high",
            llm=MockLLMClient(responder=lambda prompt: invented),
        )

        registered = {
            capability.lower() for _, capabilities, _ in SPECS for capability in capabilities
        }
        assert result.plan is not None
        assert set(result.plan.required_capabilities) <= registered
        assert "quantum_teleportation" not in result.plan.required_capabilities


class TestEscalation:
    async def test_nothing_to_route_when_plan_has_no_capabilities(self, session) -> None:
        """Без улик и без компетенций задача невозможна — оркестратор эскалирует."""

        principals = await build_mesh(session, with_background=False)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )

        assert result.evidence == []
        assert result.plan is not None
        assert result.plan.required_capabilities == []
        assert result.escalation
        assert "не содержит компетенций" in result.escalation
        assert result.task_id is None
        assert not result.resolved

    async def test_rbac_blocks_reporter_without_submit(self, session) -> None:
        """Оркестрация не обходит RBAC: worker без права задачи не ставит."""

        principals = await build_mesh(session)
        support = principals["Support Agent"]

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )

        assert result.escalation
        assert "tasks:submit" in result.escalation
        assert result.task_id is None
        assert not result.resolved

        entries = await AuditService(session).search(action="workflow.incident")
        assert entries[0].outcome == "escalated"

    async def test_no_active_agent_covers_plan(self, session) -> None:
        """Единственный носитель компетенции выключен → NoCapableAgent → эскалация."""

        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)
        await AgentService(session).deactivate(principals["Ops Agent"].agent_id)

        demanding = (
            '{"severity": "critical", "root_cause": "перегружен хаб МСК-4", '
            '"required_capabilities": ["logistics_optimization"], "confidence": 0.8}'
        )

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"]],
            priority="critical",
            llm=MockLLMClient(responder=lambda prompt: demanding),
        )

        assert result.escalation
        assert "logistics_optimization" in result.escalation
        assert result.task_id
        assert not result.resolved

    async def test_escalation_is_published_to_context(self, session) -> None:
        principals = await build_mesh(session, with_background=False)
        support = principals["Support Agent"]

        await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )

        hits, _ = await ContextService(session).query(
            principals["Analytics Agent"],
            ContextQueryRequest(query="ЭСКАЛАЦИЯ инцидента", n_results=5),
        )
        assert any(hit["content"].startswith("ЭСКАЛАЦИЯ") for hit in hits)


class TestEngines:
    async def test_sequential_engine_matches_langgraph_steps(self, session, monkeypatch) -> None:
        """Без langgraph те же узлы идут последовательно — результат тот же по составу."""

        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        graph_result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )

        monkeypatch.setattr("agentmyco.services.workflow_service.LANGGRAPH_AVAILABLE", False)
        sequential_result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )

        assert graph_result.engine in {"langgraph", "sequential"}
        assert sequential_result.engine == "sequential"
        assert [step.split(":")[0] for step in sequential_result.trace] == [
            "intake",
            "investigate",
            "plan",
            "route",
            "resolve",
        ]
        assert sequential_result.plan.severity == graph_result.plan.severity
