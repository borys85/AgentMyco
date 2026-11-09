"""Точка входа FastAPI.

Запуск: ``agentmesh`` либо ``uvicorn agentmesh.main:app --reload``.
Документация: http://localhost:8000/docs
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from agentmesh.api.v1.router import api_router
from agentmesh.config import get_settings
from agentmesh.core.database import dispose_engine, init_db
from agentmesh.core.exceptions import AgentMeshError

settings = get_settings()

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("agentmesh")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "Запуск AgentMesh %s (vector_store=%s)", settings.app_version, settings.vector_store
    )
    await init_db()
    yield
    await dispose_engine()
    logger.info("AgentMesh остановлен")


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

    @app.exception_handler(AgentMeshError)
    async def domain_error_handler(request: Request, exc: AgentMeshError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code, content={"error": exc.code, "detail": exc.message}
        )

    @app.get("/health", tags=["service"], summary="Проверка живости")
    async def health() -> dict[str, str]:
        return {
            "status": "healthy",
            "version": settings.app_version,
            "vector_store": settings.vector_store,
        }

    app.include_router(api_router)
    return app


app = create_app()


def run() -> None:
    """Скрипт запуска из пакета: ``agentmesh``."""

    import uvicorn

    uvicorn.run("agentmesh.main:app", host="0.0.0.0", port=8000, reload=settings.debug)


if __name__ == "__main__":
    run()
