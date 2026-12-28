# KODA.md — инструкционный контекст проекта AgentMyco

## Обзор проекта

**AgentMyco** — инфраструктурная платформа координации ИИ-агентов для enterprise. Это не «ещё один агент», а операционная система для парка агентов: общий семантический контекст, маршрутизация задач по возможностям (capabilities), ролевая модель доступа (RBAC) и tamper-evident аудит каждого шага.

Ключевые возможности:
- **Shared Context Store** — общий контекст с семантическим поиском по смыслу, TTL и контролем доступа.
- **Task Router** — подбор набора исполнителей по требуемым компетенциям (greedy set cover), а не одного агента.
- **Agent Registry** — регистрация агентов, выдача API-ключей, discovery по capabilities, heartbeat.
- **RBAC + Audit trail** — granular-права, журнал действий с экспортом в CSV/JSON.
- **Event Bus** — публикация/подписка на события, WebSocket-поток.
- **Оркестрация инцидентов** — workflow «инцидент → расследование → план → маршрутизация → решение» с LLM-узлом.

Проект реализован поэтапно (Phase 1 — ядро, Phase 2 — эмбеддинги и дашборд, Phase 3 — оркестрация). Ядро работает **без внешних сервисов**: SQLite + векторное хранилище в памяти, что позволяет запускать демо одной командой.

## Технологии

- **Язык:** Python ≥ 3.10 (CI и образ — 3.11).
- **API:** FastAPI + Uvicorn, OpenAPI/Swagger на `/docs`.
- **Данные:** SQLAlchemy 2.0 (async), Alembic для миграций; SQLite (`aiosqlite`) по умолчанию, PostgreSQL (`asyncpg`) в опции.
- **Векторный поиск:** собственная абстракция `VectorStore` (`memory` / ChromaDB) + `Embedder` (`hash` / `sentence-transformers` / `ollama`).
- **LLM:** клиент Ollama + детерминированная mock-заглушка; LangGraph для workflow (опционально).
- **Дашборд:** Streamlit + pandas + plotly.
- **Настройки:** `pydantic-settings` (env / `.env`).
- **Контейнеризация:** Docker, docker-compose (демо-режим и полный стек с profiles).

## Структура проекта

```
src/agentmyco/
├── main.py            Точка входа FastAPI: lifespan, /health, CORS, обработчик ошибок
├── config.py          Settings (env / .env), get_settings()
├── client.py          HTTP-клиент для сценариев и тестов (ASGI или по сети)
├── embeddings.py      Embedder: hash / sentence-transformers / ollama (ленивая загрузка)
├── vectorstore.py     VectorStore: InMemory + Chroma
├── seed.py            Демо-данные (запускается и внутри образа как agentmyco-seed)
├── core/              database, security (API-ключи), exceptions, migrations
├── models/            ORM: Agent, ContextRecord, Task, PermissionGrant, AuditLog
├── schemas/           Pydantic-схемы запросов/ответов
├── repositories/      Слой доступа к данным
├── services/          agent, context, task, permission, audit, router, event, realtime, tool, workflow
├── ai/                llm_client (Ollama + mock), prompts (IncidentPlan, tolerant-парсер)
└── api/v1/            agents, context, tasks, permissions, audit, events (+ router.py)
src/dashboard/         Streamlit: app, agents, context, tasks, audit, api_client
scripts/               scenario_demo, scenario_incident, seed, migrate,
                       reindex_embeddings, measure_retrieval
migrations/            Alembic: env.py + ревизии схемы (единственный источник истины)
tests/                 unit/ + integration/ (pytest, asyncio_mode=auto)
docs/                  TECHNICAL_SPEC.md, ROLES.md
pitch/                 материалы питча (слайды, сценарии видео, PHASE4-PLAN)
.github/workflows/     ci.yml
```

Слои: **api/v1** (HTTP-обработчики) → **services** (бизнес-логика) → **repositories** (доступ к данным) → **models** (ORM). Схемы запросов/ответов вынесены в **schemas**, доменные ошибки — в **core/exceptions** (`AgentMycoError` с `status_code`, `code`, `message`).

## Сборка и запуск

