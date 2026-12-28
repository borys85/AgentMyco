# AgentMyco

[![CI](https://github.com/borys85/AgentMyco/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/borys85/AgentMyco/actions/workflows/ci.yml)

Инфраструктурная платформа координации ИИ-агентов для enterprise: общий семантический
контекст, маршрутизация задач по возможностям, RBAC и tamper-evident аудит.

**Не ещё один агент, а операционная система для парка агентов.**

```
Агент A ──publish──┐                                   ┌── query (по смыслу)──> Агент B
                   ├──> [ Shared Context Store ]───────┤
Агент C ──submit───┼──> [ Task Router: capability ]────┼──> назначение исполнителя
                   └──> [ RBAC + Audit trail ]────────┘   каждый шаг записан
```

---

## Быстрый старт

Внешние сервисы не нужны: SQLite + векторное хранилище в памяти.

```bash
pip install -e .[dev]

# 1. Сценарий с двумя агентами (сервер поднимать не нужно)
python scripts/scenario_demo.py

# 2. Инцидент TechStore: три агента + оркестрация (Phase 3)
python scripts/scenario_incident.py

# 3. Либо наполнить БД демо-данными и открыть дашборд
python scripts/seed.py             # 5 агентов + 1000 контекстов
agentmyco                       # или: uvicorn agentmyco.main:app --reload
# API docs: http://localhost:8000/docs
```

Сценарий за ~2 секунды проходит весь контур: регистрация двух агентов → публикация
критического инцидента → отказ RBAC постороннему → семантический поиск → маршрутизация
задачи по возможностям → результат → audit trail.

`scenario_incident.py` добавляет к этому LLM-план реагирования: он работает и без
Ollama (`LLM_BACKEND=mock` по умолчанию), а с ней план строит реальная модель.

### Через Docker

```bash
docker compose up api              # демо-режим: API + SQLite + in-memory вектор
docker compose --profile full up   # полный стек: Postgres, Redis, ChromaDB, Ollama
```

`docker compose up api` поднимается без `.env` и внешних сервисов: схема создаётся
миграциями при старте, данные лежат в томе `api_data`. Проверить и наполнить:

```bash
curl http://localhost:8000/health          # {"status": "healthy", ...}
docker compose exec api agentmyco-seed     # 5 агентов + 1000 контекстов
```

Каталог `/app/data` создан в образе и принадлежит `appuser`, поэтому том сразу
доступен на запись. Если раньше запускали версию, где это было не так, старый
том остался root-owned — удалите его: `docker compose down -v`.

То же самое проверяет CI-задача `docker-e2e`: сборка образа, старт на пустой БД,
`/health` за 60 с, seed внутри контейнера, рестарт с сохранением данных.

### Настройки

```bash
copy .env.example .env    # Windows; на Linux: cp .env.example .env
```

| Переменная             | По умолчанию                           | Назначение                                     |
| ---------------------- | -------------------------------------- | ---------------------------------------------- |
| `DATABASE_URL`         | `sqlite+aiosqlite:///./agentmyco.db`   | Для продакшена: `postgresql+asyncpg://...`     |
| `VECTOR_STORE`         | `memory`                               | `memory` (демо) или `chroma`                   |
| `EMBEDDING_BACKEND`    | `hash`                                 | `hash` / `sentence-transformers` / `ollama`    |
| `EMBEDDING_MODEL`      | `paraphrase-multilingual-MiniLM-L12-v2`| HuggingFace-модель для `sentence-transformers` |
| `OLLAMA_EMBEDDING_MODEL`| `nomic-embed-text`                    | Модель Ollama для `EMBEDDING_BACKEND=ollama`   |
| `ADMIN_API_KEY`        | `am_admin_demo-key`                    | Bootstrap-ключ: регистрация агентов, выдача прав |
| `CORS_ORIGINS`         | `["http://localhost:8501", ...]`       | Разрешённые браузерные источники (JSON-список) |
| `LLM_BACKEND`          | `mock`                                 | `mock` (демо без Ollama) или `ollama`          |
| `LLM_MODEL`            | `qwen2.5-coder:7b`                     | Генеративная модель (отдельная от эмбеддингов) |
| `LLM_TIMEOUT`          | `30`                                   | Жёсткий дедлайн ожидания ответа, сек          |
| `OLLAMA_*`             | `localhost:11434`                      | Используется с Phase 2                        |

### CORS и безопасность

CORS — механизм браузера: он ограничивает запросы из чужих страниц, но не
сценарии, curl и серверные вызовы. Дефолт разрешает локальные порты
Streamlit-дашборда; для своего фронтенда задайте список в `.env`:

```bash
CORS_ORIGINS=["https://app.example.com", "https://admin.example.com"]
```

Значение `["*"]` отключает `credentials` (запрет спецификации CORS): при
wildcard браузер не пошлёт куки и заголовки авторизации. Авторизация в
AgentMyco — по заголовку `X-API-Key`, поэтому `credentials` обычно и не нужен.

Аудит зависимостей: `make audit` запускает `pip-audit` по установленным
пакетам. Ядро рантайма (fastapi, sqlalchemy, httpx, alembic) чисто; уязвимые
transitive-пакеты приходят только с опциональными extras и dev-инструментами.

### Миграции БД

Схема описывается только Alembic-миграциями (`migrations/versions/`), `create_all`
не используется: `init_db()` при старте приложения выполняет `alembic upgrade head`.
Поэтому демо, тесты и CI не могут получить разные наборы таблиц.

```bash
make migrate                      # = alembic upgrade head
make revision m="add table x"     # новая ревизия по разнице моделей и БД
python scripts/migrate.py downgrade base   # откат (работает из любого каталога)
```

Проверка, что миграции и модели не разъехались: `alembic check` (в тестах —
`tests/unit/test_migrations.py`, там же автосравнение схемы).

Базу, созданную старой версией через `create_all`, приложение примет само: схема
сверяется с моделями и помечается как `head`. Если она отличается — старт
прервётся с понятной ошибкой, а не с «таблица уже существует».

В контейнере `scripts/` нет (исключён из образа), но миграции уже применены при
старте. Явные команды — `docker compose exec api alembic current` и
`docker compose exec api alembic upgrade head`.

---

## Эмбеддинги (Phase 2)

Семантический поиск использует векторы текста. Три бэкенда переключаются одной настройкой:

| Бэкенд | Что это | Когда использовать |
|--------|---------|-------------------|
| `hash` | Bag-of-words → хеш-проекция в 256D | Дефолт: без зависимостей и сети |
| `sentence-transformers` | Локальная модель (HuggingFace) | Качественный поиск при наличии сети |
| `ollama` | Локальный Ollama-сервер | Air-gapped enterprise, данные не покидают контур |

```bash
pip install -e ".[embeddings]"   # ставит sentence-transformers
# или: ollama pull nomic-embed-text

# Переключение:
EMBEDDING_BACKEND=sentence-transformers agentmyco
EMBEDDING_BACKEND=ollama agentmyco
```

Модель загружается лениво (первый вызов `embed()`), а не при импорте — это сохраняет быстрый запуск демо. Модельные вызовы выполняются в отдельном потоке (`asyncio.to_thread`), поэтому загрузка весов не блокирует event loop: `/health` отвечает за 36 мс даже когда модель только что считала вектор.

### Замеренное качество (12 документов, 12 переформулированных запросов)

| Бэкенд | top-1 | recall@3 | эмбеддинг |
| --- | --- | --- | --- |
| `hash` | 3/12 | 6/12 (0.50) | ~0.3 мс |
| `ollama` (nomic-embed-text) | 3/12 | 6/12 (0.50) | ~45 мс |
| `sentence-transformers` (paraphrase-multilingual-MiniLM-L12-v2) | 6/12 | **10/12 (0.83)** | ~680 мс |

Hash-проекция ловит только пересечение слов: запрос «покупатели недовольны сроками получения заказов» она относит к мошенничеству, а не к задержке доставки. Целевая метрика ТЗ (recall > 0.8) достигается multilingual-моделью. Англоязычные модели (`nomic-embed-text`) на русском фоне не выигрывают — для русскоязычного контекста нужен multilingual чекпойнт.

Повторить замеры:

```bash
python scripts/measure_retrieval.py --backends hash,sentence-transformers,ollama
```

### Смена бэкенда

Векторы разных моделей несопоставимы (разная размерность и смысл), поэтому при смене `EMBEDDING_BACKEND` запускается пересборка индекса:

```bash
python scripts/reindex_embeddings.py
```

Скрипт читает контекст из БД (источник правды) и пересобирает векторный индекс. Пока пересборка не выполнена, запросы к ChromaDB с чужими векторами отвечают `503 embedding_backend_unavailable`, а не молча отдают мусор. In-memory хранилище собирается автоматически на старте сервера (`REINDEX_ON_STARTUP`).

---

## Оркестрация инцидентов (Phase 3)

Три агента разбирают инцидент TechStore: публикация → расследование → план → маршрутизация → решение.

```bash
pip install -e ".[llm]"        # langgraph; без него те же узлы идут последовательно
python scripts/scenario_incident.py
```

```
инцидент ──> intake ──> investigate ──> plan ──> route ──> act ──> verify ──> resolve
             публикует   агенты ищут    LLM      роутер     исполнитель  второй     исполнитель
             в контекст   улики,        строит   подбирает  действует    агент      закрывает
             и пишет      публикуют     план     набор      через        проверяет  задачу
             находки      находки       по уликам агентов    инструмент   результат
```

| Узел | Что делает | Ходит ли в LLM |
| --- | --- | --- |
| `intake` | публикует инцидент в Shared Context Store | нет |
| `investigate` | каждый расследователь ищет по смыслу и возвращает находки в сеть | нет |
| `plan` | `LLMClient` строит `IncidentPlan` (severity, корневая, шаги, компетенции) | **да** |
| `route` | платформа создаёт задачу и подбирает исполнителей по capabilities | нет |
| `act` | назначенный исполнитель вызывает инструмент (`reallocate_load`) — реальное действие, а не пересказ плана | нет |
| `verify` | второй, независимый агент проверяет результат (`verify_capacity`); провал — эскалация | нет |
| `resolve` | исполнитель закрывает задачу, решение уходит в контекст (с унаследованными правами) | нет |
| `escalate` | фиксирует причину эскалации в контексте и аудит-логе | нет |

Инструменты — детерминированная демонстрационная среда складской сети (`services/tool_service.py`):
`reallocate_load` перераспределяет 40% потока MSK-4 → Domodedovo (MSK-4 118% → 70.8%,
Domodedovo 55% → 78.6%), `verify_capacity` проверяет, что ни один хаб не выше 100%.
Оба вызова пишутся в аудит (`tool.call`, `tool.verify`), а `verify` выполняется агентом
с компетенциями анализа, не тем, кто действовал.

LLM участвует только в узле `plan`. В пути поиска и маршрутизации её нет, поэтому падение
модели не может ни испортить выдачу улик, ни назначить неподходящего агента.

### План обязан строиться и без модели

`plan` возвращает `IncidentPlan` — Pydantic-схему с нормализацией «почти JSON»:
алиасы полей (`steps`→`actions`, `priority`→`severity`), строки вместо объектов,
`confidence` в процентах, markdown-обёртка, обрезка по лимитам.

Каскад деградации, который и даёт гарантию «падение LLM не ломает демо»:

1. `OllamaLLMClient` с таймаутом → при сетевой ошибке возвращает ответ `MockLLMClient`
   с `degraded=True` и текстом причины в `error`;
2. ответ не прошёл схему → одна переформулированная попытка (`RETRY_SUFFIX`);
3. и она не годится → `fallback_plan`: консервативный план силами платформы,
   severity **не понижается** (без подтверждения модели опаснее недооценить, чем
   переоценить).

Компетенции для маршрутизации модель выбирает только из реально зарегистрированных:
выдуманные отсекает `ground_plan`, а если выбирать не из чего, берёт компетенции
авторов улик (`ground_capabilities`, вес `1/(1+ранг)`, не более одной с автора —
иначе агент с самым длинным списком вытесняет остальные роли).

```bash
# Демо на заглушке (Ollama не нужна):
LLM_BACKEND=mock python scripts/scenario_incident.py

# Демо на живой модели:
LLM_BACKEND=ollama python scripts/scenario_incident.py

# Приёмка ТЗ — тест проходит при выключенном Ollama:
OLLAMA_BASE_URL=http://127.0.0.1:1 LLM_BACKEND=ollama pytest tests/integration/test_workflow.py
```

При выключенной Ollama сценарий доходит до решения и честно показывает подмену:

```
LLM деградировала   : LLMUnavailableError: Ollama недоступна по адресу http://127.0.0.1:1 ...
источник плана      : platform; LLM-бэкенд: ollama
нужны компетенции   : anomaly_detection, customer_communication
- plan: severity=critical, ..., источник плана=platform, LLM=ollama+mock-fallback, уверенность=0.30
- resolve: Support Agent закрыл задачу tsk_535a53d35398 (completed)
```

На живой `qwen2.5-coder:7b` модель сама называет компетенции логистики, и роутер
ставит задачу на Ops-агента:

```
источник плана      : llm; LLM-бэкенд: ollama
уверенность         : 0.90
нужны компетенции   : transport_scheduling, warehouse_management, customer_communication
- route: задача tsk_424da143f6ea назначена Ops Agent(transport_scheduling, warehouse_management),
  Support Agent(customer_communication), score=0.88
- act: Ops Agent вызвал инструмент reallocate_load(MSK-4 -> Domodedovo, 40%):
  MSK-4 118.0%, Domodedovo 55.0% -> MSK-4 70.8%, Domodedovo 78.6%
- verify: Analytics Agent проверил verify_capacity — ok (MSK-4 70.8%, Domodedovo 78.6%, лимит 100.0%)
- resolve: Ops Agent закрыл задачу tsk_424da143f6ea (completed)
```

Решение первого инцидента остаётся в общем контексте, поэтому второй инцидент
стартует уже с этим знанием — сеть накапливает опыт, а не начинает с нуля.

---

## Что уже работает (Phase 1 + Phase 2 + Phase 3)

| Компонент                | Статус | Где лежит                                   |
| ------------------------ | ------ | ------------------------------------------- |
| Agent Registry + API-ключи | готово | `services/agent_service.py`                 |
| Discovery по capabilities | готово | там же, `GET /agents/discover`              |
| Shared Context Store     | готово | `services/context_service.py`               |
| Семантический поиск      | готово | `vectorstore.py` + `embeddings.py` (hash, sentence-transformers, ollama) |
| Task Router              | готово | `services/router_service.py` (greedy set cover) |
| RBAC + API-ключи         | готово | `core/security.py`, `services/permission_service.py` |
| Audit trail              | готово | `services/audit_service.py`, hash-цепочка, `GET /audit/verify`, экспорт CSV/JSON |
| Инструменты агентов      | готово | `services/tool_service.py` (`reallocate_load`, `verify_capacity`) |
| Event Bus (pub/sub)      | готово | `services/event_service.py`, WebSocket-поток |
| Swagger UI               | готово | `/docs`                                     |
| Streamlit Dashboard      | готово | `src/dashboard/` (5 страниц: incident, agents, context, tasks, audit) |
| LLM-клиент (Ollama + mock) | готово | `ai/llm_client.py` (таймаут, mock-фолбэк при сбое) |
| Схема плана инцидента    | готово | `ai/prompts.py` (`IncidentPlan`, tolerant-парсер, grounding) |
| Workflow «инцидент → решение» | готово | `services/workflow_service.py` (LangGraph + последовательный движок) |
| Миграции схемы (Alembic) | готово | `migrations/`, `core/migrations.py`, `scripts/migrate.py` |
| Демо-данные (seed)       | готово | `seed.py`, `scripts/seed.py` (5 агентов, 1000 контекстов, таймлайн инцидента) |
| Запуск в Docker          | готово | `Dockerfile`, `docker-compose.yml`, CI-задача `docker-e2e` |
| CORS + аудит зависимостей | готово | `config.py`, `main.py`, `make audit`          |
| Тесты                    | 256 шт. | `tests/` (`pytest -q`)                      |

## API

Все эндпоинты — `/api/v1`, авторизация через заголовок `X-API-Key`.

```
POST   /agents/register              регистрация, ключ выдаётся один раз
GET    /agents                       список агентов
GET    /agents/discover?capabilities=  поиск по возможностям
POST   /agents/{id}/heartbeat        продление живости + текущая загрузка
DELETE /agents/{id}                  деактивация

POST   /context/publish              публикация контекста (TTL, access_control)
POST   /context/query                семантический поиск с правами и фильтрами
GET    /context/{id}                 карточка
DELETE /context/{id}                 удаление (владелец или admin)
GET    /context/history/{agent_id}   история агента

POST   /tasks/submit                 задача описана возможностями, не исполнителем
POST   /tasks/{id}/route             подбор набора агентов
POST   /tasks/{id}/start             старт выполнения (только назначенным)
POST   /tasks/{id}/result            отчёт о результате
GET    /tasks/{id}                   карточка

POST   /permissions/grant            выдать право
DELETE /permissions/{agent_id}/{permission}   отозвать
POST   /permissions/validate         проверка права

GET    /audit/logs                   журнал действий
GET    /audit/verify                 проверка hash-цепочки журнала (ok, checked, broken_at)
GET    /audit/export?format=csv      выгрузка для регулятора
```

### Пример вызова

```bash
# Регистрация первого агента (bootstrap через admin-ключ)
curl -X POST http://localhost:8000/api/v1/agents/register \
  -H "Content-Type: application/json" \
  -H "X-API-Key: am_admin_demo-key" \
  -d '{"name":"Support Agent","capabilities":["ticket_analysis","sentiment_detection"]}'

# Публикация контекста от имени агента (ключ из ответа выше)
curl -X POST http://localhost:8000/api/v1/context/publish \
  -H "Content-Type: application/json" \
  -H "X-API-Key: am_agt_xxxxx_<secret>" \
  -d '{"content":"47 жалоб на задержку доставки","priority":"critical","access_control":["*"]}'
```

---

## Архитектурные решения

**1. Access control проверяется приложением, а не векторным хранилищем.**
ChromaDB хранит только скалярные метаданные и не поддерживает `$contains` по списку,
поэтому фильтрация `access_control` выполняется в `ContextService` поверх результатов
векторного поиска. Это осознанное решение, а не временный костыль: оно одинаково
работает и с `memory`, и с `chroma`.

**2. Роутер собирает набор агентов, а не одного.**
Задача может требовать компетенций, которых нет ни у одного агента. `select_agents`
решает задачу покрытия множеств жадно: берёт агента, закрывающего максимум ещё не
покрытых требований, и останавливается, когда покрытие полное. Если покрыть нельзя —
`422 no_capable_agent`, а не тихое назначение неподходящего исполнителя.

**3. Демо обязано запускаться без инфраструктуры.**
Жюри не поднимет Postgres + Chroma + Redis + Ollama. Поэтому `DATABASE_URL` и
`VECTOR_STORE` переключаются переменными окружения, а код от этого не меняется.

**4. Ключ агента не хранится в открытом виде.**
В БД лежит SHA-256 секрета; `agent_id` в ключе — подсказка для поиска записи,
подлинность подтверждается сравнением хеша.

**5. Время хранится как naive UTC.**
SQLite не пишет смещение часового пояса; единый формат для SQLite и Postgres
исключает расхождения в фильтрации TTL.

**6. LLM не попадает в путь поиска и маршрутизации.**
Она вызывается ровно в одном узле графа (`plan`) и только чтобы предложить
компетенции. Исполнителя выбирает детерминированный роутер по зарегистрированным
возможностям агентов, поэтому ответ модели не может ни уронить демо, ни назначить
агента, который задаче не соответствует.

**7. Подмена модели всегда видна вызывающему.**
`OllamaLLMClient` при сбое возвращает ответ заглушки, но помечает его
`degraded=True`, пишет причину в `error`, а `source` отдаёт `ollama+mock-fallback`.
Молча выдать детерминированную строку за результат анализа означало бы соврать про
качество плана — и в аудит-логе, и в выводе сценария это различимо.

**8. Ветки графа последовательные, а не параллельные.**
Один `AsyncSession` SQLAlchemy не конкурентен, а параллельный опрос агентов всё
равно писал бы находки в одну сессию. Последовательный обход даёт тот же
результат по составу и не требует отдельной сессии на ветку.

**9. Производные записи наследуют access_control источников.**
Находка расследователя получает пересечение прав найденных улик, решение —
пересечение прав инцидента и всех улик, эскалация — права инцидента. Пересечение
только сужает доступ (`*` — публичный, `* ∩ X = X`), поэтому конфиденциальная
улика не становится доступной постороннему агенту через пересказ в находке или
решении. На это есть отдельный тест `TestAccessInheritance`.

**10. Действие агента и его проверка — разные агенты и разные инструменты.**
Исполнитель вызывает инструмент (`act`, `tool.call` в аудите), результат
проверяет агент с компетенциями анализа (`verify`, `tool.verify`), и только потом
задача закрывается. Провал проверки переводит задачу в `failed` и эскалацию, а не
в «completed» с красивым планом. Это делает автономность агентов проверяемой.

**11. Аудит защищён hash-цепочкой (tamper-evident).**
У каждой записи есть `seq`, `prev_hash` и `hash` (SHA-256 канонического JSON:
`sort_keys`, `ensure_ascii=False`, компактные разделители). `GET /audit/verify`
пересчитывает цепочку и возвращает `{ok, checked, broken_at, reason}`: подмена,
удаление или вставка записи ломает цепочку. Миграция `a1b2c3d4e5f6` добавляет
колонки; старые записи остаются с `NULL` и в проверку не входят.

---

## Структура

```
src/agentmyco/
├── main.py            FastAPI app, lifespan, /health
├── config.py          Настройки (env / .env)
├── client.py          HTTP-клиент для сценариев и тестов (ASGI или по сети)
├── embeddings.py      Embedder: hash / sentence-transformers / ollama
├── vectorstore.py     VectorStore: InMemory + Chroma
├── core/              database, security (API-ключи), exceptions
├── models/            ORM: Agent, ContextRecord, Task, PermissionGrant, AuditLog
├── schemas/           Pydantic-схемы запросов/ответов
├── repositories/      Доступ к данным
├── services/          Registry, Context, Task, Permission, Audit, Router, Event, Realtime, Workflow
├── ai/                LLM-клиент (llm_client) и схема плана (prompts)
└── api/v1/            agents, context, tasks, permissions, audit, events
src/dashboard/
├── app.py             Streamlit: навигация, sidebar, health check
├── agents.py          Страница агентов + discovery
├── context.py         Страница контекста + семантический поиск
├── tasks.py           Страница задач
├── audit.py           Журнал аудита + фильтры + экспорт CSV/JSON
└── api_client.py      Синхронный httpx-клиент
scripts/scenario_demo.py       Прогоняемый сценарий с 2 агентами
scripts/scenario_incident.py   Оркестрация инцидента на 3 агентах (Phase 3)
scripts/reindex_embeddings.py  Пересборка векторного индекса при смене бэкенда
scripts/measure_retrieval.py   Замер качества поиска
scripts/migrate.py     Миграции из любого каталога (upgrade/downgrade/revision)
scripts/seed.py        Демо-данные: 5 агентов + 1000 контекстов
migrations/            Alembic: env.py + ревизии схемы (источник истины)
tests/                 unit + integration (256 тестов)
```

## Команды разработчика

```bash
pytest -q                     # тесты
ruff check .                  # линтер
black .                       # форматирование
make migrate                  # применить миграции БД
make seed                     # демо-данные (--reset: пересоздать)
make audit                    # проверка зависимостей на CVE
python scripts/scenario_demo.py
python scripts/scenario_incident.py
```

Windows: кодировка консоли `cp1251` может искажать кириллицу в выводе —
выполните `chcp 65001` перед запуском сценария.

---

## Streamlit Dashboard (Phase 2)

Пять страниц, читающих живой API через `httpx`:

| Страница | Что показывает |
|----------|---------------|
| 🚨 Incident | Хроника инцидента INC-2026-1118: таймлайн 10:00→10:25 из audit-лога и шины событий, вехи SLA, контекст расследования |
| 🤖 Agents | Таблица агентов, статус/загрузка, discovery по capabilities |
| 📚 Context | Семантический поиск, публикация контекста, история агента |
| 📋 Tasks | Список задач с фильтром по статусу, карточка задачи |
| 📜 Audit | Журнал с фильтрами (agent_id, action), экспорт CSV/JSON |

```bash
# 1. Наполнить данными и запустить API
python scripts/seed.py             # 5 агентов + 1000 контекстов + задачи/события
agentmyco                          # или uvicorn agentmyco.main:app

# 2. В другом терминале — дашборд
pip install -e ".[dashboard]"
streamlit run src/dashboard/app.py
```

`seed.py` наполняет ту же БД, что и API (`DATABASE_URL`), и повторный запуск
безопасен: если демо-данные уже есть, он ничего не дублирует. Пересоздать
набор — `python scripts/seed.py --reset` (или `make seed-reset`).

В сайдбаре: URL API-сервера, admin-ключ (ввод в UI, не в код), health-check.

---

## Что дальше

Полный план на оставшиеся 7 недель: [docs/TECHNICAL_SPEC.md](docs/TECHNICAL_SPEC.md)
(реалистичный объём, критерии приёмки, что вырезано и почему).
Задачи по шести ролям: [docs/ROLES.md](docs/ROLES.md)

## Лицензия

MIT
