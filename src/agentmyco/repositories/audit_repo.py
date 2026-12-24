"""Доступ к данным audit-журнала (append-only)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agentmyco.models import AuditLog


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, entry: AuditLog) -> AuditLog:
        self._session.add(entry)
        await self._session.commit()
        return entry

    async def last(self) -> AuditLog | None:
        """Последняя запись с hash-цепочкой (максимальный seq)."""

        stmt = (
            select(AuditLog).where(AuditLog.seq.is_not(None)).order_by(AuditLog.seq.desc()).limit(1)
        )
        return (await self._session.execute(stmt)).scalars().first()

    async def chain(self) -> Sequence[AuditLog]:
        """Все записи с hash-цепочкой в порядке возрастания seq."""

        stmt = select(AuditLog).where(AuditLog.seq.is_not(None)).order_by(AuditLog.seq.asc())
        return (await self._session.execute(stmt)).scalars().all()

    async def search(
        self,
        agent_id: str | None = None,
        action: str | None = None,
        resource_id: str | None = None,
        limit: int = 100,
    ) -> Sequence[AuditLog]:
        stmt = (
            select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit)
        )
        if agent_id:
            stmt = stmt.where(AuditLog.agent_id == agent_id)
        if action:
            stmt = stmt.where(AuditLog.action == action)
        if resource_id:
            stmt = stmt.where(AuditLog.resource_id == resource_id)
        return (await self._session.execute(stmt)).scalars().all()
