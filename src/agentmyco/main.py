"""Точка входа FastAPI.

Запуск: ``agentmyco`` либо ``uvicorn agentmyco.main:app --reload``.
Документация: http://localhost:8000/docs
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from agentmyco.api.v1.router import api_router
from agentmyco.config import get_settings
from agentmyco.core.database import dispose_engine, init_db
from agentmyco.core.exceptions import AgentMycoError
from agentmyco.embeddings import get_embedder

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
    await rebuild_index_on_startup()
    yield
    await dispose_engine()
    logger.info("AgentMyco остановлен")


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

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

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

    app.include_router(api_router)
    return app


app = create_app()


def run() -> None:
    """Скрипт запуска из пакета: ``agentmyco``."""

    import uvicorn

    uvicorn.run("agentmyco.main:app", host="0.0.0.0", port=8000, reload=settings.debug)


if __name__ == "__main__":
    run()
