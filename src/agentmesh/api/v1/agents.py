"""Agent Registry: регистрация, discovery, heartbeat."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agentmesh.api.dependencies import (
    AgentServiceDep,
    AuditServiceDep,
    PermissionServiceDep,
    PrincipalDep,
    require,
    require_admin_or,
)
from agentmesh.core.security import Principal
from agentmesh.schemas import (
    AgentRead,
    AgentRegisterRequest,
    AgentRegisterResponse,
    DiscoveryResult,
)

router = APIRouter(prefix="/agents", tags=["agents"])


@router.post(
    "/register",
    response_model=AgentRegisterResponse,
    status_code=201,
    summary="Зарегистрировать агента",
    description=(
        "Создаёт агента с его возможностями, выдаёт API-ключ и применяет базовый "
        "набор прав по роли. Ключ возвращается один раз — восстановить его нельзя."
    ),
)
async def register_agent(
    payload: AgentRegisterRequest,
    service: AgentServiceDep,
    audit: AuditServiceDep,
    _: Principal = Depends(require_admin_or("agents:register")),
) -> AgentRegisterResponse:
    agent, api_key = await service.register(payload)
    await audit.record(
        action="agent.register",
        agent_id=agent.id,
        resource_type="agent",
        resource_id=agent.id,
        detail={"name": agent.name, "role": agent.role, "capabilities": agent.capabilities},
    )
    return AgentRegisterResponse(agent=AgentRead.model_validate(agent), api_key=api_key)


@router.get("", response_model=list[AgentRead], summary="Список агентов")
async def list_agents(
    service: AgentServiceDep,
    _: Principal = Depends(require("agents:read")),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    active_only: bool = False,
) -> list[AgentRead]:
    agents = await service.list(skip=skip, limit=limit, active_only=active_only)
    return [AgentRead.model_validate(agent) for agent in agents]


@router.get(
    "/discover",
    response_model=list[DiscoveryResult],
    summary="Поиск агентов по возможностям",
)
async def discover_agents(
    service: AgentServiceDep,
    _: Principal = Depends(require("agents:read")),
    capabilities: list[str] = Query(description="Требуемые возможности, например data_analysis"),
    load_threshold: float = Query(default=1.0, ge=0, le=1),
) -> list[DiscoveryResult]:
    if not capabilities:
        return []
    return await service.discover(capabilities, load_threshold=load_threshold)


@router.get("/{agent_id}", response_model=AgentRead, summary="Карточка агента")
async def get_agent(
    agent_id: str,
    service: AgentServiceDep,
    _: Principal = Depends(require("agents:read")),
) -> AgentRead:
    return AgentRead.model_validate(await service.get(agent_id))


@router.post("/{agent_id}/heartbeat", response_model=AgentRead, summary="Heartbeat агента")
async def heartbeat(
    agent_id: str,
    service: AgentServiceDep,
    principal: PrincipalDep,
    current_load: float | None = Query(default=None, ge=0, le=1),
) -> AgentRead:
    if principal.agent_id != agent_id and not principal.is_admin:
        from agentmesh.core.exceptions import Forbidden

        raise Forbidden("Heartbeat может отправлять только сам агент")
    return AgentRead.model_validate(await service.heartbeat(agent_id, current_load))


@router.delete("/{agent_id}", response_model=AgentRead, summary="Деактивировать агента")
async def deactivate_agent(
    agent_id: str,
    service: AgentServiceDep,
    audit: AuditServiceDep,
    _: Principal = Depends(require_admin_or("permissions:manage")),
) -> AgentRead:
    agent = await service.deactivate(agent_id)
    await audit.record(
        action="agent.deactivate",
        resource_type="agent",
        resource_id=agent_id,
    )
    return AgentRead.model_validate(agent)


@router.get("/{agent_id}/permissions", response_model=list[str], summary="Права агента")
async def agent_permissions(
    agent_id: str,
    service: PermissionServiceDep,
    _: Principal = Depends(require("agents:read")),
) -> list[str]:
    return await service.permissions_of(agent_id)
