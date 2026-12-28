"""Точка входа FastAPI.

Запуск: ``agentmyco`` либо ``uvicorn agentmyco.main:app --reload``.
Документация: http://localhost:8000/docs
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from agentmyco.api.v1.router import api_router
from agentmyco.config import Settings, get_settings
from agentmyco.core.database import dispose_engine, init_db
from agentmyco.core.exceptions import AgentMycoError
from agentmyco.core.metrics import MetricsMiddleware, get_metrics
from agentmyco.core.rate_limit import RateLimitMiddleware, SlidingWindowLimiter
from agentmyco.embeddings import get_embedder

# Проверки живости и сборщик метрик не должны упижаться в лимит: зонд Prometheus
# или k8s идёт часто и легитимно.
_RATE_LIMIT_EXEMPT = ("/health", "/metrics")

settings = get_settings()

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("agentmyco")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "Запуск AgentMyco %s (vector_store=%s, embedding=%s)",
        settings.app_version,
        settings.vector_store,
        get_embedder().describe(),
    )
    await init_db()
    await auto_seed_on_startup()
    await rebuild_index_on_startup()
    yield
    await dispose_engine()
    logger.info("AgentMyco остановлен")


async def auto_seed_on_startup() -> None:
    """Наполняет пустую БД демо-данными при ``AUTO_SEED=1`` (стенд жюри).

    Сейд идемпотентен: если демо-агенты уже есть, наполнение пропускается. Нужно
    для PaaS с эфимерной БД (Render free tier), чтобы стенд открывался уже
    наполненным. Ошибки не валят сервер: логируем и продолжаем на пустой БД.
    """

    if not settings.auto_seed:
        return

    from agentmyco.seed import seed

    try:
        stats = await seed(contexts=settings.auto_seed_contexts)
        if stats.skipped:
            logger.info("Автосейд: демо-данные уже есть — пропущено")
        else:
            logger.info(
                "Автосейд: загружено за %.1f с — агентов=%d, контекст=%d, задач=%d",
                stats.elapsed,
                stats.agents,
                stats.contexts,
                stats.tasks,
            )
    except Exception as error:  # noqa: BLE001 — автосейд не должен ронять стенд
        logger.error("Автосейд не выполнен: %s", error)


async def rebuild_index_on_startup() -> None:
    """Восстанавливает in-memory индекс из БД.

    Векторы in-memory хранилища живут только в памяти процесса, поэтому после
    рестарта семантический поиск молча возвращал бы пустой список при наличии
    записей в базе. Для ChromaDB шаг пропускается: индекс персистентный.

    Сбой эмбедера не должен валить весь сервер: логируем и продолжаем,
    запросы поиска тогда ответят понятным 503.
    """

    if not settings.reindex_on_startup or settings.vector_store != "memory":
        return

    from agentmyco.core.database import get_session_factory
    from agentmyco.services.context_service import ContextService

    try:
        async with get_session_factory()() as session:
            indexed = await ContextService(session).reindex()
        if indexed:
            logger.info("Векторный индекс восстановлен из БД: %d записей", indexed)
    except AgentMycoError as error:
        logger.error("Индекс не восстановлен: %s", error.message)


def _cors_kwargs(current: Settings) -> dict[str, Any]:
    """Параметры CORSMiddleware из настроек.

    Разнесено по функции, чтобы правило «wildcard исключает credentials»
    можно было проверить тестом без пересборки приложения.

    Авторизация — по заголовку ``X-API-Key``, а не по cookie, поэтому
    ``allow_credentials`` не нужен для работы API. По спецификации CORS wildcard
    ``*`` и credentials несовместимы (браузер отклонит такой ответ), поэтому при
    ``CORS_ORIGINS=["*"]`` credentials принудительно выключаются.
    """

    origins = list(current.cors_origins)
    return {
        "allow_origins": origins,
        "allow_credentials": "*" not in origins,
        "allow_methods": ["*"],
        "allow_headers": ["*"],
    }


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "Инфраструктурная платформа координации ИИ-агентов: общий семантический "
            "контекст, маршрутизация задач по возможностям, RBAC и audit trail."
        ),
        lifespan=lifespan,
    )

    # Порядок добавления обратный порядку исполнения: последний добавленный
    # становится внешним слоем. Поэтому лимитер — первым (внутри всех), затем
    # метрики, чтобы они видели и отказы 429, и в конце CORS — самым внешним,
    # иначе браузер не смог бы прочитать ответ 429.
    limiter = SlidingWindowLimiter(settings.rate_limit_per_minute)
    app.state.rate_limiter = limiter

    app.add_middleware(RateLimitMiddleware, limiter=limiter, exempt_prefixes=_RATE_LIMIT_EXEMPT)
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(CORSMiddleware, **_cors_kwargs(settings))

    @app.exception_handler(AgentMycoError)
    async def domain_error_handler(request: Request, exc: AgentMycoError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code, content={"error": exc.code, "detail": exc.message}
        )

    @app.get("/health", tags=["service"], summary="Проверка живости")
    async def health() -> dict[str, str]:
        return {
            "status": "healthy",
            "version": settings.app_version,
            "vector_store": settings.vector_store,
            "embedding_backend": settings.embedding_backend,
        }

    @app.get(
        "/metrics",
        tags=["service"],
        summary="Метрики в текстовом формате Prometheus",
        response_class=PlainTextResponse,
    )
    async def metrics() -> PlainTextResponse:
        """Счётчики запросов и длительности по маршрутам — для Prometheus/Grafana."""

        body = get_metrics().render(
            info={
                "version": settings.app_version,
                "vector_store": settings.vector_store,
                "embedding_backend": settings.embedding_backend,
            }
        )
        return PlainTextResponse(body, media_type="text/plain; version=0.0.4; charset=utf-8")

    app.include_router(api_router)
    return app


app = create_app()


def run() -> None:
    """Скрипт запуска из пакета: ``agentmyco``."""

    import uvicorn

    uvicorn.run("agentmyco.main:app", host="0.0.0.0", port=8000, reload=settings.debug)


if __name__ == "__main__":
    run()
