"""Audit-журнал: фиксация каждого значимого действия."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from agentmesh.core.database import utcnow
from agentmesh.models import AuditLog, new_id
from agentmesh.repositories.audit_repo import AuditRepository


class AuditService:
    def __init__(self, session: AsyncSession) -> None:
        self._repo = AuditRepository(session)

    async def record(
        self,
        action: str,
        agent_id: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        outcome: str = "success",
        detail: dict[str, Any] | None = None,
    ) -> AuditLog:
        entry = AuditLog(
            id=new_id("aud"),
            agent_id=agent_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            detail=detail or {},
            created_at=utcnow(),
        )
        return await self._repo.create(entry)

    async def search(
        self,
        agent_id: str | None = None,
        action: str | None = None,
        resource_id: str | None = None,
        limit: int = 100,
    ) -> list[AuditLog]:
        return list(
            await self._repo.search(
                agent_id=agent_id, action=action, resource_id=resource_id, limit=limit
            )
        )
