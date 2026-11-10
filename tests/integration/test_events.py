"""Интеграционные тесты Event Bus API: publish, subscribe, poll, ack.

WebSocket проверяется отдельно — в ``test_events_ws.py``: ``TestClient`` требует
синхронного контекста, а здесь весь контур асинхронный.
"""

from __future__ import annotations

import httpx

ADMIN_HEADERS = {"X-API-Key": "am_admin_test-key"}


async def register(
    client: httpx.AsyncClient,
    name: str,
    capabilities: list[str],
    role: str = "worker",
) -> dict:
    response = await client.post(
        "/api/v1/agents/register",
        headers=ADMIN_HEADERS,
        json={"name": name, "capabilities": capabilities, "role": role},
    )
    assert response.status_code == 201, response.text
    return response.json()


def key(payload: dict) -> dict[str, str]:
    return {"X-API-Key": payload["api_key"]}


async def publish(client: httpx.AsyncClient, sender: dict, topic: str, payload: dict) -> dict:
    response = await client.post(
        "/api/v1/events/publish",
        headers=key(sender),
        json={"topic": topic, "payload": payload},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def poll(client: httpx.AsyncClient, subscriber: dict) -> list[dict]:
    response = await client.post("/api/v1/events/poll", headers=key(subscriber))
    assert response.status_code == 200, response.text
    return response.json()


class TestEventPublish:
    async def test_publish_without_subscribers_is_still_stored(
        self, client: httpx.AsyncClient
    ) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        result = await publish(client, publisher, "task.routed", {"task_id": "tsk_1"})

        assert result["subscribers"] == 0
        assert result["event"]["topic"] == "task.routed"

        history = await client.get("/api/v1/events", headers=key(publisher))
        assert [item["id"] for item in history.json()] == [result["event"]["id"]]

    async def test_publish_notifies_matching_subscribers(self, client: httpx.AsyncClient) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        subscriber = await register(client, "Subscriber Agent", ["data_analysis"])

        subscribe = await client.post(
            "/api/v1/events/subscribe", headers=key(subscriber), json={"topic": "task.*"}
        )
        assert subscribe.status_code == 201

        result = await publish(client, publisher, "task.routed", {"task_id": "tsk_1"})
        assert result["subscribers"] == 1

    async def test_topic_is_normalized(self, client: httpx.AsyncClient) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        result = await publish(client, publisher, "  Incident.Critical  ", {})
        assert result["event"]["topic"] == "incident.critical"

    async def test_publish_requires_permission(self, client: httpx.AsyncClient) -> None:
        outsider = await register(client, "Outsider Agent", ["data_analysis"])
        await client.delete(
            f"/api/v1/permissions/{outsider['agent']['id']}/events:publish",
            headers=ADMIN_HEADERS,
        )
        response = await client.post(
            "/api/v1/events/publish",
            headers=key(outsider),
            json={"topic": "task.routed", "payload": {}},
        )
        assert response.status_code == 403
        assert response.json()["error"] == "forbidden"


class TestSubscriptionLifecycle:
    async def test_subscribe_is_idempotent(self, client: httpx.AsyncClient) -> None:
        subscriber = await register(client, "Subscriber Agent", ["data_analysis"])
        first = await client.post(
            "/api/v1/events/subscribe", headers=key(subscriber), json={"topic": "task.*"}
        )
        second = await client.post(
            "/api/v1/events/subscribe", headers=key(subscriber), json={"topic": "task.*"}
        )

        assert first.json()["id"] == second.json()["id"]
        mine = await client.get("/api/v1/events/subscriptions/me", headers=key(subscriber))
        assert len(mine.json()) == 1

    async def test_unsubscribe_stops_new_deliveries(self, client: httpx.AsyncClient) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        subscriber = await register(client, "Subscriber Agent", ["data_analysis"])
        await client.post(
            "/api/v1/events/subscribe", headers=key(subscriber), json={"topic": "task.*"}
        )

        removed = await client.delete("/api/v1/events/subscribe/task.*", headers=key(subscriber))
        assert removed.json()["removed"] is True

        result = await publish(client, publisher, "task.routed", {})
        assert result["subscribers"] == 0

    async def test_unknown_unsubscribe_returns_false(self, client: httpx.AsyncClient) -> None:
        subscriber = await register(client, "Subscriber Agent", ["data_analysis"])
        removed = await client.delete("/api/v1/events/subscribe/task.*", headers=key(subscriber))
        assert removed.json()["removed"] is False


class TestDelivery:
    async def test_poll_returns_envelope_then_ack_closes_it(
        self, client: httpx.AsyncClient
    ) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        subscriber = await register(client, "Subscriber Agent", ["data_analysis"])
        await client.post(
            "/api/v1/events/subscribe", headers=key(subscriber), json={"topic": "incident.*"}
        )

        published = await publish(client, publisher, "incident.created", {"orders": 47})
        envelopes = await poll(client, subscriber)

        assert len(envelopes) == 1
        assert envelopes[0]["event"]["id"] == published["event"]["id"]
        assert envelopes[0]["event"]["payload"] == {"orders": 47}

        acked = await client.post(
            "/api/v1/events/ack",
            headers=key(subscriber),
            json={"delivery_ids": [envelopes[0]["delivery_id"]]},
        )
        assert acked.json() == {"acked": 1}
        assert await poll(client, subscriber) == []

    async def test_events_published_before_subscribe_are_not_delivered(
        self, client: httpx.AsyncClient
    ) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        subscriber = await register(client, "Subscriber Agent", ["data_analysis"])

        await publish(client, publisher, "task.routed", {})
        await client.post("/api/v1/events/subscribe", headers=key(subscriber), json={"topic": "*"})

        assert await poll(client, subscriber) == []

    async def test_non_matching_topic_is_not_delivered(self, client: httpx.AsyncClient) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        subscriber = await register(client, "Subscriber Agent", ["data_analysis"])
        await client.post(
            "/api/v1/events/subscribe", headers=key(subscriber), json={"topic": "task.*"}
        )

        await publish(client, publisher, "context.published", {})
        assert await poll(client, subscriber) == []

    async def test_ack_ignores_foreign_and_unknown_ids(self, client: httpx.AsyncClient) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        subscriber = await register(client, "Subscriber Agent", ["data_analysis"])
        other = await register(client, "Other Agent", ["data_analysis"])

        # Подписываемся.
        await client.post("/api/v1/events/subscribe", headers=key(subscriber), json={"topic": "*"})
        await client.post("/api/v1/events/subscribe", headers=key(other), json={"topic": "*"})

        # Публикуем.
        await publish(client, publisher, "task.routed", {})
        mine = await poll(client, subscriber)
        theirs = await poll(client, other)

        # Вешаем на чужой конверт и несуществующий.
        ids = [mine[0]["delivery_id"], theirs[0]["delivery_id"], "del_missing"]
        acked = await client.post(
            "/api/v1/events/ack", headers=key(subscriber), json={"delivery_ids": ids}
        )
        assert acked.json() == {"acked": 1}
        # Чужой конверт закрыт не был.
        assert len(await poll(client, other)) == 1

    async def test_offline_subscriber_collects_backlog(self, client: httpx.AsyncClient) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        subscriber = await register(client, "Subscriber Agent", ["data_analysis"])
        await client.post(
            "/api/v1/events/subscribe", headers=key(subscriber), json={"topic": "incident"}
        )

        for number in range(3):
            await publish(client, publisher, "incident", {"n": number})

        envelopes = await poll(client, subscriber)
        assert [item["event"]["payload"]["n"] for item in envelopes] == [0, 1, 2]

    async def test_stats_counts_events_and_unread(self, client: httpx.AsyncClient) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        subscriber = await register(client, "Subscriber Agent", ["data_analysis"])
        await client.post("/api/v1/events/subscribe", headers=key(subscriber), json={"topic": "*"})
        await publish(client, publisher, "task.routed", {})

        stats = await client.get("/api/v1/events/stats", headers=key(subscriber))
        assert stats.status_code == 200
        data = stats.json()
        assert data["events"] == 1
        assert data["subscriptions"] == 1
        assert data["pending_deliveries"] == 1
        assert data["unread_for_caller"] == 1

    async def test_event_card_by_id(self, client: httpx.AsyncClient) -> None:
        publisher = await register(client, "Publisher Agent", ["data_analysis"])
        published = await publish(client, publisher, "task.routed", {"x": 1})

        card = await client.get(
            f"/api/v1/events/{published['event']['id']}", headers=key(publisher)
        )
        assert card.json()["payload"] == {"x": 1}

        missing = await client.get("/api/v1/events/evt_absent", headers=key(publisher))
        assert missing.status_code == 404
