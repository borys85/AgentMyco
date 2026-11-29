"""Метрики: нормализация путей, агрегация и текст экспозиции Prometheus."""

from __future__ import annotations

import pytest
from fastapi import FastAPI

from agentmyco.core.metrics import (
    Metrics,
    MetricsMiddleware,
    get_metrics,
    normalize_path,
    set_metrics,
)


@pytest.fixture(autouse=True)
def isolated_metrics():
    """Singleton метрик сбрасывается: тесты не должны видеть чужие счётчики."""

    set_metrics(None)
    try:
        yield
    finally:
        set_metrics(None)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/health", "/health"),
        ("/api/v1/agents", "/api/v1/agents"),
        ("/api/v1/agents/agt_1f4c8b2a", "/api/v1/agents/{id}"),
        ("/api/v1/context/ctx_535a53d35398", "/api/v1/context/{id}"),
        ("/api/v1/tasks/tsk_424da143f6ea/route", "/api/v1/tasks/{id}/route"),
        ("/metrics", "/metrics"),
        ("/", "/"),
    ],
)
def test_normalize_path_hides_identifiers(path: str, expected: str):
    """Id не должны попадать в метку: каждый новый агент создал бы новый ряд."""

    assert normalize_path(path) == expected


def test_normalize_hides_long_hex_tokens():
    assert normalize_path("/api/v1/events/deadbeefcafebabe12345678") == "/api/v1/events/{id}"


def test_observe_aggregates_per_route():
    metrics = Metrics()
    metrics.observe("GET", "/api/v1/agents/agt_1", 200, 0.010)
    metrics.observe("GET", "/api/v1/agents/agt_2", 200, 0.030)
    metrics.observe("POST", "/api/v1/context/query", 422, 0.005)

    snapshot = metrics.snapshot()["routes"]
    # Оба id свёрнуты в {id}: одна временная ряд на маршрут, а не на каждый агент.
    agents = snapshot["GET /api/v1/agents/{id}"]
    assert agents["count"] == 2
    assert agents["max_seconds"] == pytest.approx(0.030)
    assert agents["total_seconds"] == pytest.approx(0.040)
    assert agents["by_status"] == {"200": 2}
    assert snapshot["POST /api/v1/context/query"]["by_status"] == {"422": 1}


def test_render_is_prometheus_text():
    metrics = Metrics()
    metrics.observe("GET", "/health", 200, 0.001)
    metrics.observe_rejection()
    body = metrics.render(info={"version": "0.1.0"})

    assert body.startswith("# HELP ")
    assert body.endswith("\n")
    assert 'agentmyco_http_requests_total{method="GET",route="/health",status="200"} 1' in body
    assert "agentmyco_http_request_duration_seconds_count" in body
    assert "agentmyco_rate_limit_rejections_total 1" in body
    assert 'agentmyco_build_info{version="0.1.0"} 1' in body
    assert "agentmyco_uptime_seconds " in body


def test_every_metric_line_is_well_formed():
    """Формат экспозиции строгий: проверяем синтаксис до отправки сборщику."""

    metrics = Metrics()
    metrics.observe("GET", "/health", 200, 0.001)
    metrics.observe("POST", "/api/v1/tasks/tsk_1/route", 200, 0.02)

    samples = 0
    for line in metrics.render().splitlines():
        if not line or line.startswith("#"):
            continue
        name_and_value = line.rsplit(" ", 1)
        assert len(name_and_value) == 2, line
        name, value = name_and_value
        float(value)  # значение обязано быть числом
        assert name.count("{") == name.count("}"), line
        samples += 1
    assert samples >= 5


async def test_middleware_counts_requests_and_status():
    import httpx

    app = FastAPI()

    @app.get("/api/v1/agents/{agent_id}")
    async def agent(agent_id: str) -> dict[str, str]:
        return {"id": agent_id}

    app.add_middleware(MetricsMiddleware)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http_client:
        assert (await http_client.get("/api/v1/agents/agt_1")).status_code == 200
        assert (await http_client.get("/api/v1/agents/agt_2")).status_code == 200
        assert (await http_client.get("/missing")).status_code == 404

    routes = get_metrics().snapshot()["routes"]
    # Два разных id сворачиваются в один маршрут — кардинальность ограничена.
    assert routes["GET /api/v1/agents/{id}"]["count"] == 2
    assert routes["GET /missing"]["by_status"] == {"404": 1}


async def test_middleware_counts_rejections_from_rate_limiter():
    """429 от лимитера обязан попадать в метрики: иначе защита невидима для Grafana."""

    import httpx

    from agentmyco.core.rate_limit import RateLimitMiddleware, SlidingWindowLimiter

    app = FastAPI()

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"ok": "yes"}

    # Порядок: лимитер внутренним, метрики внешним — они должны видеть отказ.
    app.add_middleware(
        RateLimitMiddleware, limiter=SlidingWindowLimiter(1), exempt_prefixes=("/health",)
    )
    app.add_middleware(MetricsMiddleware)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http_client:
        await http_client.get("/ping", headers={"X-API-Key": "k"})
        await http_client.get("/ping", headers={"X-API-Key": "k"})

    snapshot = get_metrics().snapshot()
    assert snapshot["rejections"] == 1
    assert snapshot["routes"]["GET /ping"]["by_status"] == {"200": 1, "429": 1}
