"""RBAC: роли по умолчанию, выдача и проверка прав."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from agentmyco.core.exceptions import NotFound
from agentmyco.core.security import Principal
from agentmyco.models import PermissionGrant, new_id
from agentmyco.repositories.agent_repo import AgentRepository
from agentmyco.repositories.permission_repo import PermissionRepository

# Права, получаемые агентом при регистрации в зависимости от роли.
ROLE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "worker": (
        "context:publish",
        "context:read",
        "tasks:read",
        "tasks:result",
        "agents:read",
        "events:publish",
        "events:subscribe",
        "events:read",
    ),
    "analyst": (
        "context:publish",
        "context:read",
        "tasks:read",
        "tasks:result",
        "agents:read",
        "events:publish",
        "events:subscribe",
        "events:read",
    ),
    "manager": (
        "context:publish",
        "context:read",
        "tasks:submit",
        "tasks:read",
        "tasks:result",
        "agents:read",
        "audit:read",
        "events:publish",
        "events:subscribe",
        "events:read",
    ),
    "admin": (
        "context:publish",
        "context:read",
        "context:delete",
        "tasks:submit",
        "tasks:read",
        "tasks:result",
        "agents:register",
        "agents:read",
        "permissions:manage",
        "audit:read",
        "events:publish",
        "events:subscribe",
        "events:read",
    ),
}


class PermissionService:
    def __init__(self, session: AsyncSession) -> None:
        self._repo = PermissionRepository(session)
        self._agents = AgentRepository(session)

    async def apply_role_defaults(self, agent_id: str, role: str) -> list[str]:
        """Выдаёт агенту базовый набор прав, соответствующий его роли."""

        permissions = list(ROLE_PERMISSIONS.get(role, ROLE_PERMISSIONS["worker"]))
        for permission in permissions:
            await self._repo.grant(
                PermissionGrant(
                    id=new_id("grt"), agent_id=agent_id, permission=permission, granted_by="system"
                )
            )
        return permissions

    async def grant(
        self, agent_id: str, permission: str, granted_by: str | None = None
    ) -> PermissionGrant:
        if await self._agents.get_by_id(agent_id) is None:
            raise NotFound(f"Агент {agent_id} не найден")
        return await self._repo.grant(
            PermissionGrant(
                id=new_id("grt"), agent_id=agent_id, permission=permission, granted_by=granted_by
            )
        )

    async def revoke(self, agent_id: str, permission: str) -> bool:
        return await self._repo.revoke(agent_id, permission)

    async def permissions_of(self, agent_id: str) -> list[str]:
        return sorted(grant.permission for grant in await self._repo.list_for_agent(agent_id))

    async def principal(self, agent_id: str, name: str, role: str = "worker") -> Principal:
        return Principal(
            agent_id=agent_id,
            name=name,
            role=role,
            permissions=set(await self.permissions_of(agent_id)),
        )

    async def validate(self, agent_id: str, permission: str) -> bool:
        return await self._repo.find(agent_id, permission) is not None

    async def readable_by(self, agent_id: str) -> set[str]:
        """Множество ``agent_id``-владельцев контекста, доступных для чтения.

        Access control хранится в метаданных контекста, а не в векторе, поэтому
        проверка выполняется на уровне приложения (ChromaDB не умеет ``$contains``).
        """

        owners = await self._repo.agent_ids_with_permission("context:read")
        owners.add(agent_id)
        return owners
