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
from agentmyco.services.task_service import TaskService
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

    async def test_executor_acts_through_tool_and_result_is_verified(self, session) -> None:
        """Задача закрывается не текстом плана: агент вызывает инструмент, другой проверяет."""

        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )

        assert result.resolved
        assert result.tool_call is not None
        assert result.tool_call["tool"] == "reallocate_load"
        assert result.tool_call["ok"] is True
        assert result.tool_call["by"] == principals["Ops Agent"].agent_id
        after = result.tool_call["detail"]["after"]
        assert after["MSK-4"] <= 100.0
        assert after["Domodedovo"] <= 100.0
        assert result.tool_call["detail"]["before"]["MSK-4"] > 100.0

        assert result.verification is not None
        assert result.verification["tool"] == "verify_capacity"
        assert result.verification["ok"] is True
        assert result.verification["independent"] is True
        assert result.verification["by"] == principals["Analytics Agent"].agent_id

        assert result.resolution["tool_call"]["tool"] == "reallocate_load"
        assert result.resolution["verification"]["ok"] is True
        assert any(line.startswith("act:") for line in result.trace)
        assert any(line.startswith("verify:") for line in result.trace)

        actions = {entry.action for entry in await AuditService(session).search(limit=200)}
        assert {"tool.call", "tool.verify"} <= actions

    async def test_verifier_comes_from_registry_when_analyst_not_assigned(self, session) -> None:
        """Проверка не зависит от маршрута: аналитик из реестра проверит и без назначения."""

        principals = await build_mesh(session)
        support = await grant_submit(session, principals["Support Agent"])

        # План требует только логистику и коммуникации: аналитик в маршрут не попадёт.
        plan = (
            '{"severity": "critical", "root_cause": "перегружен хаб МСК-4", '
            '"actions": [{"title": "Перераспределить поток", '
            '"capability": "logistics_optimization"}, '
            '{"title": "Уведомить клиентов", "capability": "customer_communication"}], '
            '"required_capabilities": ["logistics_optimization", "customer_communication"], '
            '"confidence": 0.8}'
        )

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
            priority="critical",
            llm=MockLLMClient(responder=lambda prompt: plan),
        )

        assert result.resolved
        assert principals["Analytics Agent"].agent_id not in result.assignees
        assert result.tool_call is not None
        assert result.verification is not None
        assert result.verification["ok"] is True
        assert result.verification["independent"] is True
        assert result.verification["by"] == principals["Analytics Agent"].agent_id

    async def test_task_recommended_when_no_action_tool(self, session) -> None:
        """Нет инструмента под план: задача — рекомендация, а не completed."""

        principals = await build_mesh(session)
        support = await grant_submit(session, principals["Support Agent"])

        # План требует только аналитику: инструмента действия (логистика/склад)
        # нет, act пропускается — задача не должна закрываться как выполненная.
        plan = (
            '{"severity": "critical", "root_cause": "рост обращений в поддержку", '
            '"actions": [{"title": "Проанализировать обращения", '
            '"capability": "data_analysis"}], '
            '"required_capabilities": ["data_analysis"], "confidence": 0.8}'
        )

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
            priority="critical",
            llm=MockLLMClient(responder=lambda prompt: plan),
        )

        assert result.escalation is None
        assert result.resolved
        assert result.tool_call is None
        assert result.verification is None
        assert result.resolution is not None
        assert result.resolution["action_performed"] is False
        assert result.resolution["tool_call"] is None

        task = await TaskService(session).get(result.task_id)
        assert task.status == "recommended"

        actions = {entry.action for entry in await AuditService(session).search(limit=200)}
        assert "tool.call" not in actions
        assert "task.result" in actions

    async def test_audit_chain_is_valid_after_workflow(self, session) -> None:
        principals = await build_mesh(session)
        support = await grant_submit(session, principals["Support Agent"])

        await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
            priority="critical",
            llm=MockLLMClient(),
        )

        audit = AuditService(session)
        report = await audit.verify()
        assert report["ok"] is True
        assert report["checked"] >= 10
        assert report["broken_at"] is None

    async def test_resolution_stays_in_shared_context(self, session) -> None:
        principals = await build_mesh(session)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)

        # Ops в расследовании: план получает логистику, действие выполняется,
        # и в контекст уходит именно РЕШЕНИЕ (а не рекомендация).
        await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[principals["Analytics Agent"], principals["Ops Agent"]],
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


class TestAccessInheritance:
    async def test_confidential_evidence_does_not_leak_through_derived_records(
        self, session
    ) -> None:
        """Находка и решение наследуют ограничения улик, а не публикуются как '*'."""

        principals = await build_mesh(session, with_background=False)
        support = principals["Support Agent"]
        support = await grant_submit(session, support)
        ops = principals["Ops Agent"]
        analytics = principals["Analytics Agent"]

        stranger_agent, _ = await AgentService(session).register(
            AgentRegisterRequest(
                name="Stranger Agent", capabilities=["data_analysis"], role="worker"
            )
        )
        stranger = await PermissionService(session).principal(
            stranger_agent.id, stranger_agent.name, "worker"
        )

        # Конфиденциальная улика: доступна только Ops (владелец) и Analytics.
        await ContextService(session).publish(
            ops,
            ContextPublishRequest(
                content=(
                    "Аномалия: загрузка хаба МСК-4 — 118% мощности, "
                    "резерв Домодедово — 40% потока."
                ),
                category="capacity_plan",
                priority="normal",
                access_control=[ops.agent_id, analytics.agent_id],
            ),
        )

        result = await run_incident_workflow(
            session,
            incident=INCIDENT,
            reporter=support,
            investigators=[analytics, ops],
            priority="critical",
            llm=MockLLMClient(),
        )
        assert result.resolved

        contexts = ContextService(session)
        # Analytics (участник) видит и находку с деталями улики, и решение.
        hits, _ = await contexts.query(
            analytics, ContextQueryRequest(query="НАХОДКА расследование", n_results=10)
        )
        assert any("Ближайшая" in hit["content"] for hit in hits)
        hits, _ = await contexts.query(
            analytics, ContextQueryRequest(query="РЕШЕНИЕ инцидента доставка", n_results=10)
        )
        assert any(hit["content"].startswith("РЕШЕНИЕ") for hit in hits)

        # Посторонний агент не видит ни находку с деталями, ни решение.
        hits, _ = await contexts.query(
            stranger, ContextQueryRequest(query="НАХОДКА расследование", n_results=10)
        )
        assert not any("Ближайшая" in hit["content"] for hit in hits)
        hits, _ = await contexts.query(
            stranger, ContextQueryRequest(query="РЕШЕНИЕ инцидента доставка", n_results=10)
        )
        assert not any(hit["content"].startswith("РЕШЕНИЕ") for hit in hits)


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
            "act",
            "verify",
            "resolve",
        ]
        assert sequential_result.plan.severity == graph_result.plan.severity
