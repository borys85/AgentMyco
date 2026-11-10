"""Юнит-тесты Event Bus: совпадение топиков и realtime-хаб."""

from __future__ import annotations

import asyncio

import pytest

from agentmyco.repositories.event_repo import topic_matches
from agentmyco.services.realtime import RealtimeHub


class TestTopicMatching:
    def test_exact_match(self) -> None:
        assert topic_matches("task.routed", "task.routed")

    def test_mismatch(self) -> None:
        assert not topic_matches("task.routed", "task.started")

    def test_wildcard_suffix(self) -> None:
        assert topic_matches("task.*", "task.routed")
        assert topic_matches("task.*", "task.completed")
        assert not topic_matches("task.*", "context.published")

    def test_wildcard_all(self) -> None:
        assert topic_matches("*", "anything.happens")

    def test_case_insensitive(self) -> None:
        # Топик приходит из JSON-агента; «Task.*» обязан ловить «task.routed».
        assert topic_matches("Task.*", "task.routed")
        assert topic_matches("TASK.ROUTED", "task.routed")

    def test_prefix_wildcard_does_not_cross_words(self) -> None:
        assert not topic_matches("task.*", "tasks.routed")


class TestRealtimeHub:
    def test_publish_reaches_connected_subscriber(self) -> None:
        hub = RealtimeHub()
        queue = hub.subscribe("agt_1", ("task.*",))
        event = {"topic": "task.routed", "payload": {}}

        assert hub.publish("agt_1", event["topic"], event) == 1
        assert queue.get_nowait() == event

    def test_topic_filter_drops_unrelated(self) -> None:
        hub = RealtimeHub()
        queue = hub.subscribe("agt_1", ("task.*",))

        assert hub.publish("agt_1", "context.published", {"topic": "context.published"}) == 0
        assert queue.empty()

    def test_no_topics_means_all_events(self) -> None:
        hub = RealtimeHub()
        queue = hub.subscribe("agt_1")

        assert hub.publish("agt_1", "any", {"topic": "any"}) == 1
        assert not queue.empty()

    def test_other_agent_is_not_notified(self) -> None:
        hub = RealtimeHub()
        queue = hub.subscribe("agt_2", ("task.*",))

        assert hub.publish("agt_1", "task.routed", {"topic": "task.routed"}) == 0
        assert queue.empty()

    def test_unsubscribe_stops_delivery(self) -> None:
        hub = RealtimeHub()
        queue = hub.subscribe("agt_1")
        hub.unsubscribe("agt_1", queue)

        assert hub.publish("agt_1", "task.routed", {"topic": "task.routed"}) == 0
        assert hub.connected_agents() == []

    def test_full_queue_skips_push_without_error(self) -> None:
        # Медленный читатель не должен ронять публикацию: событие останется
        # недоставленным в БД и будет забрано через poll.
        from agentmyco.services.realtime import QUEUE_MAXSIZE

        hub = RealtimeHub()
        hub.subscribe("agt_1")
        for _ in range(QUEUE_MAXSIZE):
            hub.publish("agt_1", "task.routed", {"topic": "task.routed"})

        assert hub.publish("agt_1", "task.routed", {"topic": "task.routed"}) == 0

    def test_connection_count_tracks_queues(self) -> None:
        hub = RealtimeHub()
        first = hub.subscribe("agt_1")
        hub.subscribe("agt_1")
        assert hub.connection_count == 2

        hub.unsubscribe("agt_1", first)
        assert hub.connection_count == 1


class TestHubAsync:
    async def test_queue_is_readable_from_consumer(self) -> None:
        hub = RealtimeHub()
        queue = hub.subscribe("agt_1")

        async def consume() -> dict:
            return await asyncio.wait_for(queue.get(), timeout=1.0)

        task = asyncio.create_task(consume())
        await asyncio.sleep(0)
        hub.publish("agt_1", "task.routed", {"topic": "task.routed", "payload": {"x": 1}})

        assert (await task)["topic"] == "task.routed"


if __name__ == "__main__":
    pytest.main([__file__])
