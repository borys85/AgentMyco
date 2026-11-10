"""Доступ к данным прав доступа (RBAC)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from agentmyco.models import PermissionGrant


class PermissionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_agent(self, agent_id: str) -> Sequence[PermissionGrant]:
        stmt = select(PermissionGrant).where(PermissionGrant.agent_id == agent_id)
        return (await self._session.execute(stmt)).scalars().all()

    async def grant(self, grant: PermissionGrant) -> PermissionGrant:
        existing = await self.find(agent_id=grant.agent_id, permission=grant.permission)
        if existing is not None:
            return existing
        self._session.add(grant)
        await self._session.commit()
        return grant

    async def find(self, agent_id: str, permission: str) -> PermissionGrant | None:
        stmt = select(PermissionGrant).where(
            PermissionGrant.agent_id == agent_id, PermissionGrant.permission == permission
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def revoke(self, agent_id: str, permission: str) -> bool:
        result = await self._session.execute(
            delete(PermissionGrant).where(
                PermissionGrant.agent_id == agent_id, PermissionGrant.permission == permission
            )
        )
        await self._session.commit()
        return result.rowcount > 0

    async def agent_ids_with_permission(self, permission: str) -> set[str]:
        stmt = select(PermissionGrant.agent_id).where(PermissionGrant.permission == permission)
        return set((await self._session.execute(stmt)).scalars().all())
