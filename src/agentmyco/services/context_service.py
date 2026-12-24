"""Shared Context Store: публикация, семантический поиск, доступ, TTL."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from agentmyco.core.database import utcnow
from agentmyco.core.exceptions import ContextNotFound, Forbidden
from agentmyco.core.security import Principal
from agentmyco.models import ContextRecord, new_id
from agentmyco.repositories.context_repo import ContextRepository
from agentmyco.schemas import ContextPublishRequest, ContextQueryRequest
from agentmyco.services.audit_service import AuditService
from agentmyco.services.permission_service import PermissionService
from agentmyco.vectorstore import get_vector_store


class ContextService:
    def __init__(self, session: AsyncSession) -> None:
        self._repo = ContextRepository(session)
        self._permissions = PermissionService(session)
        self._audit = AuditService(session)
        self._vectors = get_vector_store()

    async def publish(self, principal: Principal, payload: ContextPublishRequest) -> ContextRecord:
        now = utcnow()
        record = ContextRecord(
            id=new_id("ctx"),
            agent_id=principal.agent_id,
            content=payload.content,
            category=payload.category,
            priority=payload.priority,
            # Владелец всегда имеет доступ к своему контексту.
            access_control=sorted(set(payload.access_control) | {principal.agent_id}),
            extra_metadata=payload.extra_metadata,
            created_at=now,
            expires_at=(
                now + timedelta(seconds=payload.ttl_seconds) if payload.ttl_seconds else None
            ),
        )
        await self._repo.create(record)
        await self._vectors.add(
            id=record.id,
            content=record.content,
            metadata={
                "agent_id": record.agent_id,
                "category": record.category or "",
                "priority": record.priority,
            },
        )
        await self._audit.record(
            action="context.publish",
            agent_id=principal.agent_id,
            resource_type="context",
            resource_id=record.id,
            detail={"category": record.category, "priority": record.priority},
        )
        return record

    async def query(
        self, principal: Principal, payload: ContextQueryRequest
    ) -> tuple[list[dict[str, Any]], int]:
        """Семантический поиск с правами чтения и фильтрацией TTL.

        Порядок: векторный поиск по «живым» записям → отсечение чужого контекста
        по ``access_control`` → точная фильтрация по метаданным → топ-N.
        Access control проверяется здесь, а не в векторном хранилище: ChromaDB
        не поддерживает оператор ``$contains`` по спискам.
        """

        live_ids = await self._repo.live_ids()
        readable_owners = await self._permissions.readable_by(principal.agent_id)
        hits = await self._vectors.query(
            payload.query, limit=payload.n_results * 4, candidate_ids=live_ids
        )
        # Один пакетный запрос вместо get_by_id на каждого кандидата.
        records = await self._repo.get_many_by_ids([hit.id for hit in hits])

        results: list[dict[str, Any]] = []
        for hit in hits:
            record = records.get(hit.id)
            if record is None:
                continue
            if not self._can_read(principal, record, readable_owners):
                continue
            if not self._matches_filters(record, payload.filters):
                continue
            results.append(
                {
                    "id": record.id,
                    "content": record.content,
                    "metadata": {
                        "agent_id": record.agent_id,
                        "category": record.category,
                        "priority": record.priority,
                        "created_at": record.created_at,
                        "version": record.version,
                        **record.extra_metadata,
                    },
                    "distance": round(hit.distance, 4),
                }
            )
            if len(results) >= payload.n_results:
                break

        await self._audit.record(
            action="context.query",
            agent_id=principal.agent_id,
            resource_type="context",
            detail={"query": payload.query[:200], "returned": len(results)},
        )
        return results, len(hits)

    async def access_controls(self, context_ids: Sequence[str]) -> dict[str, list[str]]:
        """Права доступа записей по id — для наследования ограничений производными.

        Нужен оркестрации: находка или решение не должны становиться доступнее
        исходных данных, на которых они основаны.
        """

        records = await self._repo.get_many_by_ids(list(context_ids))
        return {
            context_id: list(record.access_control or []) for context_id, record in records.items()
        }

    async def get(self, principal: Principal, context_id: str) -> ContextRecord:
        record = await self._repo.get_by_id(context_id)
        if record is None:
            raise ContextNotFound(f"Контекст {context_id} не найден")
        if not self._can_read(
            principal, record, await self._permissions.readable_by(principal.agent_id)
        ):
            raise Forbidden(f"Нет доступа к контексту {context_id}")
        return record

    async def delete(self, principal: Principal, context_id: str) -> None:
        record = await self.get(principal, context_id)
        if principal.agent_id != record.agent_id and not principal.can("context:delete"):
            raise Forbidden("Удалить контекст может только владелец или администратор")
        await self._repo.delete(record)
        await self._vectors.delete(context_id)
        await self._audit.record(
            action="context.delete",
            agent_id=principal.agent_id,
            resource_type="context",
            resource_id=context_id,
        )

    async def history(
        self, agent_id: str, skip: int = 0, limit: int = 100
    ) -> Sequence[ContextRecord]:
        return await self._repo.list_for_agent(agent_id, skip=skip, limit=limit)

    async def reindex(self, *, batch_size: int = 64) -> int:
        """Пересобирает векторный индекс из базы данных.

        Очищает хранилище и пересчитывает векторы всех живых записей текущим
        эмбеддером пачками. Возвращает число проиндексированных записей.

        Нужна после смены ``EMBEDDING_BACKEND``: векторы разных бэкендов имеют
        разную размерность и несопоставимы между собой.
        """

        from agentmyco.embeddings import embed_texts

        await self._vectors.reset()
        indexed = 0
        skip = 0
        while True:
            records = await self._repo.list_live(skip=skip, limit=batch_size)
            if not records:
                break
            vectors = await embed_texts([record.content for record in records])
            await self._vectors.upsert_many(
                [
                    (
                        record.id,
                        record.content,
                        vector,
                        {
                            "agent_id": record.agent_id,
                            "category": record.category or "",
                            "priority": record.priority,
                        },
                    )
                    for record, vector in zip(records, vectors, strict=True)
                ]
            )
            indexed += len(records)
            skip += batch_size
        return indexed

    @staticmethod
    def _can_read(principal: Principal, record: ContextRecord, readable_owners: set[str]) -> bool:
        """Проверяет ``access_control`` записи.

        Элементы списка — это ``agent_id``, либо ``role:<роль>``, либо ``*``
        (публичный контекст).
        """

        if principal.is_admin or principal.agent_id == record.agent_id:
            return True
        if record.agent_id not in readable_owners:
            return False
        control = set(record.access_control or [])
        return (
            "*" in control or principal.agent_id in control or f"role:{principal.role}" in control
        )

    @staticmethod
    def _matches_filters(record: ContextRecord, filters: dict[str, Any]) -> bool:
        for key, expected in filters.items():
            actual = (
                getattr(record, key, None)
                if hasattr(record, key)
                else record.extra_metadata.get(key)
            )
            if actual != expected:
                return False
        return True
