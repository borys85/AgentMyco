"""Agent Registry: регистрация, обнаружение, heartbeat."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from agentmesh.core.exceptions import AgentNotFound, Conflict
from agentmesh.core.security import issue_credentials
from agentmesh.models import Agent, new_id
from agentmesh.repositories.agent_repo import AgentRepository
from agentmesh.schemas import AgentRegisterRequest, AgentSummary, DiscoveryResult
from agentmesh.services.permission_service import PermissionService


class AgentService:
    def __init__(self, session: AsyncSession) -> None:
        self._repo = AgentRepository(session)
        self._permissions = PermissionService(session)

    async def register(self, payload: AgentRegisterRequest) -> tuple[Agent, str]:
        """Создаёт агента и выдаёт ему API-ключ (показывается один раз)."""

        if await self._repo.get_by_name(payload.name) is not None:
            raise Conflict(f"Агент с именем {payload.name!r} уже зарегистрирован")

        agent_id = new_id("agt")
        api_key, api_key_hash = issue_credentials(agent_id)
        agent = await self._repo.create(
            Agent(
                id=agent_id,
                name=payload.name,
                description=payload.description,
                capabilities=payload.capabilities,
                role=payload.role,
                api_key_hash=api_key_hash,
                extra_metadata=payload.extra_metadata,
            )
        )
        await self._permissions.apply_role_defaults(agent_id, payload.role)
        return agent, api_key

    async def get(self, agent_id: str) -> Agent:
        agent = await self._repo.get_by_id(agent_id)
        if agent is None:
            raise AgentNotFound(f"Агент {agent_id} не найден")
        return agent

    async def get_by_id(self, agent_id: str) -> Agent | None:
        return await self._repo.get_by_id(agent_id)

    async def get_by_name(self, name: str) -> Agent | None:
        return await self._repo.get_by_name(name)

    async def list(
        self, skip: int = 0, limit: int = 100, active_only: bool = False
    ) -> Sequence[Agent]:
        return await self._repo.get_all(skip=skip, limit=limit, active_only=active_only)

    async def heartbeat(self, agent_id: str, current_load: float | None = None) -> Agent:
        return await self._repo.touch_heartbeat(await self.get(agent_id), current_load)

    async def deactivate(self, agent_id: str) -> Agent:
        return await self._repo.set_active(await self.get(agent_id), is_active=False)

    async def discover(
        self, required_capabilities: list[str], load_threshold: float = 1.0
    ) -> list[DiscoveryResult]:
        """Ищет активных агентов, покрывающих хотя бы одну требуемую возможность.

        Полное покрытие требуется для маршрутизации (см. ``RouterService``); здесь
        возвращаются и частичные совпадения — это полезно для диагностики.
        """

        required = {cap.lower() for cap in required_capabilities}
        results: list[DiscoveryResult] = []
        for agent in await self._repo.get_active():
            if agent.current_load > load_threshold:
                continue
            owned = {cap.lower() for cap in agent.capabilities}
            matched = sorted(required & owned)
            if not matched:
                continue
            coverage = len(matched) / len(required) if required else 0.0
            results.append(
                DiscoveryResult(
                    agent=_summary(agent),
                    match_score=round(coverage * 0.7 + (1 - agent.current_load) * 0.3, 4),
                    matched_capabilities=matched,
                )
            )
        results.sort(key=lambda item: (-item.match_score, item.agent.id))
        return results


def _summary(agent: Agent) -> AgentSummary:
    return AgentSummary(
        id=agent.id,
        name=agent.name,
        capabilities=agent.capabilities,
        current_load=agent.current_load,
    )
