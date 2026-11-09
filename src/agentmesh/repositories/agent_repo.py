"""Доступ к данным агентов."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from agentmesh.core.database import utcnow
from agentmesh.models import Agent


class AgentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, agent: Agent) -> Agent:
        self._session.add(agent)
        await self._session.commit()
        return agent

    async def get_by_id(self, agent_id: str) -> Agent | None:
        return await self._session.get(Agent, agent_id)

    async def get_by_name(self, name: str) -> Agent | None:
        result = await self._session.execute(
            select(Agent).where(func.lower(Agent.name) == name.lower())
        )
        return result.scalar_one_or_none()

    async def get_all(
        self, skip: int = 0, limit: int = 100, active_only: bool = False
    ) -> Sequence[Agent]:
        stmt = select(Agent).order_by(Agent.created_at).offset(skip).limit(limit)
        if active_only:
            stmt = stmt.where(Agent.is_active.is_(True))
        return (await self._session.execute(stmt)).scalars().all()

    async def get_active(self) -> Sequence[Agent]:
        return await self.get_all(active_only=True, limit=1000)

    async def touch_heartbeat(self, agent: Agent, current_load: float | None = None) -> Agent:
        agent.last_heartbeat = utcnow()
        if current_load is not None:
            agent.current_load = current_load
        await self._session.commit()
        return agent

    async def set_active(self, agent: Agent, is_active: bool) -> Agent:
        agent.is_active = is_active
        await self._session.commit()
        return agent