Внешние сервисы не нужны для демо-режима.

```bash
# Установка в editable-режиме с dev-зависимостями
pip install -e ".[dev]"

# Быстрые сценарии (сервер поднимать не нужно)
python scripts/scenario_demo.py         # 2 агента, полный контур
python scripts/scenario_incident.py     # 3 агента + оркестрация (Phase 3)

# Наполнить БД демо-данными и запустить API
python scripts/seed.py                  # 5 агентов + 1000 контекстов
agentmyco                               # либо: uvicorn agentmyco.main:app --reload
# Swagger: http://localhost:8000/docs   Health: http://localhost:8000/health
```

### Docker

```bash
docker compose up api              # демо: API + SQLite + in-memory вектор (без .env)
docker compose --profile full up   # полный стек: Postgres, Redis, ChromaDB, Ollama

curl http://localhost:8000/health
docker compose exec api agentmyco-seed     # демо-данные внутри контейнера
```

Схема создаётся миграциями при старте; данные лежат в томе `api_data`. Каталог `/app/data` в образе принадлежит `appuser` — при проблемах с правами на старом томе выполнить `docker compose down -v`.

### Опциональные extras

```bash
pip install -e ".[embeddings]"   # sentence-transformers (качественный поиск)
pip install -e ".[llm]"          # langgraph (иначе workflow идёт последовательным движком)
pip install -e ".[dashboard]"    # streamlit + pandas + plotly
pip install -e ".[postgres]"     # asyncpg
pip install -e ".[chroma]"       # chromadb
```

### Дашборд (Streamlit)

```bash
python scripts/seed.py && agentmyco      # 1. данные + API
streamlit run src/dashboard/app.py       # 2. в другом терминале (порт 8501)
```

## Миграции БД

Схема описывается **только Alembic-миграциями** (`migrations/versions/`); `create_all` не используется. `init_db()` при старте выполняет `alembic upgrade head`.

```bash
make migrate                      # alembic upgrade head
make revision m="add table x"     # новая ревизия по разнице моделей и БД
python scripts/migrate.py downgrade base   # откат (из любого каталога)
alembic check                     # сверка миграций и моделей (в тестах: test_migrations.py)
```

## Эмбеддинги и семантический поиск

Три бэкенда переключаются одной настройкой `EMBEDDING_BACKEND`:

| Бэкенд | Описание | Когда |
| --- | --- | --- |
| `hash` | Bag-of-words → хеш-проекция 256D | Дефолт: без зависимостей и сети |
| `sentence-transformers` | Локальная HuggingFace-модель | Качественный поиск (recall@3 ≈ 0.83) |
| `ollama` | Локальный Ollama-сервер | Air-gapped enterprise |

- Модель загружается лениво (первый `embed()`), вызовы идут в отдельном потоке (`asyncio.to_thread`).
- При смене бэкенда векторы несопоставимы — нужна пересборка: `python scripts/reindex_embeddings.py`. До пересборки ChromaDB отвечает `503 embedding_backend_unavailable`. In-memory индекс собирается на старте (`REINDEX_ON_STARTUP`).
- Замер качества: `python scripts/measure_retrieval.py --backends hash,sentence-transformers,ollama`. Целевая метрика ТЗ — recall > 0.8 (достигается multilingual-моделью).

## Оркестрация инцидентов (Phase 3)

Workflow: `intake → investigate → plan → route → act → verify → resolve` (+ `escalate`). LLM участвует **только в узле `plan`**; поиск улик и маршрутизация детерминированы, поэтому сбой модели не ломает контур.

Узел `act` — назначенный исполнитель вызывает инструмент (`services/tool_service.py`: демонстрационная среда складской сети `WarehouseTools.reallocate_load`, MSK-4 118% → 70.8%); узел `verify` — второй, независимый агент (компетенции анализа) проверяет результат (`verify_capacity`, ни один хаб не > 100%). Провал проверки переводит задачу в `failed` и эскалацию. Вызовы пишутся в аудит как `tool.call` / `tool.verify`.

