"""CORS: разрешённые источники берутся из настроек, а не захардкожены как ``*``.

Два уровня проверки:
* чистая функция ``_cors_kwargs`` — правило «wildcard исключает credentials»;
* живой ASGI-стек — заголовки ``Access-Control-*`` на разрешённом и чужом Origin.
"""

from __future__ import annotations

import httpx

from agentmyco.config import Settings
from agentmyco.main import _cors_kwargs

# Порт из дефолтного cors_origins (Streamlit-дашборд).
ALLOWED_ORIGIN = "http://localhost:8501"
FOREIGN_ORIGIN = "http://evil.example.com"


class TestCorsKwargs:
    def test_named_origins_allow_credentials(self) -> None:
        kwargs = _cors_kwargs(Settings(cors_origins=[ALLOWED_ORIGIN]))

        assert kwargs["allow_origins"] == [ALLOWED_ORIGIN]
        assert kwargs["allow_credentials"] is True

    def test_wildcard_disables_credentials(self) -> None:
        """Спецификация CORS запрещает ``*`` вместе с credentials."""

        kwargs = _cors_kwargs(Settings(cors_origins=["*"]))

        assert kwargs["allow_credentials"] is False

    def test_methods_and_headers_open(self) -> None:
        kwargs = _cors_kwargs(Settings())

        assert kwargs["allow_methods"] == ["*"]
        assert kwargs["allow_headers"] == ["*"]

    def test_default_config_is_not_wildcard(self) -> None:
        """Дефолт больше не «разрешить всем»: это была исходная уязвимость."""

        kwargs = _cors_kwargs(Settings())

        assert "*" not in kwargs["allow_origins"]


class TestCorsHeaders:
    async def test_allowed_origin_gets_cors_headers(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/health", headers={"Origin": ALLOWED_ORIGIN})

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
        assert response.headers["access-control-allow-credentials"] == "true"

    async def test_foreign_origin_gets_no_cors_headers(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/health", headers={"Origin": FOREIGN_ORIGIN})

        # Запрос сам выполняется (200), но браузер не получит разрешения читать ответ.
        assert response.status_code == 200
        assert "access-control-allow-origin" not in response.headers

    async def test_preflight_for_allowed_origin(self, client: httpx.AsyncClient) -> None:
        response = await client.options(
            "/api/v1/context/publish",
            headers={
                "Origin": ALLOWED_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "X-API-Key",
            },
        )

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
