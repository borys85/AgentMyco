"""LangGraph-оркестрация: «инцидент → расследование → решение» на трёх агентах.

Граф использует платформу как память и как диспетчер: контекст ищется через
Shared Context Store, исполнителя выбирает Task Router, каждый шаг попадает в
audit trail. LLM участвует только в узле «план» — в поиске и маршрутизации её
нет (ограничение ТЗ: её падение не имеет права ломать демо).

Ветки последовательные, не параллельные: один ``AsyncSession`` SQLAlchemy не
рассчитан на конкурентный доступ из нескольких корутин, а параллельный опрос
агентов всё равно пишет находки в одну сессию.

``langgraph`` — опциональная зависимость. Без неё тот же набор узлов проходит
``_run_sequential``, поэтому демо не зависит от наличия библиотеки.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, TypedDict

from sqlalchemy.ext.asyncio import AsyncSession

from agentmyco.ai.llm_client import LLMClient
from agentmyco.ai.prompts import IncidentPlan, plan_incident
from agentmyco.core.exceptions import NoCapableAgent
from agentmyco.core.security import Principal
from agentmyco.repositories.agent_repo import AgentRepository
from agentmyco.schemas import ContextPublishRequest, ContextQueryRequest, TaskSubmitRequest
from agentmyco.services.audit_service import AuditService
from agentmyco.services.context_service import ContextService
from agentmyco.services.task_service import TaskService
from agentmyco.services.tool_service import (
    VERIFY_CAPABILITIES,
    ToolResult,
    WarehouseTools,
    action_capability,
)

logger = logging.getLogger("agentmyco.ai.workflow")

try:
    from langgraph.graph import END, START, StateGraph

    LANGGRAPH_AVAILABLE = True
except ImportError:
    END = START = StateGraph = None  # type: ignore[assignment]
    LANGGRAPH_AVAILABLE = False


class IncidentState(TypedDict, total=False):
    """Состояние графа. Узлы возвращают частичные обновления, LangGraph их сливает."""

    incident: str
    category: str
    priority: str
    incident_id: str
    evidence: list[dict[str, Any]]
    plan: dict[str, Any] | None
    plan_meta: dict[str, Any]
    task_id: str
    assignees: list[str]
    resolution: dict[str, Any] | None
    escalation: str
    trace: list[str]
    # Права доступа исходного инцидента: производные записи наследуют их.
    incident_access: list[str]
    # Реальное действие исполнителя через инструмент и независимая проверка.
    tool_call: dict[str, Any] | None
    verification: dict[str, Any] | None
    actor_id: str
    # Язык диагностических строк и плана (ru/en). Должен быть объявлен в схеме,
    # иначе LangGraph отбрасывает ключ при слиянии состояния.
    lang: str


@dataclass(slots=True)
class WorkflowDeps:
    """Внешний мир графа: сессия, актёры, LLM."""

    session: AsyncSession
    reporter: Principal
    investigators: tuple[Principal, ...]
    capabilities: dict[str, list[str]]
    llm: LLMClient | None = None
    tools: WarehouseTools | None = None


@dataclass(slots=True)
class WorkflowResult:
    """Итог прогона: план, задача, цепочка шагов и откуда взялся план."""

    incident_context_id: str
    evidence: list[dict[str, Any]]
    plan: IncidentPlan | None
    plan_source: str
    degraded: bool
    llm_error: str | None
    task_id: str | None
    assignees: list[str]
    resolution: dict[str, Any] | None
    escalation: str | None
    trace: list[str]
    engine: str
    tool_call: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None

    @property
    def resolved(self) -> bool:
        return self.resolution is not None


class _Nodes:
    """Узлы графа. Каждый принимает состояние, возвращает частичное обновление."""

    def __init__(self, deps: WorkflowDeps) -> None:
        self._deps = deps
        self._contexts = ContextService(deps.session)
        self._tasks = TaskService(deps.session)
        self._audit = AuditService(deps.session)
        self._llm = deps.llm
        self._tools = deps.tools or WarehouseTools()

    async def intake(self, state: IncidentState) -> dict[str, Any]:
        """Инцидент публикуется в общий контекст — с этого момента он виден всем."""

        record = await self._contexts.publish(
            self._deps.reporter,
            ContextPublishRequest(
                content=state["incident"],
                category=state["category"],
                priority=state["priority"],
                access_control=_incident_access(state),
            ),
        )
        return {
            "incident_id": record.id,
            "trace": _traced(
                state,
                _msg(
                    state,
                    f"intake: инцидент опубликован в контекст {record.id}",
                    f"intake: incident published to context {record.id}",
                ),
            ),
        }

    async def investigate(self, state: IncidentState) -> dict[str, Any]:
        """Агенты ищут по смыслу и публикуют находки: следующий видит уже накопленное."""

        trace = list(state.get("trace", []))
        evidence = list(state.get("evidence", []))
        incident_id = state.get("incident_id", "")
        seen = {str(item.get("context_id")) for item in evidence}

        for investigator in self._deps.investigators:
            hits, examined = await self._contexts.query(
                investigator,
                ContextQueryRequest(query=state["incident"], n_results=5),
            )
            found: list[dict[str, Any]] = []
            for hit in hits:
                if hit["id"] == incident_id or hit["id"] in seen:
                    continue
                seen.add(hit["id"])
                author = str(hit["metadata"].get("agent_id", ""))
                found.append(
                    {
                        "context_id": hit["id"],
                        "author": author,
                        "author_capabilities": self._deps.capabilities.get(author, []),
                        "content": hit["content"],
                        "distance": hit["distance"],
                        "found_by": investigator.name,
                    }
                )
            evidence.extend(found)

            # Находка наследует ограничения доступа найденных источников:
            # конфиденциальная улика не становится публичной через пересказ.
            finding_access = await self._inherited_access(
                [item["context_id"] for item in found], state
            )

            # Находка возвращается в shared context: знание остаётся в сети,
            # а не в памяти одного расследователя.
            if state.get("lang") == "en":
                note = f"FINDING by {investigator.name}: {len(found)} relevant records"
                if found:
                    note += f". Closest: {found[0]['content'][:120]}"
            else:
                note = f"НАХОДКА {investigator.name}: {len(found)} релевантных записей"
                if found:
                    note += f". Ближайшая: {found[0]['content'][:120]}"
            await self._contexts.publish(
                investigator,
                ContextPublishRequest(
                    content=note,
                    category="investigation",
                    priority=state.get("priority", "normal"),
                    access_control=finding_access,
                ),
            )
            trace.append(
                _msg(
                    state,
                    f"investigate: {investigator.name} — {len(found)} находок "
                    f"из {examined} просмотренных",
                    f"investigate: {investigator.name} — {len(found)} findings "
                    f"out of {examined} examined",
                )
            )

        return {"evidence": evidence, "trace": trace}

    async def plan(self, state: IncidentState) -> dict[str, Any]:
        """Единственный узел, где работает LLM."""

        client = self._llm
        if client is None:
            from agentmyco.ai.llm_client import get_llm_client

            client = get_llm_client()

        available = sorted(
            {
                capability.lower()
                for capabilities in self._deps.capabilities.values()
                for capability in capabilities
            }
        )
        plan, response = await plan_incident(
            client,
            incident=state["incident"],
            priority=state.get("priority", "critical"),
            evidence=state.get("evidence", []),
            available_capabilities=available,
            lang=state.get("lang", "ru"),
        )
        not_defined = "не определены" if state.get("lang") != "en" else "not defined"
        capabilities_text = ", ".join(plan.required_capabilities) or not_defined
        trace = list(state.get("trace", []))
        trace.append(
            _msg(
                state,
                f"plan: severity={plan.severity}, нужны компетенции [{capabilities_text}], "
                f"источник плана={plan.grounded_by}, LLM={response.source}, "
                f"уверенность={plan.confidence:.2f}",
                f"plan: severity={plan.severity}, required capabilities [{capabilities_text}], "
                f"plan source={plan.grounded_by}, LLM={response.source}, "
                f"confidence={plan.confidence:.2f}",
            )
        )
        return {
            "plan": plan.model_dump(mode="json"),
            "plan_meta": {
                "backend": response.backend,
                "model": response.model,
                "degraded": response.degraded,
                "error": response.error,
            },
            "trace": trace,
        }

    async def route(self, state: IncidentState) -> dict[str, Any]:
        """Задачу создаёт и маршрутизирует платформа: роутер решает, кто исполнитель."""

        plan = IncidentPlan.model_validate(state["plan"])
        reporter = self._deps.reporter

        if not plan.required_capabilities:
            return {
                "escalation": _msg(
                    state,
                    "план не содержит компетенций, которые есть у зарегистрированных "
                    "агентов — маршрутизировать задачу нечем",
                    "the plan has no capabilities held by registered agents — "
                    "there is nothing to route the task to",
                ),
                "trace": _traced(
                    state, _msg(state, "route: план не маршрутизируем", "route: plan not routable")
                ),
            }

        if not reporter.can("tasks:submit"):
            # Права проверяются на границе API; в оркестрации мы их не обходим.
            return {
                "escalation": _msg(
                    state,
                    f"у агента {reporter.name} нет права tasks:submit — "
                    "координатор не может поставить задачу",
                    f"agent {reporter.name} lacks the tasks:submit right — "
                    "the coordinator cannot assign the task",
                ),
                "trace": _traced(
                    state,
                    _msg(
                        state,
                        "route: отказ RBAC (нет tasks:submit)",
                        "route: RBAC denied (no tasks:submit)",
                    ),
                ),
            }

        task = await self._tasks.submit(
            reporter,
            TaskSubmitRequest(
                description=_msg(
                    state,
                    f"Реагирование на инцидент: {plan.root_cause}",
                    f"Incident response: {plan.root_cause}",
                ),
                required_capabilities=plan.required_capabilities,
                priority=plan.task_priority,
                context_refs=_context_refs(state),
            ),
        )

        try:
            routed, selected = await self._tasks.route(reporter, task.id)
        except NoCapableAgent as error:
            return {
                "task_id": task.id,
                "escalation": error.message,
                "trace": _traced(
                    state,
                    _msg(
                        state,
                        f"route: ни один агент не покрыл требования ({error})",
                        f"route: no agent covered the requirements ({error})",
                    ),
                ),
            }

        assignment = ", ".join(
            f"{agent.name}({', '.join(matched)})" for agent, matched, _ in selected
        )
        return {
            "task_id": routed.id,
            "assignees": list(routed.assignees or []),
            "trace": _traced(
                state,
                _msg(
                    state,
                    f"route: задача {routed.id} назначена {assignment}, "
                    f"score={routed.match_score:.2f}",
                    f"route: task {routed.id} assigned to {assignment}, "
                    f"score={routed.match_score:.2f}",
                ),
            ),
        }

    async def act(self, state: IncidentState) -> dict[str, Any]:
        """Исполнитель выполняет реальное действие через инструмент.

        Инструмент подбирается по компетенциям плана: для логистики это
        перераспределение потока между хабами. Результат — фактическое изменение
        состояния демонстрационной среды (загрузка «до/после»), а не текст отчёта.
        """

        assignees = state.get("assignees") or []
        plan = IncidentPlan.model_validate(state["plan"])
        required = [action.capability for action in plan.actions if action.capability]
        required.extend(plan.required_capabilities)
        capability = action_capability(required)
        if capability is None:
            return {
                "trace": _traced(
                    state,
                    _msg(
                        state,
                        "act: для плана нет инструмента — шаг пропущен",
                        "act: no tool for the plan — step skipped",
                    ),
                )
            }

        actor = self._assignee_with(capability, assignees)
        if actor is None:
            return {
                "trace": _traced(
                    state,
                    _msg(
                        state,
                        f"act: среди исполнителей нет компетенции {capability} — шаг пропущен",
                        f"act: no assignee holds capability {capability} — step skipped",
                    ),
                )
            }

        task_id = state.get("task_id")
        task = await self._tasks.get(task_id)
        if task.status == "routed":
            await self._tasks.start(actor, task_id)

        result = self._tools.reallocate_load()
        await self._audit.record(
            action="tool.call",
            agent_id=actor.agent_id,
            resource_type="tool",
            resource_id=result.tool,
            outcome="success" if result.ok else "failed",
            detail={**result.arguments, "ok": result.ok, "detail": result.detail},
        )
        before = result.detail.get("before", {})
        after = result.detail.get("after", {})
        args_text = _tool_args_text(result)
        return {
            "actor_id": actor.agent_id,
            "tool_call": {**result.to_dict(), "by": actor.agent_id, "by_name": actor.name},
            "trace": _traced(
                state,
                _msg(
                    state,
                    f"act: {actor.name} вызвал инструмент {result.tool}({args_text}): "
                    f"{_hubs_text(before)} -> {_hubs_text(after)}",
                    f"act: {actor.name} called tool {result.tool}({args_text}): "
                    f"{_hubs_text(before)} -> {_hubs_text(after)}",
                ),
            ),
        }

    async def verify(self, state: IncidentState) -> dict[str, Any]:
        """Независимая проверка результата действия — другим агентом, если есть."""

        tool_call = state.get("tool_call")
        if not tool_call:
            return {
                "trace": _traced(
                    state,
                    _msg(
                        state,
                        "verify: проверять нечего — инструмент не вызывался",
                        "verify: nothing to verify — no tool was called",
                    ),
                )
            }

        assignees = state.get("assignees") or []
        actor_id = state.get("actor_id", "")
        verifier = self._verifier_for(actor_id, assignees)
        independent = verifier is not None and verifier.agent_id != actor_id

        result = self._tools.verify_capacity()
        await self._audit.record(
            action="tool.verify",
            agent_id=verifier.agent_id if verifier else self._deps.reporter.agent_id,
            resource_type="tool",
            resource_id=result.tool,
            outcome="success" if result.ok else "failed",
            detail={"ok": result.ok, "detail": result.detail, "independent": independent},
        )
        who = verifier.name if verifier else _msg(state, "платформа", "platform")
        hubs = result.detail.get("hubs", {})
        status = "ok" if result.ok else "FAILED"
        verification = {
            **result.to_dict(),
            "by": verifier.agent_id if verifier else "platform",
            "by_name": verifier.name if verifier else "platform",
            "independent": independent,
        }
        update: dict[str, Any] = {
            "verification": verification,
            "trace": _traced(
                state,
                _msg(
                    state,
                    f"verify: {who} проверил {result.tool} — {status} "
                    f"({_hubs_text(hubs)}, лимит {result.detail.get('limit', 100)}%)",
                    f"verify: {who} checked {result.tool} — {status} "
                    f"({_hubs_text(hubs)}, limit {result.detail.get('limit', 100)}%)",
                ),
            ),
        }
        if not result.ok:
            update["escalation"] = _msg(
                state,
                "действие не прошло проверку: перегруженные хабы "
                f"{result.detail.get('overloaded')}",
                f"action failed verification: overloaded hubs {result.detail.get('overloaded')}",
            )
        return update

    async def resolve(self, state: IncidentState) -> dict[str, Any]:
        """Исполнитель закрывает задачу после проверки; решение — в контекст."""

        assignees = state.get("assignees") or []
        actor_id = state.get("actor_id")
        executor = self._principal_by_id(actor_id) if actor_id else None
        if executor is None:
            executor = self._executor_for(assignees)
        if executor is None:
            return {
                "escalation": _msg(
                    state,
                    f"задача {state.get('task_id')} назначена агенту вне рабочей группы "
                    f"({', '.join(assignees) or '—'}) — отчёт прислать некому",
                    f"task {state.get('task_id')} was assigned to an agent outside the working "
                    f"group ({', '.join(assignees) or '—'}) — nobody to send the report to",
                ),
                "trace": _traced(
                    state,
                    _msg(
                        state,
                        "resolve: исполнитель недоступен оркестратору",
                        "resolve: executor unavailable to the orchestrator",
                    ),
                ),
            }

        plan = IncidentPlan.model_validate(state["plan"])
        task_id = state.get("task_id")
        task = await self._tasks.get(task_id)
        if task.status == "routed":
            await self._tasks.start(executor, task_id)

        tool_call = state.get("tool_call")
        verification = state.get("verification") or {}
        action_performed = tool_call is not None
        payload = {
            "severity": plan.severity,
            "root_cause": plan.root_cause,
            "actions": [action.model_dump(mode="json") for action in plan.actions],
            "hypotheses": plan.hypotheses,
            "tool_call": tool_call,
            "verification": verification or None,
            "action_performed": action_performed,
        }

        if tool_call is None:
            # Действие выполнить нечем (нет инструмента или исполнителя с
            # компетенцией): это сформированная рекомендация, а не выполненный
            # инцидент. Задача не закрывается как completed — статус честно
            # отражает исход, рекомендация публикуется в контекст.
            finished = await self._tasks.submit_result(executor, task_id, "recommended", payload)
            source_ids = [state.get("incident_id", "")]
            source_ids.extend(str(item.get("context_id")) for item in state.get("evidence", []))
            resolution_access = await self._inherited_access(source_ids, state)
            actions_text = "; ".join(action.title for action in plan.actions[:3])
            await self._contexts.publish(
                executor,
                ContextPublishRequest(
                    content=_msg(
                        state,
                        f"РЕКОМЕНДАЦИЯ по инциденту {state.get('incident_id')}: "
                        f"{plan.root_cause} — действие не выполнялось (нет инструмента), "
                        "план для оператора: " + actions_text,
                        f"RECOMMENDATION for incident {state.get('incident_id')}: "
                        f"{plan.root_cause} — no action performed (no tool), operator plan: "
                        + actions_text,
                    ),
                    category="resolution",
                    priority=state.get("priority", "normal"),
                    access_control=resolution_access,
                ),
            )
            return {
                "resolution": finished.result,
                "trace": _traced(
                    state,
                    _msg(
                        state,
                        f"resolve: {executor.name} сформировал рекомендацию по задаче "
                        f"{finished.id} (recommended, действие не выполнялось)",
                        f"resolve: {executor.name} formed a recommendation for task "
                        f"{finished.id} (recommended, no action performed)",
                    ),
                ),
            }

        if verification and not verification.get("ok"):
            # Действие не подтверждено проверкой: задачу не закрываем как успех.
            finished = await self._tasks.submit_result(executor, task_id, "failed", payload)
            return {
                "resolution": None,
                "escalation": _msg(
                    state,
                    f"задача {task_id} не прошла проверку результата",
                    f"task {task_id} failed result verification",
                ),
                "trace": _traced(
                    state,
                    _msg(
                        state,
                        f"resolve: {executor.name} закрыл задачу {finished.id} (failed)",
                        f"resolve: {executor.name} closed task {finished.id} (failed)",
                    ),
                ),
            }

        finished = await self._tasks.submit_result(executor, task_id, "completed", payload)

        # Решение публикуется, чтобы следующий инцидент стартовал уже с этим знанием.
        # Права наследуются от инцидента и всех улик: решение не может быть
        # доступнее данных, на которых оно основано.
        evidence = state.get("evidence", [])
        source_ids = [state.get("incident_id", "")]
        source_ids.extend(str(item.get("context_id")) for item in evidence)
        resolution_access = await self._inherited_access(source_ids, state)
        actions_text = "; ".join(action.title for action in plan.actions[:3])
        await self._contexts.publish(
            executor,
            ContextPublishRequest(
                content=_msg(
                    state,
                    f"РЕШЕНИЕ инцидента {state.get('incident_id')}: {plan.root_cause} — "
                    "выполнено: " + actions_text,
                    f"RESOLUTION of incident {state.get('incident_id')}: {plan.root_cause} — "
                    "done: " + actions_text,
                ),
                category="resolution",
                priority=state.get("priority", "normal"),
                access_control=resolution_access,
            ),
        )
        return {
            "resolution": finished.result,
            "trace": _traced(
                state,
                _msg(
                    state,
                    f"resolve: {executor.name} закрыл задачу {finished.id} (completed)",
                    f"resolve: {executor.name} completed task {finished.id} (completed)",
                ),
            ),
        }

    async def escalate(self, state: IncidentState) -> dict[str, Any]:
        """Эскалация — не авария, а зафиксированный исход: причина видна в контексте."""

        reason = state.get("escalation") or _msg(state, "неизвестная причина", "unknown reason")
        await self._contexts.publish(
            self._deps.reporter,
            ContextPublishRequest(
                content=_msg(state, f"ЭСКАЛАЦИЯ: {reason}", f"ESCALATION: {reason}"),
                category="escalation",
                priority=state.get("priority", "critical"),
                access_control=_incident_access(state),
            ),
        )
        return {"trace": _traced(state, f"escalate: {reason}")}

    def _executor_for(self, assignees: Sequence[str]) -> Principal | None:
        known = {principal.agent_id: principal for principal in self._known_principals()}
        for agent_id in assignees:
            if agent_id in known:
                return known[agent_id]
        return None

    def _principal_by_id(self, agent_id: str) -> Principal | None:
        for principal in self._known_principals():
            if principal.agent_id == agent_id:
                return principal
        return None

    def _assignee_with(self, capability: str, assignees: Sequence[str]) -> Principal | None:
        for agent_id in assignees:
            principal = self._principal_by_id(agent_id)
            if principal is None:
                continue
            if capability in self._deps.capabilities.get(agent_id, []):
                return principal
        return None

    def _assignee_with_any(
        self, capabilities: Sequence[str], assignees: Sequence[str]
    ) -> Principal | None:
        wanted = set(capabilities)
        for agent_id in assignees:
            principal = self._principal_by_id(agent_id)
            if principal is None:
                continue
            if wanted & set(self._deps.capabilities.get(agent_id, [])):
                return principal
        return None

    def _verifier_for(self, actor_id: str, assignees: Sequence[str]) -> Principal | None:
        """Независимый проверяющий: назначенный аналитик, иначе любой агент реестра.

        Проверка не должна зависеть от того, попал ли аналитик в маршрут: если
        среди назначенных его нет, берём зарегистрированного агента с
        компетенциями анализа. Так «второе мнение» есть всегда, пока в реестре
        есть хоть один аналитик.
        """

        assigned = self._assignee_with_any(VERIFY_CAPABILITIES, assignees)
        if assigned is not None and assigned.agent_id != actor_id:
            return assigned
        wanted = set(VERIFY_CAPABILITIES)
        for principal in self._known_principals():
            if principal.agent_id == actor_id:
                continue
            if wanted & set(self._deps.capabilities.get(principal.agent_id, [])):
                return principal
        return None

    async def _inherited_access(
        self, context_ids: Sequence[str], state: IncidentState
    ) -> list[str]:
        """Пересечение прав источников; пустой набор источников — права инцидента."""

        ids = [context_id for context_id in context_ids if context_id]
        controls = await self._contexts.access_controls(ids) if ids else {}
        if not controls:
            return _incident_access(state)
        return _intersect_access(*controls.values())

    def _known_principals(self) -> tuple[Principal, ...]:
        return (*self._deps.investigators, self._deps.reporter)


def _incident_access(state: IncidentState) -> list[str]:
    return list(state.get("incident_access") or ["*"])


def _intersect_access(*controls: Sequence[str]) -> list[str]:
    """Пересечение прав доступа: производная запись не доступнее источников.

    ``"*"`` — публичный доступ; пересечение ``["*"]`` и ``X`` даёт ``X``.
    Семантика ``role:<роль>`` сужается до литералов, общих для всех источников:
    это может только сузить доступ, но никогда не расширить его.
    """

    result: set[str] | None = None
    for control in controls:
        items = set(control or [])
        if result is None or "*" in result:
            result = items
        elif "*" in items:
            continue
        else:
            result &= items
    return sorted(result) if result else []


def _hubs_text(hubs: dict[str, Any]) -> str:
    return ", ".join(f"{name} {load}%" for name, load in hubs.items())


def _tool_args_text(result: ToolResult) -> str:
    source = result.arguments.get("source", "?")
    target = result.arguments.get("target", "?")
    share = result.arguments.get("share", 0)
    return f"{source} -> {target}, {int(round(float(share) * 100))}%"


def _context_refs(state: IncidentState) -> list[str]:
    refs = [state["incident_id"]] if state.get("incident_id") else []
    refs.extend(str(item.get("context_id")) for item in state.get("evidence", []))
    return refs[:8]


def _traced(state: IncidentState, message: str) -> list[str]:
    return [*state.get("trace", []), message]


def _msg(state: IncidentState, ru: str, en: str) -> str:
    """Диагностическая строка на языке прогона (``lang`` в состоянии, по умолчанию ru)."""
    return en if state.get("lang") == "en" else ru


def _build_graph(nodes: _Nodes) -> Any:
    """Компилирует граф LangGraph (вызывается только когда библиотека установлена)."""

    graph = StateGraph(IncidentState)
    graph.add_node("intake", nodes.intake)
    graph.add_node("investigate", nodes.investigate)
    graph.add_node("plan", nodes.plan)
    graph.add_node("route", nodes.route)
    graph.add_node("act", nodes.act)
    graph.add_node("verify", nodes.verify)
    graph.add_node("resolve", nodes.resolve)
    graph.add_node("escalate", nodes.escalate)

    graph.add_edge(START, "intake")
    graph.add_edge("intake", "investigate")
    graph.add_edge("investigate", "plan")
    graph.add_edge("plan", "route")
    graph.add_conditional_edges(
        "route",
        lambda state: "escalate" if state.get("escalation") else "act",
        {"act": "act", "escalate": "escalate"},
    )
    graph.add_edge("act", "verify")
    graph.add_edge("verify", "resolve")
    graph.add_conditional_edges(
        "resolve",
        lambda state: "escalate" if state.get("escalation") else END,
        {"escalate": "escalate", END: END},
    )
    graph.add_edge("escalate", END)
    return graph.compile()


async def _run_sequential(initial: IncidentState, nodes: _Nodes) -> IncidentState:
    """Тот же обход узлов без LangGraph: чтобы демо не зависело от зависимости."""

    state: dict[str, Any] = dict(initial)
    for step in ("intake", "investigate", "plan", "route"):
        state.update(await getattr(nodes, step)(state))
    if state.get("escalation"):
        state.update(await nodes.escalate(state))
        return state  # type: ignore[return-value]
    for step in ("act", "verify", "resolve"):
        state.update(await getattr(nodes, step)(state))
    if state.get("escalation"):
        state.update(await nodes.escalate(state))
    return state  # type: ignore[return-value]


async def run_incident_workflow(
    session: AsyncSession,
    *,
    incident: str,
    reporter: Principal,
    investigators: Sequence[Principal],
    priority: str = "critical",
    category: str = "incident",
    llm: LLMClient | None = None,
    lang: str = "ru",
    access_control: Sequence[str] | None = None,
    tools: WarehouseTools | None = None,
) -> WorkflowResult:
    """Прогоняет контур «инцидент → расследование → решение».

    Исключений не поднимает: отсутствие исполнителя или сбой LLM превращаются в
    эскалацию/фолбэк и видны в ``trace``. Именно поэтому граф можно показывать
    жюри на машине без Ollama.
    """

    capabilities = {
        agent.id: [str(capability).lower() for capability in agent.capabilities]
        for agent in await AgentRepository(session).get_all(limit=1000)
    }

    nodes = _Nodes(
        WorkflowDeps(
            session=session,
            reporter=reporter,
            investigators=tuple(investigators),
            capabilities=capabilities,
            llm=llm,
            tools=tools,
        )
    )

    initial: IncidentState = {
        "incident": incident,
        "category": category,
        "priority": priority,
        "evidence": [],
        "plan": None,
        "plan_meta": {},
        "assignees": [],
        "trace": [],
        "incident_access": list(access_control) if access_control is not None else ["*"],
        "lang": lang,
    }

    if LANGGRAPH_AVAILABLE:
        state: IncidentState = await _build_graph(nodes).ainvoke(initial)
        engine = "langgraph"
    else:
        logger.warning("langgraph не установлена — узлы идут последовательно")
        state = await _run_sequential(initial, nodes)
        engine = "sequential"

    plan = IncidentPlan.model_validate(state["plan"]) if state.get("plan") else None
    meta = state.get("plan_meta") or {}
    escalation = state.get("escalation")

    await AuditService(session).record(
        action="workflow.incident",
        agent_id=reporter.agent_id,
        resource_type="workflow",
        resource_id=state.get("incident_id"),
        outcome="escalated" if escalation else "success",
        detail={
            "engine": engine,
            "severity": plan.severity if plan else None,
            "grounded_by": plan.grounded_by if plan else None,
            "llm_backend": meta.get("backend"),
            "degraded": bool(meta.get("degraded")),
            "task_id": state.get("task_id"),
            "assignees": state.get("assignees", []),
            "evidence_count": len(state.get("evidence", [])),
            "escalation": escalation,
            "tool": (state.get("tool_call") or {}).get("tool"),
            "verified": (state.get("verification") or {}).get("ok"),
        },
    )

    return WorkflowResult(
        incident_context_id=state.get("incident_id", ""),
        evidence=list(state.get("evidence", [])),
        plan=plan,
        plan_source=str(meta.get("backend", "unknown")),
        degraded=bool(meta.get("degraded")),
        llm_error=meta.get("error"),
        task_id=state.get("task_id"),
        assignees=list(state.get("assignees", [])),
        resolution=state.get("resolution"),
        escalation=escalation,
        trace=list(state.get("trace", [])),
        engine=engine,
        tool_call=state.get("tool_call"),
        verification=state.get("verification"),
    )
