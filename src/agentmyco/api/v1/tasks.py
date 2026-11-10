"""Task Router: приём задач, маршрутизация, отчёты о результатах."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agentmyco.api.dependencies import TaskServiceDep, require
from agentmyco.core.security import Principal
from agentmyco.schemas import (
    TaskRead,
    TaskResultRequest,
    TaskRouteResponse,
    TaskSubmitRequest,
)

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.post(
    "/submit",
    response_model=TaskRead,
    status_code=201,
    summary="Поставить задачу",
    description=(
        "Задача описывается требуемыми возможностями, а не именем агента: "
        "кому её выполнять, решает роутер."
    ),
)
async def submit_task(
    payload: TaskSubmitRequest,
    service: TaskServiceDep,
    principal: Principal = Depends(require("tasks:submit")),
) -> TaskRead:
    task = await service.submit(principal, payload)
    return TaskRead.model_validate(task)


@router.get("", response_model=list[TaskRead], summary="Список задач")
async def list_tasks(
    service: TaskServiceDep,
    principal: Principal = Depends(require("tasks:read")),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[TaskRead]:
    return [TaskRead.model_validate(task) for task in await service.list(skip=skip, limit=limit)]


@router.get("/{task_id}", response_model=TaskRead, summary="Карточка задачи")
async def get_task(
    task_id: str,
    service: TaskServiceDep,
    principal: Principal = Depends(require("tasks:read")),
) -> TaskRead:
    return TaskRead.model_validate(await service.get(task_id))


@router.post(
    "/{task_id}/route",
    response_model=TaskRouteResponse,
    summary="Назначить задачу агентам",
    description=(
        "Жадный подбор минимального набора активных агентов, который полностью "
        "покрывает требуемые возможности, с учётом их загрузки. Если покрытие "
        "невозможно — 422 no_capable_agent."
    ),
)
async def route_task(
    task_id: str,
    service: TaskServiceDep,
    principal: Principal = Depends(require("tasks:submit")),
) -> TaskRouteResponse:
    task, selected = await service.route(principal, task_id)
    return TaskRouteResponse(
        task_id=task.id,
        status=task.status,
        assigned_to=task.assigned_to or "",
        assignees=list(task.assignees or []),
        match_score=task.match_score or 0.0,
        candidates=service.candidate_summaries(selected),
    )


@router.post("/{task_id}/start", response_model=TaskRead, summary="Начать выполнение задачи")
async def start_task(
    task_id: str,
    service: TaskServiceDep,
    principal: Principal = Depends(require("tasks:result")),
) -> TaskRead:
    return TaskRead.model_validate(await service.start(principal, task_id))


@router.post("/{task_id}/result", response_model=TaskRead, summary="Отправить результат задачи")
async def submit_result(
    task_id: str,
    payload: TaskResultRequest,
    service: TaskServiceDep,
    principal: Principal = Depends(require("tasks:result")),
) -> TaskRead:
    task = await service.submit_result(principal, task_id, payload.status, payload.result)
    return TaskRead.model_validate(task)
