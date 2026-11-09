"""FastAPI-зависимости: сессия БД, аутентификация по API-ключу, проверка прав."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from agentmesh.config import Settings, get_settings
from agentmesh.core.database import get_session
from agentmesh.core.exceptions import Forbidden, Unauthorized
from agentmesh.core.security import Principal, hash_secret, parse_api_key
from agentmesh.services.agent_service import AgentService
from agentmesh.services.audit_service import AuditService
from agentmesh.services.context_service import ContextService
from agentmesh.services.permission_service import PermissionService
from agentmesh.services.task_service import TaskService

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


async def get_admin_api_key(settings: SettingsDep) -> str:
    """Admin-ключ для bootstrap-операций (регистрация, выдача прав).

    В демо-режиме имеет значение по умолчанию, чтобы сценарий запускался без
    ручной настройки; для продакшена задаётся через ``ADMIN_API_KEY``.
    """

    if not settings.admin_api_key:
        raise Unauthorized("ADMIN_API_KEY не настроен — bootstrap-операции недоступны")
    return settings.admin_api_key


async def get_principal(
    session: SessionDep,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    admin_api_key: Annotated[str, Depends(get_admin_api_key)] = "",
) -> Principal:
    """Извлекает вызывающего из ``X-API-Key`` (или ``Authorization: Bearer ...``)."""

    api_key = x_api_key or (
        authorization.removeprefix("Bearer ").strip() if authorization else None
    )
    if not api_key:
        raise Unauthorized("Требуется API-ключ в заголовке X-API-Key")

    if api_key == admin_api_key:
        return Principal(
            agent_id="admin", name="admin", role="admin", permissions=set(), is_admin=True
        )

    agent_id, secret = parse_api_key(api_key)
    # 401 вместо 404: существование agent_id не должно различаться наружу.
    agent = await AgentService(session).get_by_id(agent_id)
    if agent is None or agent.api_key_hash != hash_secret(secret):
        raise Unauthorized("API-ключ не распознан")
    if not agent.is_active:
        raise Forbidden("Агент деактивирован")
    return await PermissionService(session).principal(agent.id, agent.name, agent.role)


PrincipalDep = Annotated[Principal, Depends(get_principal)]


def require(permission: str):
    """Возвращает зависимость, требующую у вызывающего указанное право."""

    async def _check(principal: PrincipalDep) -> Principal:
        if not principal.can(permission):
            raise Forbidden(f"Для операции требуется право {permission!r}")
        return principal

    return _check


def require_admin_or(permission: str):
    """Bootstrap-операции: доступны администратору либо агенту с правом.

    Нужно для регистрации первого агента, когда в системе ещё нет никого, кто
    мог бы выдать себе права.
    """

    async def _check(principal: PrincipalDep) -> Principal:
        if principal.is_admin or principal.can(permission):
            return principal
        raise Forbidden(f"Для операции требуется право {permission!r} или admin-ключ")

    return _check


def get_agent_service(session: SessionDep) -> AgentService:
    return AgentService(session)


def get_context_service(session: SessionDep) -> ContextService:
    return ContextService(session)


def get_task_service(session: SessionDep) -> TaskService:
    return TaskService(session)


def get_permission_service(session: SessionDep) -> PermissionService:
    return PermissionService(session)


def get_audit_service(session: SessionDep) -> AuditService:
    return AuditService(session)


AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]
ContextServiceDep = Annotated[ContextService, Depends(get_context_service)]
TaskServiceDep = Annotated[TaskService, Depends(get_task_service)]
PermissionServiceDep = Annotated[PermissionService, Depends(get_permission_service)]
AuditServiceDep = Annotated[AuditService, Depends(get_audit_service)]
