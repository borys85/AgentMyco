"""Event Bus: публикация, подписки, доставка и чтение событий.

Гарантия доставки строится на БД, а не на очереди: событие сохраняется, после
чего для каждой активной подписки создаётся конверт ``EventDelivery`` в статусе
«не доставлен». Онлайн-агент получает его мгновенно через WebSocket, офлайн —
забирает через ``poll`` при следующем подключении; ``ack`` закрывает конверт.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from agentmyco.core.database import utcnow
from agentmyco.core.exceptions import NotFound
from agentmyco.core.security import Principal
from agentmyco.models import Event, EventDelivery, EventSubscription, new_id
from agentmyco.repositories.event_repo import EventRepository
from agentmyco.services.audit_service import AuditService
from agentmyco.services.realtime import get_hub

ACK_SCOPE = 500


class EventService:
    def __init__(self, session: AsyncSession) -> None:
        self._repo = EventRepository(session)
        self._audit = AuditService(session)

    # --- Публикация ---

    async def publish(
        self, principal: Principal, topic: str, payload: dict[str, Any], priority: str = "normal"
    ) -> tuple[Event, int]:
        """Создаёт событие, разворачивает конверты по подпискам, отдаёт их в хаб.

        Возвращает событие и число адресатов.
        """

        event = await self._repo.create_event(
            Event(
                id=new_id("evt"),
                topic=topic.lower(),
                publisher_id=principal.agent_id,
                payload=payload,
                priority=priority,
                created_at=utcnow(),
            )
        )

        subscribers = await self._repo.subscribers(event.topic)
        addressed = [
            (
                sub.agent_id,
                EventDelivery(
                    id=new_id("del"),
                    event_id=event.id,
                    agent_id=sub.agent_id,
                    created_at=utcnow(),
                ),
            )
            for sub in subscribers
        ]
        if addressed:
            await self._repo.create_deliveries([delivery for _, delivery in addressed])

        self._push(event, addressed)

        await self._audit.record(
            action="event.publish",
            agent_id=principal.agent_id,
            resource_type="event",
            resource_id=event.id,
            detail={"topic": event.topic, "subscribers": len(addressed)},
        )
        return event, len(addressed)

    def _push(self, event: Event, addressed: Sequence[tuple[str, EventDelivery]]) -> None:
        """Кладёт событие в очереди онлайн-подписчиков: push — best effort.

        Медленный или офлайн-агент ничего не теряет: его конверт остаётся в БД
        и будет забран через poll.
        """

        hub = get_hub()
        message = {
            "delivery_id": None,
            "event": {
                "id": event.id,
                "topic": event.topic,
                "publisher_id": event.publisher_id,
                "payload": event.payload,
                "priority": event.priority,
                "created_at": event.created_at.isoformat(),
            },
        }
        for agent_id, delivery in addressed:
            hub.publish(agent_id, event.topic, {**message, "delivery_id": delivery.id})

    # --- Подписки ---

    async def subscribe(self, principal: Principal, topic: str) -> EventSubscription:
        """Подписывает вызывающего агента на топик. Повтор идемпотентен.

        Шаблон поддерживает точное совпадение, wildcard-суффикс (``task.*``)
        и ``*``.
        """

        existing = await self._repo.find_subscription(principal.agent_id, topic.lower())
        if existing is not None:
            return existing

        subscription = await self._repo.create_subscription(
            EventSubscription(
                id=new_id("sub"),
                agent_id=principal.agent_id,
                topic=topic.lower(),
                is_active=True,
                created_at=utcnow(),
            )
        )
        await self._audit.record(
            action="event.subscribe",
            agent_id=principal.agent_id,
            resource_type="subscription",
            resource_id=subscription.id,
            detail={"topic": subscription.topic},
        )
        return subscription

    async def unsubscribe(self, principal: Principal, topic: str) -> bool:
        """Снимает подписку. Нет подписки — False, а не ошибка."""

        return await self._repo.unsubscribe(principal.agent_id, topic.lower())

    async def list_subscriptions(self, agent_id: str) -> Sequence[EventSubscription]:
        return await self._repo.list_subscriptions(agent_id)

    # --- Доставка ---

    async def poll(self, principal: Principal, limit: int = 20) -> list[tuple[Event, str]]:
        """Недоставленные конверты агента: ``(событие, delivery_id)``."""

        rows = await self._repo.pending_deliveries(principal.agent_id, limit=limit)
        return [(event, delivery.id) for delivery, event in rows]

    async def ack(self, principal: Principal, delivery_ids: list[str]) -> int:
        """Закрывает конверты агента. Чужие id игнорируются, повтор идемпотентен."""

        pending = await self._repo.pending_deliveries(principal.agent_id, limit=ACK_SCOPE)
        mine = {delivery.id for delivery, _ in pending}
        valid = [delivery_id for delivery_id in delivery_ids if delivery_id in mine]
        if valid:
            await self._repo.mark_delivered(valid)
        return len(valid)

    # --- Чтение ---

    async def list_events(
        self, topic: str | None = None, skip: int = 0, limit: int = 100
    ) -> Sequence[Event]:
        return await self._repo.list_events(topic=topic, skip=skip, limit=limit)

    async def get(self, event_id: str) -> Event:
        event = await self._repo.get_event(event_id)
        if event is None:
            raise NotFound(f"Событие {event_id} не найдено")
        return event

    async def stats(self, principal: Principal) -> dict[str, Any]:
        """Агрегаты по шине + счётник недочитанного у вызывающего."""

        stats = await self._repo.stats()
        stats["unread_for_caller"] = await self._repo.unread_count(principal.agent_id)
        return stats
