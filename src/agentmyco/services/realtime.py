"""Realtime-хаб для push-доставки событий через WebSocket.

Одно WebSocket-соединение — одна очередь читателя. Хаб живёт в памяти процесса:
при нескольких воркерах push получит только тот процесс, где опубликовано
событие, а history и poll через БД работают в любом случае. Для горизонтального
масштабирования хаб заменяется на Redis pub/sub — интерфейс не меняется.

Если очередь переполнена (агент читает медленно), событие не выбрасывается с
гарантией: оно остаётся недоставленным в БД и будет забрано через poll.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

QUEUE_MAXSIZE = 200

Connection = tuple[asyncio.Queue[dict[str, Any]], tuple[str, ...]]


class RealtimeHub:
    def __init__(self) -> None:
        self._connections: dict[str, set[Connection]] = defaultdict(set)

    def subscribe(self, agent_id: str, topics: tuple[str, ...] = ()) -> asyncio.Queue:
        """Регистрирует поток читателя. Пустой ``topics`` — подписка на всё."""

        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
        self._connections[agent_id].add((queue, tuple(t.lower() for t in topics)))
        return queue

    def unsubscribe(self, agent_id: str, queue: asyncio.Queue) -> None:
        connections = self._connections.get(agent_id)
        if not connections:
            return
        for connection in list(connections):
            if connection[0] is queue:
                connections.discard(connection)
        if not connections:
            self._connections.pop(agent_id, None)

    def publish(self, agent_id: str, topic: str, message: dict[str, Any]) -> int:
        """Кладёт сообщение во все подходящие потоки агента.

        Топик передаётся отдельным аргументом: форма сообщения хабу не важна,
        ему нужно только правило фильтрации по подписке. Возвращает число
        потоков, принявших сообщение.
        """

        from agentmyco.repositories.event_repo import topic_matches

        delivered = 0
        for queue, topics in list(self._connections.get(agent_id, ())):
            if topics and not any(topic_matches(pattern, topic) for pattern in topics):
                continue
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                continue
            delivered += 1
        return delivered

    def connected_agents(self) -> list[str]:
        return sorted(self._connections)

    @property
    def connection_count(self) -> int:
        return sum(len(connections) for connections in self._connections.values())


_hub: RealtimeHub | None = None


def get_hub() -> RealtimeHub:
    """Singleton хаба на процесс (тот же стиль, что у ``get_vector_store``)."""

    global _hub
    if _hub is None:
        _hub = RealtimeHub()
    return _hub


def set_hub(hub: RealtimeHub | None) -> None:
    """Инжекция хаба (тесты, сценарии)."""

    global _hub
    _hub = hub
