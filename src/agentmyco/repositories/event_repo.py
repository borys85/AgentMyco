"""Доступ к данным Event Bus: события, подписки, конверты доставки."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from agentmyco.core.database import utcnow
from agentmyco.models import Event, EventDelivery, EventSubscription


def topic_matches(pattern: str, topic: str) -> bool:
    """Совпадение топика с шаблоном подписки.

    Поддержаны точное совпадение, wildcard-суффикс (``task.*``) и ``*`` (всё).
    Сравнение регистронезависимое: топик задаётся строкой в JSON, и ``Task.*``
    не должен молча не доставлять ``task.routed``.
    """

    if pattern == "*":
        return True
    lowered, target = pattern.lower().rstrip("."), topic.lower()
    if lowered.endswith("*"):
        return target.startswith(lowered[:-1])
    return lowered == target


class EventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # --- События ---

    async def create_event(self, event: Event) -> Event:
        self._session.add(event)
        await self._session.commit()
        return event

    async def get_event(self, event_id: str) -> Event | None:
        return await self._session.get(Event, event_id)

    async def list_events(
        self, topic: str | None = None, skip: int = 0, limit: int = 100
    ) -> Sequence[Event]:
        stmt = select(Event).order_by(Event.created_at.desc(), Event.id.desc())
        if topic:
            stmt = stmt.where(Event.topic == topic)
        return (await self._session.execute(stmt.offset(skip).limit(limit))).scalars().all()

    # --- Подписки ---

    async def create_subscription(self, subscription: EventSubscription) -> EventSubscription:
        self._session.add(subscription)
        await self._session.commit()
        return subscription

    async def find_subscription(self, agent_id: str, topic: str) -> EventSubscription | None:
        stmt = select(EventSubscription).where(
            and_(EventSubscription.agent_id == agent_id, EventSubscription.topic == topic)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list_subscriptions(self, agent_id: str) -> Sequence[EventSubscription]:
        stmt = (
            select(EventSubscription)
            .where(EventSubscription.agent_id == agent_id)
            .order_by(EventSubscription.topic)
        )
        return (await self._session.execute(stmt)).scalars().all()

    async def unsubscribe(self, agent_id: str, topic: str) -> bool:
        subscription = await self.find_subscription(agent_id, topic)
        if subscription is None:
            return False
        await self._session.delete(subscription)
        await self._session.commit()
        return True

    async def subscribers(self, topic: str) -> list[EventSubscription]:
        """Активные подписки, чей шаблон покрывает топик.

        Фильтр по шаблону выполняется на Python: в SQL нет операторов для
        glob-сравнения, а подписок на порядок меньше, чем событий.
        """

        stmt = select(EventSubscription).where(EventSubscription.is_active.is_(True))
        return [
            row
            for row in (await self._session.execute(stmt)).scalars().all()
            if topic_matches(row.topic, topic)
        ]

    # --- Доставка ---

    async def create_deliveries(self, deliveries: Sequence[EventDelivery]) -> None:
        self._session.add_all(deliveries)
        await self._session.commit()

    async def pending_deliveries(
        self, agent_id: str, limit: int = 20
    ) -> Sequence[tuple[EventDelivery, Event]]:
        stmt = (
            select(EventDelivery, Event)
            .join(Event, Event.id == EventDelivery.event_id)
            .where(and_(EventDelivery.agent_id == agent_id, EventDelivery.delivered_at.is_(None)))
            .order_by(Event.created_at.asc(), Event.id.asc())
            .limit(limit)
        )
        return (await self._session.execute(stmt)).all()

    async def mark_delivered(self, delivery_ids: Sequence[str]) -> None:
        if not delivery_ids:
            return
        await self._session.execute(
            update(EventDelivery)
            .where(EventDelivery.id.in_(list(delivery_ids)))
            .values(delivered_at=utcnow())
        )
        await self._session.commit()

    async def unread_count(self, agent_id: str) -> int:
        stmt = select(func.count(EventDelivery.id)).where(
            and_(EventDelivery.agent_id == agent_id, EventDelivery.delivered_at.is_(None))
        )
        return int((await self._session.execute(stmt)).scalar_one())

    async def stats(self) -> dict[str, int]:
        """Агрегаты для дашборда: события, подписки, ожидающая доставка."""

        async def _count(stmt) -> int:
            return int((await self._session.execute(stmt)).scalar_one())

        pending = await _count(
            select(func.count(EventDelivery.id)).where(EventDelivery.delivered_at.is_(None))
        )
        return {
            "events": await _count(select(func.count(Event.id))),
            "subscriptions": await _count(select(func.count(EventSubscription.id))),
            "pending_deliveries": pending,
        }

    async def _count(self, stmt) -> int:
        return int((await self._session.execute(stmt)).scalar_one())
