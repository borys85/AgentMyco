"""Тонкий HTTP-клиент AgentMesh для агентов и сценариев.

Работает в двух режимах:

* in-process через ASGI-транспорт (по умолчанию) — сценарий и тесты запускаются
  одной командой, без поднятого сервера;
* по сети, если передан ``base_url`` — для демо с запущенным ``uvicorn``.
"""

from __future__ import annotations

from typing import Any

import httpx


class AgentMeshClient:
    def __init__(self, base_url: str | None = None, admin_api_key: str | None = None) -> None:
        self._admin_api_key = admin_api_key
        self._is_inprocess = base_url is None
        if base_url:
            self._client = httpx.AsyncClient(base_url=base_url, timeout=30.0)
        else:
            from agentmesh.main import app

            self._client = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://agentmesh", timeout=30.0
            )

    async def __aenter__(self) -> AgentMeshClient:
        await self._client.__aenter__()
        if self._admin_api_key is None:
            from agentmesh.config import get_settings

            self._admin_api_key = get_settings().admin_api_key
        if self._is_inprocess:
            # ASGITransport не выполняет lifespan приложения, поэтому схему БД
            # создаём явно — иначе первый запрос упадёт с "no such table".
            from agentmesh.core.database import init_db

            await init_db()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self._client.__aexit__(*exc_info)

    async def _request(
        self, method: str, path: str, api_key: str | None = None, **kwargs: Any
    ) -> Any:
        headers = {"X-API-Key": api_key or self._admin_api_key or ""}
        response = await self._client.request(method, path, headers=headers, **kwargs)
        if response.status_code >= 400:
            raise ApiError(response.status_code, response.text)
        return response.json() if response.content else None

    # --- Registry ---

    async def register_agent(
        self,
        name: str,
        capabilities: list[str],
        role: str = "worker",
        description: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/agents/register",
            json={
                "name": name,
                "description": description,
                "capabilities": capabilities,
                "role": role,
                "extra_metadata": extra_metadata or {},
            },
        )

    async def discover(
        self, capabilities: list[str], api_key: str | None = None
    ) -> list[dict[str, Any]]:
        params = [("capabilities", cap) for cap in capabilities]
        return await self._request("GET", "/api/v1/agents/discover", api_key=api_key, params=params)

    # --- Context ---

    async def publish_context(
        self,
        api_key: str,
        content: str,
        category: str | None = None,
        priority: str = "normal",
        access_control: list[str] | None = None,
        extra_metadata: dict[str, Any] | None = None,
        ttl_seconds: int | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/context/publish",
            api_key=api_key,
            json={
                "content": content,
                "category": category,
                "priority": priority,
                "access_control": access_control or [],
                "extra_metadata": extra_metadata or {},
                "ttl_seconds": ttl_seconds,
            },
        )

    async def query_context(
        self,
        api_key: str,
        query: str,
        filters: dict[str, Any] | None = None,
        n_results: int = 5,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/context/query",
            api_key=api_key,
            json={"query": query, "filters": filters or {}, "n_results": n_results},
        )

    # --- Tasks ---

    async def submit_task(
        self,
        api_key: str,
        description: str,
        required_capabilities: list[str],
        priority: str = "normal",
        context_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/tasks/submit",
            api_key=api_key,
            json={
                "description": description,
                "required_capabilities": required_capabilities,
                "priority": priority,
                "context_refs": context_refs or [],
            },
        )

    async def route_task(self, api_key: str, task_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/tasks/{task_id}/route", api_key=api_key)

    async def start_task(self, api_key: str, task_id: str) -> dict[str, Any]:
        return await self._request("POST", f"/api/v1/tasks/{task_id}/start", api_key=api_key)

    async def submit_result(
        self, api_key: str, task_id: str, result: dict[str, Any], status: str = "completed"
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/api/v1/tasks/{task_id}/result",
            api_key=api_key,
            json={"status": status, "result": result},
        )

    async def get_task(self, api_key: str, task_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/v1/tasks/{task_id}", api_key=api_key)

    # --- Permissions / audit ---

    async def grant(self, agent_id: str, permission: str) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/api/v1/permissions/grant",
            json={"agent_id": agent_id, "permission": permission},
        )

    async def audit_logs(
        self, agent_id: str | None = None, action: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        params: dict[str, object] = {"limit": limit}
        if agent_id:
            params["agent_id"] = agent_id
        if action:
            params["action"] = action
        return await self._request("GET", "/api/v1/audit/logs", params=params)


class ApiError(Exception):
    def __init__(self, status_code: int, body: str) -> None:
        self.status_code = status_code
        self.body = body
        super().__init__(f"HTTP {status_code}: {body[:300]}")
