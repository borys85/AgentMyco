"""Жизненный цикл задач: приём, маршрутизация, результаты."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from agentmesh.core.database import utcnow
from agentmesh.core.exceptions import Conflict, Forbidden, NoCapableAgent, TaskNotFound
from agentmesh.core.security import Principal
from agentmesh.models import Agent, Task, new_id
from agentmesh.repositories.agent_repo import AgentRepository
from agentmesh.repositories.task_repo import TaskRepository
from agentmesh.schemas import TaskSubmitRequest
from agentmesh.services.audit_service import AuditService
from agentmesh.services.router_service import select_agents, summarize

Selected = list[tuple[Agent, list[str], float]]


class TaskService:
    def __init__(self, session: AsyncSession) -> None:
        self._repo = TaskRepository(session)
        self._agents = AgentRepository(session)
        self._audit = AuditService(session)

    async def submit(self, principal: Principal, payload: TaskSubmitRequest) -> Task:
        task = Task(
            id=new_id("tsk"),
            submitted_by=principal.agent_id,
            description=payload.description,
            required_capabilities=[cap.lower() for cap in payload.required_capabilities],
            priority=payload.priority,
            status="pending",
            context_refs=payload.context_refs,
        )
        await self._repo.create(task)
        await self._audit.record(
            action="task.submit",
            agent_id=principal.agent_id,
            resource_type="task",
            resource_id=task.id,
            detail={"priority": task.priority, "capabilities": task.required_capabilities},
        )
        return task

    async def get(self, task_id: str) -> Task:
        task = await self._repo.get_by_id(task_id)
        if task is None:
            raise TaskNotFound(f"Задача {task_id} не найдена")
        return task

    async def list(self, skip: int = 0, limit: int = 100) -> Sequence[Task]:
        return await self._repo.list_all(skip=skip, limit=limit)

    async def route(self, principal: Principal, task_id: str) -> tuple[Task, Selected]:
        """Назначает задачу набору агентов, покрывающему все требования."""

        task = await self.get(task_id)
        if task.status not in ("pending",):
            raise Conflict(f"Задача {task_id} уже в состоянии {task.status!r}")

        candidates = list(await self._agents.get_active())
        selected = select_agents(candidates, task.required_capabilities)
        if not selected:
            await self._audit.record(
                action="task.route",
                agent_id=principal.agent_id,
                resource_type="task",
                resource_id=task_id,
                outcome="failed",
                detail={"reason": "no_capable_agent", "required": task.required_capabilities},
            )
            raise NoCapableAgent(
                "Ни один активный агент не покрывает требования: "
                + ", ".join(task.required_capabilities)
            )

        task.status = "routed"
        task.assigned_to = selected[0][0].id
        task.assignees = [agent.id for agent, _, _ in selected]
        task.match_score = round(sum(score for _, _, score in selected) / len(selected), 4)
        await self._repo.save(task)

        await self._audit.record(
            action="task.route",
            agent_id=principal.agent_id,
            resource_type="task",
            resource_id=task_id,
            detail={"assignees": task.assignees, "match_score": task.match_score},
        )
        return task, selected

    async def start(self, principal: Principal, task_id: str) -> Task:
        task = await self.get(task_id)
        if (
            principal.agent_id not in (task.assignees or [])
            and principal.agent_id != task.assigned_to
        ):
            raise Forbidden("Задача назначена другому агенту")
        if task.status != "routed":
            raise Conflict(
                f"Задачу можно начать только из состояния 'routed' (сейчас {task.status!r})"
            )
        task.status = "in_progress"
        return await self._repo.save(task)

    async def submit_result(
        self, principal: Principal, task_id: str, status: str, result: dict
    ) -> Task:
        task = await self.get(task_id)
        if (
            principal.agent_id not in (task.assignees or [])
            and principal.agent_id != task.assigned_to
        ):
            raise Forbidden("Отчёт по задаче может прислать только назначенный агент")
        task.status = status
        task.result = {
            "by": principal.agent_id,
            "at": utcnow().isoformat(),
            **result,
        }
        await self._repo.save(task)
        await self._audit.record(
            action="task.result",
            agent_id=principal.agent_id,
            resource_type="task",
            resource_id=task_id,
            outcome=status,
        )
        return task

    @staticmethod
    def candidate_summaries(selected: Selected) -> list[dict]:
        return [
            {
                "agent": summarize(agent).model_dump(),
                "matched_capabilities": matched,
                "match_score": score,
            }
            for agent, matched, score in selected
        ]
