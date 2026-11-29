"""Rate limiting: скользящее окно, ключ вызывающего и HTTP-ответ 429."""

from __future__ import annotations

import asyncio
import hashlib

import pytest
from fastapi import FastAPI, WebSocket

from agentmyco.core.rate_limit import RateLimitMiddleware, SlidingWindowLimiter, client_key


def test_blocks_after_limit():
    limiter = SlidingWindowLimiter(3)
    assert [limiter.decide("k").allowed for _ in range(3)] == [True, True, True]

    decision = limiter.decide("k")
    assert decision.allowed is False
    assert decision.remaining == 0
    assert decision.retry_after >= 1.0


def test_disabled_limiter_allows_everything():
    limiter = SlidingWindowLimiter(0)
    assert all(limiter.decide("k").allowed for _ in range(100))


def test_each_caller_has_own_window():
    limiter = SlidingWindowLimiter(1)
    assert limiter.decide("agent-a").allowed is True
    assert limiter.decide("agent-a").allowed is False
    # Другой агент не страдает от чужого всплеска: лимит считается на вызывающего.
    assert limiter.decide("agent-b").allowed is True


async def test_window_slides_and_releases():
    limiter = SlidingWindowLimiter(1, window_seconds=0.05)
    assert limiter.decide("k").allowed is True
    assert limiter.decide("k").allowed is False
    await asyncio.sleep(0.08)
    assert limiter.decide("k").allowed is True


def test_denied_request_does_not_extend_window():
    """Отказы не должны вытеснять честные запросы, иначе 429 плодит новые 429."""

    limiter = SlidingWindowLimiter(2, window_seconds=60.0)
    limiter.decide("k")
    limiter.decide("k")
    for _ in range(10):
        assert limiter.decide("k").allowed is False
    # Окно по-прежнему занято двумя засчитанными запросами, а не двенадцатью.
    assert len(limiter._hits["k"]) == 2


def test_client_key_uses_hash_not_raw_secret():
    scope = {"headers": [(b"x-api-key", b"am_agt_1_deadbeef")], "client": ("10.0.0.1", 5)}
    key = client_key(scope)

    assert "deadbeef" not in key
    assert key == hashlib.sha256(b"am_agt_1_deadbeef").hexdigest()[:16]


def test_client_key_falls_back_to_ip():
    scope = {"headers": [], "client": ("10.0.0.7", 51234)}
    assert client_key(scope) == "ip:10.0.0.7"


def test_client_key_without_client_info():
    assert client_key({"headers": []}) == "ip:unknown"


def _throttled_app(limit: int) -> FastAPI:
    app = FastAPI()

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "healthy"}

    limiter = SlidingWindowLimiter(limit)
    app.add_middleware(
        RateLimitMiddleware, limiter=limiter, exempt_prefixes=("/health", "/metrics")
    )
    app.state.limiter = limiter
    return app


async def test_middleware_returns_429_with_retry_after():
    import httpx

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_throttled_app(2)), base_url="http://test"
    ) as http_client:
        first = await http_client.get("/ping", headers={"X-API-Key": "k1"})
        assert first.status_code == 200
        assert first.headers["x-ratelimit-limit"] == "2"
        assert first.headers["x-ratelimit-remaining"] == "1"

        await http_client.get("/ping", headers={"X-API-Key": "k1"})
        denied = await http_client.get("/ping", headers={"X-API-Key": "k1"})

    assert denied.status_code == 429
    assert denied.headers["retry-after"]
    assert denied.json()["error"] == "rate_limit_exceeded"
    assert "лимит" in denied.json()["detail"].lower()


async def test_middleware_exempts_probes():
    """Проверки живости и метрики не должны ограничиваться — их много и они легитимны."""

    import httpx

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_throttled_app(1)), base_url="http://test"
    ) as http_client:
        for _ in range(5):
            assert (await http_client.get("/health")).status_code == 200


async def test_middleware_passes_websocket_through():
    """Лимитер работает по HTTP и не должен ломать handshake WebSocket."""

    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("привет")
        await websocket.close()

    app.add_middleware(
        RateLimitMiddleware, limiter=SlidingWindowLimiter(1), exempt_prefixes=("/health",)
    )

    with TestClient(app) as sync_client, sync_client.websocket_connect("/ws") as connection:
        assert connection.receive_text() == "привет"


@pytest.mark.parametrize("limit", [1, 5])
async def test_limit_is_per_api_key(limit: int):
    import httpx

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_throttled_app(limit)), base_url="http://test"
    ) as http_client:
        for _ in range(limit):
            assert (await http_client.get("/ping", headers={"X-API-Key": "a"})).status_code == 200
        assert (await http_client.get("/ping", headers={"X-API-Key": "a"})).status_code == 429
        # Чужой ключ приходит в то же время без отказа.
        assert (await http_client.get("/ping", headers={"X-API-Key": "b"})).status_code == 200
