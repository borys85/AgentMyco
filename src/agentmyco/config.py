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

    # LLM для анализа инцидентов. mock — детерминированная заглушка (дефолт:
    # демо и CI не зависят от запущенной Ollama); ollama — локальная модель.
    # Недоступность LLM не ломает контур: llm_client обязан откатиться на mock.
    llm_backend: Literal["mock", "ollama"] = "mock"
    # Отдельная от OLLAMA_MODEL (эмбеддинги) генеративная модель.
    llm_model: str = "qwen2.5-coder:7b"

    # Эмбеддинги: выбор бэкенда переключает способ векторизации текста.
    # hash      — без зависимостей (дефолт для CI/демо);
    # sentence-transformers — локальная модель (1-я загрузка ~200 МБ);
    # ollama    — векторизация через локальный Ollama (модель должна быть загружена).
    embedding_backend: Literal["hash", "sentence-transformers", "ollama"] = "hash"
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    ollama_embedding_model: str = "nomic-embed-text"
    embedding_cache_size: int = 2048

    # In-memory хранилище теряет векторы при рестарте, поэтому индекс собирается
    # из БД на старте. Для ChromaDB не требуется (индекс персистентный).
    reindex_on_startup: bool = True

    # Автосейд демо-данных при старте, если БД пуста. Для стенда жюри (Render и
    # другие PaaS с эфимерной БД): контейнер поднимается уже наполненным. Сейд
    # идемпотентен — при наличии демо-агентов пропускается. Число контекстов
    # уменьшено под слабое железо (дефолтный seed делает 1000).
    auto_seed: bool = False
    auto_seed_contexts: int = 200

    # Ограничения по генерации.
    llm_timeout: float = 30.0
    llm_max_tokens: int = 900

    # Безопасность. В демо-режиме допускается ключ по умолчанию.
    secret_key: str = "dev-secret-change-me"
    admin_api_key: str = "am_admin_demo-key"
    demo_mode: bool = True

    # Rate limiting: запросов в минуту на одного вызывающего (API-ключ, иначе IP).
    # 0 полностью выключает лимитер. Значение по умолчанию заведомо выше, чем
    # делает seed и CI-приёмка (~1100 запросов подряд), чтобы защита не мешала
    # демо; для продакшена ставят сотни, а не тысячи.
    rate_limit_per_minute: int = 6000

    # CORS. Список разрешённых источников браузерных запросов.
    # По умолчанию — локальные порты Streamlit-дашборда: сами сценарии, curl,
    # тесты и /docs идут в обход CORS (это механизм браузера), поэтому узкий
    # дефолт демо не ломает. Свой фронт задаёт список через env в JSON-виде:
    # CORS_ORIGINS=["https://app.example.com"]. Значение ["*"] отключает
    # credentials (см. main.py): wildcard с cookies запрещён спецификацией.
    cors_origins: list[str] = [
        "http://localhost:8501",
        "http://127.0.0.1:8501",
    ]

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
