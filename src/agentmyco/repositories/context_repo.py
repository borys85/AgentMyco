"""Доступ к данным контекста."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agentmyco.core.database import utcnow
from agentmyco.models import ContextRecord


class ContextRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, record: ContextRecord) -> ContextRecord:
        self._session.add(record)
        await self._session.commit()
        return record

    async def get_by_id(self, context_id: str) -> ContextRecord | None:
        return await self._session.get(ContextRecord, context_id)

    async def get_many_by_ids(self, context_ids: Sequence[str]) -> dict[str, ContextRecord]:
        """Пакетная выборка по id: один запрос вместо N в пути семантического поиска.

        Поиск по смыслу получает кандидатов из векторного хранилища, а их поля
        читаются из БД. Выборка по одному id давала N последовательных round-trip
        (замеренный p50 /context/query — 181 мс на 300 записях); здесь он схлопывается
        в один запрос.
        """

        if not context_ids:
            return {}
        stmt = select(ContextRecord).where(ContextRecord.id.in_(context_ids))
        rows = (await self._session.execute(stmt)).scalars().all()
        return {record.id: record for record in rows}

    async def delete(self, record: ContextRecord) -> None:
        await self._session.delete(record)
        await self._session.commit()

    async def list_for_agent(
        self, agent_id: str, skip: int = 0, limit: int = 100
    ) -> Sequence[ContextRecord]:
        stmt = (
            select(ContextRecord)
            .where(ContextRecord.agent_id == agent_id)
            .order_by(ContextRecord.created_at.desc())
            .offset(skip)
            .limit(limit)
        )
        return (await self._session.execute(stmt)).scalars().all()

    async def live_ids(self) -> set[str]:
        """Id записи, у которых не истёк TTL.

        Фильтрация по времени выполняется на стороне приложения: SQLite хранит
        naive UTC, и сравнивать с SQL-функциями времени надёжнее на Python.
        """

        stmt = select(ContextRecord.id, ContextRecord.expires_at)
        now = utcnow()
        return {
            row.id
            for row in (await self._session.execute(stmt)).all()
            if row.expires_at is None or row.expires_at > now
        }

    async def list_live(self, *, skip: int = 0, limit: int = 500) -> Sequence[ContextRecord]:
        """Живые (не истёкшие) записи для пересборки векторного индекса."""

        now = utcnow()
        stmt = (
            select(ContextRecord)
            .where((ContextRecord.expires_at.is_(None)) | (ContextRecord.expires_at > now))
            .order_by(ContextRecord.created_at)
            .offset(skip)
            .limit(limit)
        )
        return (await self._session.execute(stmt)).scalars().all()

    async def count_live(self) -> int:
        return len(await self.live_ids())
