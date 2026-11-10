"""Event Bus API: публикация, подписки, доставка событий и realtime-поток.

Порядок работы агента:

1. ``POST /events/subscribe`` — подписаться на топик (``task.*``, ``*``).
2. ``WS  /events/stream`` или ``POST /events/poll`` — получить события.
3. ``POST /events/ack`` — подтвердить обработку, конверт закрывается.

WebSocket и poll взаимозаменяемы: первый — для тех, кто держит соединение,
второй — для периодических агентов. Недоставленный конверт переживает рестарт
сервера, потому что лежит в БД.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from agentmyco.api.dependencies import EventServiceDep, require, resolve_principal
from agentmyco.config import get_settings
from agentmyco.core.database import get_session_factory
from agentmyco.core.exceptions import AgentMycoError
from agentmyco.core.security import Principal
from agentmyco.schemas import (
    EventAckRequest,
    EventEnvelope,
    EventPublishRequest,
    EventPublishResponse,
    EventRead,
    EventStats,
    SubscriptionCreateRequest,
    SubscriptionRead,
)
from agentmyco.services.event_service import EventService
from agentmyco.services.realtime import get_hub

logger = logging.getLogger("agentmyco.events")

WS_BACKLOG_LIMIT = 50
WS_PING_INTERVAL = 30.0

router = APIRouter(prefix="/events", tags=["events"])


@router.post(
    "/publish",
    response_model=EventPublishResponse,
    status_code=201,
    summary="Опубликовать событие",
    description=(
        "Событие сохраняется и рассылается всем активным подпискам, чей шаблон "
        "топика его покрывает. Онлайн-подписчики получают его мгновенно через "
        "WebSocket, офлайн — заберут через poll."
    ),
)
async def publish_event(
    payload: EventPublishRequest,
    service: EventServiceDep,
    principal: Principal = Depends(require("events:publish")),
) -> EventPublishResponse:
    event, subscribers = await service.publish(
        principal, payload.topic, payload.payload, payload.priority
    )
    return EventPublishResponse(event=EventRead.model_validate(event), subscribers=subscribers)


@router.get("", response_model=list[EventRead], summary="История событий")
async def list_events(
    service: EventServiceDep,
    _: Principal = Depends(require("events:read")),
    topic: str | None = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[EventRead]:
    events = await service.list_events(topic=topic, skip=skip, limit=limit)
    return [EventRead.model_validate(event) for event in events]


@router.get("/stats", response_model=EventStats, summary="Сводка по шине событий")
async def event_stats(
    service: EventServiceDep,
    principal: Principal = Depends(require("events:read")),
) -> EventStats:
    return EventStats.model_validate(await service.stats(principal))


# Параметризованный маршрут объявлен после фиксированных: иначе /events/stats
# и /events/subscriptions/me матчились бы как event_id и отдавали 404.
@router.get("/{event_id}", response_model=EventRead, summary="Карточка события")
async def get_event(
    event_id: str,
    service: EventServiceDep,
    _: Principal = Depends(require("events:read")),
) -> EventRead:
    return EventRead.model_validate(await service.get(event_id))


@router.post(
    "/subscribe",
    response_model=SubscriptionRead,
    status_code=201,
    summary="Подписаться на топик",
    description=(
        "Шаблон поддерживает точное совпадение, wildcard-суффикс (``task.*``) и "
        "``*`` (все события). Повторный вызов идемпотентен."
    ),
)
async def subscribe(
    payload: SubscriptionCreateRequest,
    service: EventServiceDep,
    principal: Principal = Depends(require("events:subscribe")),
) -> SubscriptionRead:
    subscription = await service.subscribe(principal, payload.topic)
    return SubscriptionRead.model_validate(subscription)


@router.delete(
    "/subscribe/{topic}",
    response_model=dict,
    summary="Отписаться от топика",
)
async def unsubscribe(
    topic: str,
    service: EventServiceDep,
    principal: Principal = Depends(require("events:subscribe")),
) -> dict[str, bool]:
    return {"removed": await service.unsubscribe(principal, topic)}


@router.get(
    "/subscriptions/me",
    response_model=list[SubscriptionRead],
    summary="Мои подписки",
)
async def my_subscriptions(
    service: EventServiceDep,
    principal: Principal = Depends(require("events:subscribe")),
) -> list[SubscriptionRead]:
    subscriptions = await service.list_subscriptions(principal.agent_id)
    return [SubscriptionRead.model_validate(item) for item in subscriptions]


@router.post(
    "/poll",
    response_model=list[EventEnvelope],
    summary="Забрать недоставленные события",
    description=(
        "Возвращает конверты подписчика в порядке публикации. Событие остаётся "
        "незакрытым, пока агент не подтвердит его через ack — поэтому офлайн-агент "
        "ничего не теряет."
    ),
)
async def poll_events(
    service: EventServiceDep,
    principal: Principal = Depends(require("events:subscribe")),
    limit: int = Query(default=20, ge=1, le=200),
) -> list[EventEnvelope]:
    return [
        EventEnvelope(delivery_id=delivery_id, event=EventRead.model_validate(event))
        for event, delivery_id in await service.poll(principal, limit=limit)
    ]


@router.post("/ack", response_model=dict, summary="Подтвердить получение событий")
async def ack_events(
    payload: EventAckRequest,
    service: EventServiceDep,
    principal: Principal = Depends(require("events:subscribe")),
) -> dict[str, int]:
    return {"acked": await service.ack(principal, payload.delivery_ids)}


@router.websocket("/stream")
async def event_stream(websocket: WebSocket) -> None:
    """Push-поток событий для подписок агента.

    Ключ передаётся query-параметром: браузер не может отправить ``X-API-Key``
    при рукопожатии WebSocket. Сначала сервер отдаёт конверты, накопившиеся за
    время офлайна, затем живые события из хаба.
    """

    api_key = websocket.query_params.get("api_key")

    async with get_session_factory()() as session:
        try:
            principal = await resolve_principal(session, api_key, get_settings().admin_api_key)
            service = EventService(session)
            subscriptions = await service.list_subscriptions(principal.agent_id)
            topics = tuple(item.topic for item in subscriptions)
            backlog = await service.poll(principal, limit=WS_BACKLOG_LIMIT)
        except AgentMycoError as error:
            # Рукопожатие ещё не принято: 4401 — ключ не распознан, 4403 — нет прав.
            await websocket.close(code=4401 if error.status_code == 401 else 4403)
            logger.debug("WebSocket отклонён: %s", error.message)
            return

    hub = get_hub()
    queue = hub.subscribe(principal.agent_id, topics)
    await websocket.accept()
    try:
        for event, delivery_id in backlog:
            await websocket.send_json(
                {
                    "type": "delivery",
                    "delivery_id": delivery_id,
                    "event": EventRead.model_validate(event).model_dump(mode="json"),
                }
            )

        while True:
            try:
                message = await asyncio.wait_for(queue.get(), timeout=WS_PING_INTERVAL)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "ping"})
                continue
            await websocket.send_json({"type": "event", **message})
    except WebSocketDisconnect:
        pass
    finally:
        hub.unsubscribe(principal.agent_id, queue)
        if websocket.client_state is WebSocketState.CONNECTED:
            with contextlib.suppress(Exception):
                await websocket.close()


__all__ = ["router"]