Производные записи наследуют `access_control` источников: находка — пересечение прав улик, решение — пересечение прав инцидента и всех улик, эскалация — права инцидента (`_intersect_access`: `*` публичный, пересечение только сужает).

Аудит защищён hash-цепочкой: у записи `seq`, `prev_hash`, `hash` (SHA-256 канонического JSON), `GET /api/v1/audit/verify` пересчитывает цепочку (`{ok, checked, broken_at, reason}`). Миграция `a1b2c3d4e5f6`.

Каскад деградации плана: Ollama с таймаутом → mock-фолбэк (`degraded=True`) → одна переформулированная попытка → `fallback_plan` силами платформы (severity не понижается). Компетенции заземляются на реально зарегистрированные (`ground_plan`, `ground_capabilities`).

```bash
LLM_BACKEND=mock   python scripts/scenario_incident.py   # Ollama не нужна
LLM_BACKEND=ollama python scripts/scenario_incident.py   # живая модель
OLLAMA_BASE_URL=http://127.0.0.1:1 LLM_BACKEND=ollama pytest tests/integration/test_workflow.py
```

## API

Все эндпоинты — под `/api/v1`, авторизация через заголовок `X-API-Key` (bootstrap-ключ `ADMIN_API_KEY`).

```
POST   /agents/register          GET    /agents
GET    /agents/discover          POST   /agents/{id}/heartbeat    DELETE /agents/{id}
POST   /context/publish          POST   /context/query           GET    /context/{id}
DELETE /context/{id}             GET    /context/history/{agent_id}
POST   /tasks/submit             POST   /tasks/{id}/route        POST   /tasks/{id}/start
POST   /tasks/{id}/result        GET    /tasks/{id}
POST   /permissions/grant        DELETE /permissions/{agent_id}/{permission}
POST   /permissions/validate
GET    /audit/logs               GET    /audit/verify            GET    /audit/export?format=csv
```

## Настройки (переменные окружения)

Копировать шаблон: `copy .env.example .env` (Windows) / `cp .env.example .env` (Linux). Определяются в `src/agentmyco/config.py`.

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite+aiosqlite:///./agentmyco.db` | Для продакшена: `postgresql+asyncpg://...` |
| `VECTOR_STORE` | `memory` | `memory` (демо) или `chroma` |
| `EMBEDDING_BACKEND` | `hash` | `hash` / `sentence-transformers` / `ollama` |
| `EMBEDDING_MODEL` | `paraphrase-multilingual-MiniLM-L12-v2` | Модель для `sentence-transformers` |
| `OLLAMA_EMBEDDING_MODEL` | `nomic-embed-text` | Модель Ollama для эмбеддингов |
| `LLM_BACKEND` | `mock` | `mock` (демо) или `ollama` |
| `LLM_MODEL` | `qwen2.5-coder:7b` | Генеративная модель |
| `LLM_TIMEOUT` | `30` | Дедлайн ожидания ответа, сек |
| `ADMIN_API_KEY` | `am_admin_demo-key` | Bootstrap-ключ регистрации/прав |
| `CORS_ORIGINS` | локальные порты Streamlit | Разрешённые браузерные источники (JSON) |

**CORS:** авторизация идёт по заголовку `X-API-Key`, а не по cookie, поэтому `allow_credentials` не нужен. При `CORS_ORIGINS=["*"]` credentials принудительно выключаются (`main.py::_cors_kwargs`).

## Команды разработки

Через `Makefile`:

```bash
make dev          # pip install -e ".[dev]" + pre-commit install
make test         # pytest -q
make cov          # pytest --cov=agentmyco --cov-report=term-missing
make lint         # ruff check . + black --check .
make format       # black . + ruff check . --fix
make migrate      # применить миграции
make seed         # демо-данные (--reset / make seed-reset — пересоздать)
make serve        # uvicorn agentmyco.main:app --reload
make up / up-full # docker compose up api / --profile full
make audit        # pip-audit (проверка зависимостей на CVE)
make backup       # git bundle резервной копии истории
```

Прямые команды: `pytest -q`, `ruff check .`, `black .`, `python scripts/scenario_demo.py`.

> Windows: кодировка консоли `cp1251` искажает кириллицу — выполнить `chcp 65001` перед запуском сценариев.

