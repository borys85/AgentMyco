"""Доступ к данным задач."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agentmyco.models import Task

_PRIORITY_WEIGHT = {"critical": 0, "high": 1, "normal": 2, "low": 3}


class TaskRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(self, task: Task) -> Task:
        self._session.add(task)
        await self._session.commit()
        return task

    async def get_by_id(self, task_id: str) -> Task | None:
        return await self._session.get(Task, task_id)

    async def list_all(self, skip: int = 0, limit: int = 100) -> Sequence[Task]:
        stmt = select(Task).order_by(Task.created_at.desc()).offset(skip).limit(limit)
        return (await self._session.execute(stmt)).scalars().all()

    async def save(self, task: Task) -> Task:
        await self._session.commit()
        return task

    @staticmethod
    def priority_weight(priority: str) -> int:
        return _PRIORITY_WEIGHT.get(priority, 2)
