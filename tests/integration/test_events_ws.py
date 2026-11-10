"""WebSocket-контур Event Bus: авторизация, backlog, live-события.

``TestClient`` несовместим с async-контурами pytest (portal требует синхронного
вызова), поэтому хендлер вызывается напрямую с fake-сокетом: тест проверяет сам
код ``event_stream``, а не транспорт Starlette.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from starlette.websockets import WebSocketDisconnect

from agentmyco.api.v1.events import event_stream
from agentmyco.services.realtime import get_hub

ADMIN_HEADERS = {"X-API-Key": "am_admin_test-key"}


class FakeWebSocket:
    """Минимальный контракт WebSocket, который использует ``event_stream``."""

    def __init__(self, query: dict[str, str]) -> None:
        self.query_params = query
        self.client_state = "connected"
        self.accepted = False
        self.closed_code: int | None = None
        self.sent: list[dict] = []
        self._limit: int | None = None

    def disconnect_after(self, count: int) -> None:
        """Оборвать соединение после отправки ``count`` сообщений."""

        self._limit = count

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int = 1000) -> None:
        self.closed_code = code
        self.client_state = "disconnected"

    async def send_json(self, message: dict) -> None:
        self.sent.append(message)
        if self._limit is not None and len(self.sent) >= self._limit:
            self.client_state = "disconnected"
            raise WebSocketDisconnect()

    def delivered(self) -> list[dict]:
        return [item for item in self.sent if item.get("type") in {"event", "delivery"}]


async def register(client: httpx.AsyncClient, name: str) -> dict:
    response = await client.post(
        "/api/v1/agents/register",
        headers=ADMIN_HEADERS,
        json={"name": name, "capabilities": ["data_analysis"]},
    )
    assert response.status_code == 201, response.text
    return response.json()


def key(payload: dict) -> dict[str, str]:
    return {"X-API-Key": payload["api_key"]}


def query(payload: dict) -> dict[str, str]:
    """WebSocket не умеет заголовки — ключ уходит в query-параметре."""

    return {"api_key": payload["api_key"]}


async def subscribe(client: httpx.AsyncClient, agent: dict, topic: str) -> None:
    response = await client.post(
        "/api/v1/events/subscribe", headers=key(agent), json={"topic": topic}
    )
    assert response.status_code == 201, response.text


async def publish(client: httpx.AsyncClient, sender: dict, topic: str, payload: dict) -> None:
    response = await client.post(
        "/api/v1/events/publish",
        headers=key(sender),
        json={"topic": topic, "payload": payload},
    )
    assert response.status_code == 201, response.text


async def wait_for(predicate, timeout: float = 2.0) -> None:
    for _ in range(int(timeout / 0.01)):
        if predicate():
            return
        await asyncio.sleep(0.01)
    pytest.fail("Условие не наступило за отведённое время")


class TestWebsocketStream:
    async def test_bad_key_closes_handshake_without_accept(self) -> None:
        socket = FakeWebSocket({"api_key": "am_agt_absent_deadbeef"})

        await event_stream(socket)

        assert not socket.accepted
        assert socket.closed_code == 4401

    async def test_missing_key_is_rejected(self) -> None:
        socket = FakeWebSocket({})

        await event_stream(socket)

        assert not socket.accepted
        assert socket.closed_code == 4401

    async def test_backlog_delivered_on_connect(self, client: httpx.AsyncClient) -> None:
        publisher = await register(client, "Publisher Agent")
        subscriber = await register(client, "Subscriber Agent")
        await subscribe(client, subscriber, "task.*")
        await publish(client, publisher, "task.routed", {"n": 1})
        await publish(client, publisher, "task.routed", {"n": 2})

        socket = FakeWebSocket(query(subscriber))
        socket.disconnect_after(2)

        await event_stream(socket)

        backlog = socket.delivered()
        assert [item["event"]["payload"]["n"] for item in backlog] == [1, 2]
        assert all(item["type"] == "delivery" for item in backlog)

    async def test_live_event_pushed_after_backlog(self, client: httpx.AsyncClient) -> None:
        publisher = await register(client, "Publisher Agent")
        subscriber = await register(client, "Subscriber Agent")
        await subscribe(client, subscriber, "task.*")
        await publish(client, publisher, "task.routed", {"n": 1})

        socket = FakeWebSocket(query(subscriber))
        socket.disconnect_after(2)  # backlog + live-событие

        stream = asyncio.create_task(event_stream(socket))
        await wait_for(lambda: len(socket.sent) >= 1)
        await publish(client, publisher, "task.routed", {"n": 2})
        await asyncio.wait_for(stream, timeout=5.0)

        delivered = socket.delivered()
        assert [item["event"]["payload"]["n"] for item in delivered] == [1, 2]
        assert [item["type"] for item in delivered] == ["delivery", "event"]
        # Live-событие тоже несёт delivery_id — его надо подтвердить через ack.
        assert delivered[1]["delivery_id"]

    async def test_disconnected_agent_is_removed_from_hub(self, client: httpx.AsyncClient) -> None:
        subscriber = await register(client, "Subscriber Agent")
        hub = get_hub()

        socket = FakeWebSocket(query(subscriber))
        socket.disconnect_after(1)
        stream = asyncio.create_task(event_stream(socket))
        await wait_for(lambda: subscriber["agent"]["id"] in hub.connected_agents())

        # Отправка события в хаб обрывает соединение после первого сообщения:
        # хендлер обязан снять подписку хаба, иначе соединения накапливаются.
        hub.publish(subscriber["agent"]["id"], "task.routed", {"delivery_id": None, "event": {}})
        await asyncio.wait_for(stream, timeout=5.0)

        assert hub.connected_agents() == []