## Тестирование

- Фреймворк: **pytest** (`asyncio_mode = "auto"`, `testpaths = ["tests"]`, `pythonpath = ["src"]`).
- Разделение: `tests/unit/` (ядро, эмбеддинги, LLM-клиент, миграции, качество поиска) и `tests/integration/` (API, CORS, события/WebSocket, seed, workflow).
- Общее число тестов — 256.
- Интеграционные тесты и приёмка проходят **при выключенной Ollama** (mock-фолбэк) и без внешних сервисов.

## Правила разработки

- **Стиль:** `black` с `line-length = 100`, `target-version = py310`; `ruff` с правилами `E, F, I, UP, B, C4, SIM` (игнор `B008`), `line-length = 100`. Каталог `migrations/` исключён из линтинга.
- **pre-commit-хуки:** подчистка пробелов, конец файла, валидность YAML, запрет крупных файлов, обнаружение приватных ключей, `ruff --fix`, `black`, `detect-secrets` (секреты и admin-ключи не должны попадать в историю — baseline `.secrets.baseline`).
- **Слоистая архитектура:** HTTP-логика только в `api/v1`, бизнес-правила в `services`, доступ к данным в `repositories`. Доменные ошибки наследуют `AgentMycoError` и мапятся на HTTP-статусы глобальным обработчиком.
- **Схема БД:** только через Alembic-миграции; правка моделей без ревизии ломает `alembic check`.
- **Демо без инфраструктуры:** поведение переключается переменными окружения (`DATABASE_URL`, `VECTOR_STORE`, `EMBEDDING_BACKEND`, `LLM_BACKEND`), код от этого не меняется.
- **Комментарии и документация** в проекте ведутся на русском языке.

## CI (GitHub Actions)

`.github/workflows/ci.yml` — три задачи:
- **test** (windows-latest, Python 3.11): `pip install -e .[dev]` → `pytest -q` → `ruff check .`.
- **build** (ubuntu, только `main`): сборка Docker-образа.
- **docker-e2e** (ubuntu): приёмка «одной команды» — `docker compose up api` на чистой БД, `/health` зелёный за < 60 с, `agentmyco-seed` внутри контейнера, проверка схемы/RBAC через API (5 агентов, 10 задач, ≥ 40 записей аудита), рестарт с сохранением данных и непустым семантическим поиском.

## Ключевые архитектурные решения

1. **Access control проверяет приложение**, а не векторное хранилище (ChromaDB не поддерживает `$contains` по списку) — фильтрация `access_control` в `ContextService` поверх результатов поиска.
2. **Роутер собирает набор агентов** (greedy set cover); если покрытие невозможно — `422 no_capable_agent`, а не тихое назначение неподходящего исполнителя.
3. **Демо обязано запускаться без инфраструктуры** — переключение через env.
4. **Ключ агента хранится как SHA-256 секрета**; `agent_id` в ключе — лишь подсказка для поиска записи.
5. **Время хранится как naive UTC** — единый формат для SQLite и Postgres (TTL-фильтрация).
6. **LLM вне пути поиска и маршрутизации** — вызывается ровно в узле `plan`.
7. **Подмена модели всегда видна** — `degraded=True`, причина в `error`, `source = ollama+mock-fallback`.
8. **Ветки графа последовательные** — один `AsyncSession` не конкурентен.
9. **Производные записи наследуют access_control источников** — пересечение прав, только сужение (конфиденциальная улика не утекает через находку/решение).
10. **Действие и проверка — разные агенты** — исполнитель вызывает инструмент, независимый аналитик проверяет; провал → `failed` + эскалация.
11. **Аудит tamper-evident** — hash-цепочка `seq/prev_hash/hash`, `GET /audit/verify`; подмена записи ломает цепочку.

## Полезные ссылки

- Полное ТЗ и план: `docs/TECHNICAL_SPEC.md`
- Задачи по ролям: `docs/ROLES.md`
- Материалы питча: `pitch/` (слайды `slides.ru.json` / `slides.en.json`, сценарии видео)
- Лицензия: MIT (`LICENSE`)
