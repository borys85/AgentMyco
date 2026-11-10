"""Shared Context Store: публикация и семантический поиск."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agentmyco.api.dependencies import (
    ContextServiceDep,
    PrincipalDep,
    require,
)
from agentmyco.core.security import Principal
from agentmyco.schemas import (
    ContextPublishRequest,
    ContextPublishResponse,
    ContextQueryRequest,
    ContextQueryResponse,
    ContextRead,
)

router = APIRouter(prefix="/context", tags=["context"])


@router.post(
    "/publish",
    response_model=ContextPublishResponse,
    status_code=201,
    summary="Опубликовать контекст",
    description=(
        "Сохраняет фрагмент контекста в общее хранилище с вектором и метаданными. "
        "`access_control` — список agent_id, либо `role:<роль>`, либо `*`. "
        "Владелец имеет доступ к своей записи всегда."
    ),
)
async def publish_context(
    payload: ContextPublishRequest,
    service: ContextServiceDep,
    principal: Principal = Depends(require("context:publish")),
) -> ContextPublishResponse:
    record = await service.publish(principal, payload)
    return ContextPublishResponse(
        id=record.id, version=record.version, created_at=record.created_at
    )


@router.post(
    "/query",
    response_model=ContextQueryResponse,
    summary="Семантический поиск контекста",
    description=(
        "Векторный поиск по смыслу с постфильтрацией по метаданным. "
        "Права чтения применяются на уровне сервиса: записи, недоступные "
        "вызывающему, не попадают в ответ."
    ),
)
async def query_context(
    payload: ContextQueryRequest,
    service: ContextServiceDep,
    principal: Principal = Depends(require("context:read")),
) -> ContextQueryResponse:
    hits, examined = await service.query(principal, payload)
    return ContextQueryResponse(hits=hits, examined=examined)


@router.get(
    "/history/{agent_id}", response_model=list[ContextRead], summary="История контекста агента"
)
async def context_history(
    agent_id: str,
    service: ContextServiceDep,
    principal: PrincipalDep,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[ContextRead]:
    from agentmyco.core.exceptions import Forbidden

    if principal.agent_id != agent_id and not principal.is_admin:
        raise Forbidden("История контекста доступна только владельцу")
    records = await service.history(agent_id, skip=skip, limit=limit)
    return [ContextRead.model_validate(record) for record in records]


@router.get("/{context_id}", response_model=ContextRead, summary="Получить контекст по id")
async def get_context(
    context_id: str,
    service: ContextServiceDep,
    principal: PrincipalDep,
) -> ContextRead:
    return ContextRead.model_validate(await service.get(principal, context_id))


@router.delete("/{context_id}", status_code=204, summary="Удалить контекст")
async def delete_context(
    context_id: str,
    service: ContextServiceDep,
    principal: PrincipalDep,
) -> None:
    await service.delete(principal, context_id)
