"""Интеграционные тесты REST API (ASGI-транспорт, реальная схема БД)."""

from __future__ import annotations

import httpx
import pytest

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


class TestAgentsApi:
    async def test_register_returns_key_once_and_grants_role_permissions(
        self, client: httpx.AsyncClient
    ) -> None:
        agent = await register(client, "Support Agent", ["ticket_analysis", "sentiment_detection"])
        agent_id = agent["agent"]["id"]

        assert agent["api_key"].startswith(f"am_{agent_id}_")
        permissions = (
            await client.get(f"/api/v1/agents/{agent_id}/permissions", headers=ADMIN_HEADERS)
        ).json()
        assert "context:publish" in permissions
        assert "tasks:submit" not in permissions

    async def test_duplicate_name_conflicts(self, client: httpx.AsyncClient) -> None:
        await register(client, "Support Agent", ["ticket_analysis"])
        response = await client.post(
            "/api/v1/agents/register",
            headers=ADMIN_HEADERS,
            json={"name": "support agent", "capabilities": ["x"]},
        )
        assert response.status_code == 409
        assert response.json()["error"] == "conflict"

    async def test_capabilities_are_validated(self, client: httpx.AsyncClient) -> None:
        response = await client.post(
            "/api/v1/agents/register",
            headers=ADMIN_HEADERS,
            json={"name": "No Caps", "capabilities": []},
        )
        assert response.status_code == 422

    async def test_requests_without_key_are_unauthorized(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/api/v1/agents")).status_code == 401

    async def test_forged_key_is_unauthorized(self, client: httpx.AsyncClient) -> None:
        agent = await register(client, "Support Agent", ["ticket_analysis"])
        forged = {"X-API-Key": f"am_{agent['agent']['id']}_deadbeef"}
        assert (await client.get("/api/v1/agents", headers=forged)).status_code == 401

    async def test_discovery_ranks_by_capability_coverage(self, client: httpx.AsyncClient) -> None:
        await register(client, "Support Agent", ["ticket_analysis", "sentiment_detection"])
        await register(client, "Analytics Agent", ["data_analysis"])

        response = await client.get(
            "/api/v1/agents/discover",
            headers=ADMIN_HEADERS,
            params=[("capabilities", "ticket_analysis"), ("capabilities", "sentiment_detection")],
        )
        assert response.status_code == 200
        results = response.json()
        assert [item["agent"]["name"] for item in results] == ["Support Agent"]
        assert results[0]["match_score"] == pytest.approx(1.0)

    async def test_heartbeat_rejected_for_another_agent(self, client: httpx.AsyncClient) -> None:
        support = await register(client, "Support Agent", ["ticket_analysis"])
        analytics = await register(client, "Analytics Agent", ["data_analysis"])
        response = await client.post(
            f"/api/v1/agents/{support['agent']['id']}/heartbeat", headers=key(analytics)
        )
        assert response.status_code == 403

    async def test_deactivated_agent_cannot_authorize(self, client: httpx.AsyncClient) -> None:
        agent = await register(client, "Support Agent", ["ticket_analysis"])
        await client.delete(f"/api/v1/agents/{agent['agent']['id']}", headers=ADMIN_HEADERS)
        assert (await client.get("/api/v1/agents", headers=key(agent))).status_code == 403


class TestContextApi:
    async def test_publish_then_semantic_query_respects_access_control(
        self, client: httpx.AsyncClient
    ) -> None:
        support = await register(client, "Support Agent", ["ticket_analysis"])
        analytics = await register(client, "Analytics Agent", ["data_analysis"])
        outsider = await register(client, "Outsider Agent", ["data_analysis"])

        published = await client.post(
            "/api/v1/context/publish",
            headers=key(support),
            json={
                "content": (
                    "КРИТИЧЕСКИЙ ИНЦИДЕНТ: 47 жалоб на медленную доставку, "
                    "срок вырос с 2 до 7 дней"
                ),
                "category": "customer_complaints",
                "priority": "critical",
                "access_control": [analytics["agent"]["id"]],
                "extra_metadata": {"region": "moscow"},
            },
        )
        assert published.status_code == 201

        allowed = await client.post(
            "/api/v1/context/query",
            headers=key(analytics),
            json={"query": "клиенты недовольны сроками получения заказов", "n_results": 5},
        )
        assert allowed.status_code == 200
        hits = allowed.json()["hits"]
        assert len(hits) == 1
        assert hits[0]["id"] == published.json()["id"]

        blocked = await client.post(
            "/api/v1/context/query",
            headers=key(outsider),
            json={"query": "клиенты недовольны сроками получения заказов", "n_results": 5},
        )
        assert blocked.json()["hits"] == []

    async def test_owner_always_reads_own_context(self, client: httpx.AsyncClient) -> None:
        support = await register(client, "Support Agent", ["ticket_analysis"])
        await client.post(
            "/api/v1/context/publish",
            headers=key(support),
            json={"content": "внутренняя заметка поддержки", "access_control": []},
        )
        response = await client.post(
            "/api/v1/context/query",
            headers=key(support),
            json={"query": "заметка поддержки", "n_results": 5},
        )
        assert len(response.json()["hits"]) == 1

    async def test_public_context_is_visible_to_everyone(self, client: httpx.AsyncClient) -> None:
        support = await register(client, "Support Agent", ["ticket_analysis"])
        outsider = await register(client, "Outsider Agent", ["data_analysis"])
        await client.post(
            "/api/v1/context/publish",
            headers=key(support),
            json={"content": "публичный отчёт о доставке", "access_control": ["*"]},
        )
        response = await client.post(
            "/api/v1/context/query",
            headers=key(outsider),
            json={"query": "отчёт о доставке", "n_results": 5},
        )
        assert len(response.json()["hits"]) == 1

    async def test_filters_are_applied_after_vector_search(self, client: httpx.AsyncClient) -> None:
        support = await register(client, "Support Agent", ["ticket_analysis"])
        for priority in ("critical", "low"):
            await client.post(
                "/api/v1/context/publish",
                headers=key(support),
                json={"content": "жалобы на доставку", "priority": priority},
            )
        response = await client.post(
            "/api/v1/context/query",
            headers=key(support),
            json={
                "query": "жалобы на доставку",
                "filters": {"priority": "critical"},
                "n_results": 5,
            },
        )
        hits = response.json()["hits"]
        assert [hit["metadata"]["priority"] for hit in hits] == ["critical"]

    async def test_expired_context_is_not_returned(self, client: httpx.AsyncClient) -> None:
        support = await register(client, "Support Agent", ["ticket_analysis"])
        await client.post(
            "/api/v1/context/publish",
            headers=key(support),
            json={"content": "жалобы на доставку", "ttl_seconds": 1},
        )
        import asyncio

        await asyncio.sleep(1.1)
        response = await client.post(
            "/api/v1/context/query",
            headers=key(support),
            json={"query": "жалобы на доставку", "n_results": 5},
        )
        assert response.json()["hits"] == []

    async def test_delete_is_allowed_for_owner_only(self, client: httpx.AsyncClient) -> None:
        support = await register(client, "Support Agent", ["ticket_analysis"])
        outsider = await register(client, "Outsider Agent", ["data_analysis"])
        published = await client.post(
            "/api/v1/context/publish", headers=key(support), json={"content": "жалобы на доставку"}
        )
        context_id = published.json()["id"]

        assert (
            await client.delete(f"/api/v1/context/{context_id}", headers=key(outsider))
        ).status_code == 403
        assert (
            await client.delete(f"/api/v1/context/{context_id}", headers=key(support))
        ).status_code == 204
        assert (
            await client.get(f"/api/v1/context/{context_id}", headers=key(support))
        ).status_code == 404

    async def test_empty_content_is_rejected(self, client: httpx.AsyncClient) -> None:
        support = await register(client, "Support Agent", ["ticket_analysis"])
        response = await client.post(
            "/api/v1/context/publish", headers=key(support), json={"content": ""}
        )
        assert response.status_code == 422


class TestTasksApi:
    async def test_task_is_routed_to_capable_agent_and_completed(
        self, client: httpx.AsyncClient
    ) -> None:
        support = await register(
            client, "Support Agent", ["ticket_analysis", "sentiment_detection"]
        )
        manager = await register(client, "Manager Agent", ["decision_making"], role="manager")

        submitted = await client.post(
            "/api/v1/tasks/submit",
            headers=key(manager),
            json={
                "description": "Найти первопричину задержек доставки",
                "required_capabilities": ["ticket_analysis", "sentiment_detection"],
                "priority": "critical",
            },
        )
        assert submitted.status_code == 201
        task_id = submitted.json()["id"]

        routed = await client.post(f"/api/v1/tasks/{task_id}/route", headers=key(manager))
        assert routed.status_code == 200
        assert routed.json()["assigned_to"] == support["agent"]["id"]
        assert routed.json()["status"] == "routed"

        # Начать и закрыть задачу может только назначенный агент.
        assert (
            await client.post(f"/api/v1/tasks/{task_id}/start", headers=key(manager))
        ).status_code == 403
        assert (
            await client.post(f"/api/v1/tasks/{task_id}/start", headers=key(support))
        ).status_code == 200

        result = await client.post(
            f"/api/v1/tasks/{task_id}/result",
            headers=key(support),
            json={"result": {"root_cause": "перегрузка хаба МСК-4"}},
        )
        assert result.json()["status"] == "completed"
        assert result.json()["result"]["root_cause"] == "перегрузка хаба МСК-4"

    async def test_worker_cannot_submit_tasks_until_granted(
        self, client: httpx.AsyncClient
    ) -> None:
        worker = await register(client, "Worker Agent", ["data_analysis"])
        payload = {"description": "проверить гипотезу", "required_capabilities": ["data_analysis"]}

        denied = await client.post("/api/v1/tasks/submit", headers=key(worker), json=payload)
        assert denied.status_code == 403

        granted = await client.post(
            "/api/v1/permissions/grant",
            headers=ADMIN_HEADERS,
            json={"agent_id": worker["agent"]["id"], "permission": "tasks:submit"},
        )
        assert granted.status_code == 201
        assert (
            await client.post("/api/v1/tasks/submit", headers=key(worker), json=payload)
        ).status_code == 201

    async def test_route_fails_when_no_agent_covers_requirements(
        self, client: httpx.AsyncClient
    ) -> None:
        manager = await register(client, "Manager Agent", ["decision_making"], role="manager")
        submitted = await client.post(
            "/api/v1/tasks/submit",
            headers=key(manager),
            json={"description": "починить кластер", "required_capabilities": ["kubernetes"]},
        )
        response = await client.post(
            f"/api/v1/tasks/{submitted.json()['id']}/route", headers=key(manager)
        )
        assert response.status_code == 422
        assert response.json()["error"] == "no_capable_agent"

    async def test_two_agents_are_combined_when_required_capabilities_are_split(
        self, client: httpx.AsyncClient
    ) -> None:
        manager = await register(client, "Manager Agent", ["decision_making"], role="manager")
        await register(client, "Analytics Agent", ["data_analysis"])
        await register(client, "Logistics Agent", ["delivery_tracking"])

        submitted = await client.post(
            "/api/v1/tasks/submit",
            headers=key(manager),
            json={
                "description": "расследовать задержки",
                "required_capabilities": ["data_analysis", "delivery_tracking"],
            },
        )
        routed = await client.post(
            f"/api/v1/tasks/{submitted.json()['id']}/route", headers=key(manager)
        )
        assert len(routed.json()["assignees"]) == 2

    async def test_task_can_be_routed_only_once(self, client: httpx.AsyncClient) -> None:
        manager = await register(client, "Manager Agent", ["decision_making"], role="manager")
        await register(client, "Analytics Agent", ["data_analysis"])
        submitted = await client.post(
            "/api/v1/tasks/submit",
            headers=key(manager),
            json={"description": "анализ", "required_capabilities": ["data_analysis"]},
        )
        task_id = submitted.json()["id"]
        assert (
            await client.post(f"/api/v1/tasks/{task_id}/route", headers=key(manager))
        ).status_code == 200
        assert (
            await client.post(f"/api/v1/tasks/{task_id}/route", headers=key(manager))
        ).status_code == 409

    async def test_unknown_task_returns_404(self, client: httpx.AsyncClient) -> None:
        manager = await register(client, "Manager Agent", ["decision_making"], role="manager")
        response = await client.get("/api/v1/tasks/tsk_missing", headers=key(manager))
        assert response.status_code == 404


class TestAuditApi:
    async def test_full_chain_is_recorded(self, client: httpx.AsyncClient) -> None:
        support = await register(client, "Support Agent", ["ticket_analysis"])
        manager = await register(client, "Manager Agent", ["decision_making"], role="manager")

        published = await client.post(
            "/api/v1/context/publish", headers=key(support), json={"content": "жалобы на доставку"}
        )
        submitted = await client.post(
            "/api/v1/tasks/submit",
            headers=key(manager),
            json={"description": "разобраться", "required_capabilities": ["ticket_analysis"]},
        )
        await client.post(f"/api/v1/tasks/{submitted.json()['id']}/route", headers=key(manager))

        logs = (await client.get("/api/v1/audit/logs", headers=key(manager))).json()
        actions = {entry["action"] for entry in logs}
        assert {"agent.register", "context.publish", "task.submit", "task.route"} <= actions
        assert published.json()["id"] in {entry.get("resource_id") for entry in logs}

    async def test_worker_cannot_read_audit_log(self, client: httpx.AsyncClient) -> None:
        worker = await register(client, "Worker Agent", ["data_analysis"])
        assert (await client.get("/api/v1/audit/logs", headers=key(worker))).status_code == 403

    async def test_export_as_csv(self, client: httpx.AsyncClient) -> None:
        manager = await register(client, "Manager Agent", ["decision_making"], role="manager")
        response = await client.get(
            "/api/v1/audit/export", headers=key(manager), params={"format": "csv"}
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/csv")
        assert "action" in response.text.splitlines()[0]

    async def test_verify_reports_valid_chain(self, client: httpx.AsyncClient) -> None:
        manager = await register(client, "Manager Agent", ["decision_making"], role="manager")
        await client.post(
            "/api/v1/context/publish",
            headers=key(manager),
            json={"content": "проверка hash-цепочки журнала"},
        )

        response = await client.get("/api/v1/audit/verify", headers=key(manager))
        assert response.status_code == 200
        report = response.json()
        assert report["ok"] is True
        assert report["checked"] >= 2
        assert report["broken_at"] is None

    async def test_tampered_entry_breaks_chain(self, client: httpx.AsyncClient, session) -> None:
        from sqlalchemy import text

        manager = await register(client, "Manager Agent", ["decision_making"], role="manager")
        await client.post(
            "/api/v1/context/publish",
            headers=key(manager),
            json={"content": "запись для подмены"},
        )

        await session.execute(
            text("UPDATE audit_logs SET detail = :detail WHERE seq = 1"),
            {"detail": '{"tampered": true}'},
        )
        await session.commit()

        report = (await client.get("/api/v1/audit/verify", headers=key(manager))).json()
        assert report["ok"] is False
        assert report["broken_at"]
        assert report["reason"]

    async def test_worker_cannot_verify_audit_log(self, client: httpx.AsyncClient) -> None:
        worker = await register(client, "Worker Agent", ["data_analysis"])
        assert (await client.get("/api/v1/audit/verify", headers=key(worker))).status_code == 403


class TestPermissionsApi:
    async def test_validate_reports_current_state(self, client: httpx.AsyncClient) -> None:
        manager = await register(client, "Manager Agent", ["decision_making"], role="manager")
        worker = await register(client, "Worker Agent", ["data_analysis"])
        body = {"agent_id": worker["agent"]["id"], "permission": "tasks:submit"}

        assert (
            await client.post("/api/v1/permissions/validate", headers=key(manager), json=body)
        ).json()["allowed"] is False

        await client.post(
            "/api/v1/permissions/grant",
            headers=ADMIN_HEADERS,
            json={"agent_id": worker["agent"]["id"], "permission": "tasks:submit"},
        )
        assert (
            await client.post("/api/v1/permissions/validate", headers=key(manager), json=body)
        ).json()["allowed"] is True

    async def test_revoke_removes_permission(self, client: httpx.AsyncClient) -> None:
        worker = await register(client, "Worker Agent", ["data_analysis"])
        await client.delete(
            f"/api/v1/permissions/{worker['agent']['id']}/context:read", headers=ADMIN_HEADERS
        )
        permissions = (
            await client.get(f"/api/v1/permissions/{worker['agent']['id']}", headers=ADMIN_HEADERS)
        ).json()["permissions"]
        assert "context:read" not in permissions

    async def test_unknown_permission_name_is_rejected(self, client: httpx.AsyncClient) -> None:
        worker = await register(client, "Worker Agent", ["data_analysis"])
        response = await client.post(
            "/api/v1/permissions/grant",
            headers=ADMIN_HEADERS,
            json={"agent_id": worker["agent"]["id"], "permission": "launch:missiles"},
        )
        assert response.status_code == 409

    async def test_worker_cannot_grant_permissions(self, client: httpx.AsyncClient) -> None:
        worker = await register(client, "Worker Agent", ["data_analysis"])
        response = await client.post(
            "/api/v1/permissions/grant",
            headers=key(worker),
            json={"agent_id": worker["agent"]["id"], "permission": "tasks:submit"},
        )
        assert response.status_code == 403
