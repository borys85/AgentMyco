"""RBAC Permission Layer: выдача, отзыв и проверка прав."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from agentmesh.api.dependencies import PermissionServiceDep, require
from agentmesh.config import get_settings
from agentmesh.core.exceptions import Conflict
from agentmesh.core.security import Principal
from agentmesh.schemas import (
    PermissionGrantRequest,
    PermissionsRead,
    PermissionValidateRequest,
    PermissionValidateResponse,
)

router = APIRouter(prefix="/permissions", tags=["permissions"])


@router.post(
    "/grant",
    response_model=PermissionsRead,
    status_code=201,
    summary="Выдать право агенту",
)
async def grant_permission(
    payload: PermissionGrantRequest,
    service: PermissionServiceDep,
    principal: Principal = Depends(require("permissions:manage")),
) -> PermissionsRead:
    allowed = set(get_settings().permissions)
    if payload.permission not in allowed:
        raise Conflict(
            f"Неизвестное право {payload.permission!r}. Доступны: {', '.join(sorted(allowed))}"
        )
    await service.grant(payload.agent_id, payload.permission, granted_by=principal.agent_id)
    return PermissionsRead(
        agent_id=payload.agent_id, permissions=await service.permissions_of(payload.agent_id)
    )


@router.delete(
    "/{agent_id}/{permission}",
    response_model=PermissionsRead,
    summary="Отозвать право",
)
async def revoke_permission(
    agent_id: str,
    permission: str,
    service: PermissionServiceDep,
    _: Principal = Depends(require("permissions:manage")),
) -> PermissionsRead:
    await service.revoke(agent_id, permission)
    return PermissionsRead(agent_id=agent_id, permissions=await service.permissions_of(agent_id))


@router.get("/{agent_id}", response_model=PermissionsRead, summary="Права агента")
async def get_permissions(
    agent_id: str,
    service: PermissionServiceDep,
    _: Principal = Depends(require("agents:read")),
) -> PermissionsRead:
    return PermissionsRead(agent_id=agent_id, permissions=await service.permissions_of(agent_id))


@router.post(
    "/validate",
    response_model=PermissionValidateResponse,
    summary="Проверить наличие права",
)
async def validate_permission(
    payload: PermissionValidateRequest,
    service: PermissionServiceDep,
    _: Principal = Depends(require("agents:read")),
) -> PermissionValidateResponse:
    return PermissionValidateResponse(
        agent_id=payload.agent_id,
        permission=payload.permission,
        allowed=await service.validate(payload.agent_id, payload.permission),
    )
