"""Настройки приложения.

Всё читается из переменных окружения / .env. Значения по умолчанию подобраны
так, чтобы проект запускался одной командой без внешних сервисов (демо-режим).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Приложение
    app_name: str = "AgentMyco"
    app_version: str = "0.1.0"
    debug: bool = False
    log_level: str = "INFO"

    # База данных. По умолчанию SQLite (aiosqlite) — не требует docker.
    database_url: str = "sqlite+aiosqlite:///./agentmyco.db"

    # Хранилище векторов: "memory" — встроенное (демо), "chroma" — ChromaDB.
    vector_store: Literal["memory", "chroma"] = "memory"
    chroma_host: str = "localhost"
    chroma_port: int = 8001
    chroma_collection: str = "agent_context"

    # Ollama (используется с Phase 2; демо работает и без него)
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5-coder:7b"

    # Безопасность. В демо-режиме допускается ключ по умолчанию.
    secret_key: str = "dev-secret-change-me"
    admin_api_key: str = "am_admin_demo-key"
    demo_mode: bool = True

    # Доступные права (RBAC)
    permissions: tuple[str, ...] = (
        "context:publish",
        "context:read",
        "context:delete",
        "tasks:submit",
        "tasks:read",
        "tasks:result",
        "agents:register",
        "agents:read",
        "permissions:manage",
        "audit:read",
        "events:publish",
        "events:subscribe",
        "events:read",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
