# AgentMesh

Инфраструктурная платформа координации ИИ-агентов для enterprise: общий семантический
контекст, маршрутизация задач по возможностям, RBAC и неизменяемый аудит.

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

# 1. Прогонять сценарий с двумя агентами (сервер поднимать не нужно)
python scripts/scenario_demo.py

# 2. Либо поднять HTTP-сервер и открыть документацию
agentmesh                       # или: uvicorn agentmesh.main:app --reload
# API docs: http://localhost:8000/docs
```

Сценарий за ~2 секунды проходит весь контур: регистрация двух агентов → публикация
критического инцидента → отказ RBAC постороннему → семантический поиск → маршрутизация
задачи по возможностям → результат → audit trail.

### Через Docker

```bash
docker compose up api              # демо-режим: API + SQLite + in-memory вектор
docker compose --profile full up   # полный стек: Postgres, Redis, ChromaDB, Ollama
```

### Настройки

```bash
copy .env.example .env    # Windows; на Linux: cp .env.example .env
```

| Переменная      | По умолчанию                       | Назначение                                    |
| --------------- | ---------------------------------- | --------------------------------------------- |
| `DATABASE_URL`  | `sqlite+aiosqlite:///./agentmesh.db` | Для продакшена: `postgresql+asyncpg://...`   |
| `VECTOR_STORE`  | `memory`                           | `memory` (демо) или `chroma`                  |
| `ADMIN_API_KEY` | `am_admin_demo-key`                | Bootstrap-ключ: регистрация агентов, выдача прав |
| `OLLAMA_*`      | `localhost:11434`                  | Используется с Phase 2                        |

---

## Что уже работает (Phase 1)

| Компонент                | Статус | Где лежит                                   |
| ------------------------ | ------ | ------------------------------------------- |
| Agent Registry + API-ключи | готово | `services/agent_service.py`                 |
| Discovery по capabilities | готово | там же, `GET /agents/discover`              |
| Shared Context Store     | готово | `services/context_service.py`               |
| Семантический поиск      | готово | `vectorstore.py` (hash-эмбеддинги, 256D)    |
| Task Router              | готово | `services/router_service.py` (greedy set cover) |
| RBAC + API-ключи         | готово | `core/security.py`, `services/permission_service.py` |
| Audit trail              | готово | `services/audit_service.py`, экспорт CSV/JSON |
| Swagger UI               | готово | `/docs`                                     |
| Тесты                    | 41 шт. | `tests/` (`pytest -q`)                      |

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

---

## Структура

```
src/agentmesh/
├── main.py            FastAPI app, lifespan, /health
├── config.py          Настройки (env / .env)
├── client.py          HTTP-клиент для сценариев и тестов (ASGI или по сети)
├── vectorstore.py     VectorStore: InMemory + Chroma, hash-эмбеддинги
├── core/              database, security (API-ключи), exceptions
├── models/            ORM: Agent, ContextRecord, Task, PermissionGrant, AuditLog
├── schemas/           Pydantic-схемы запросов/ответов
├── repositories/      Доступ к данным
├── services/          Registry, Context, Task, Permission, Audit, Router
└── api/v1/            agents, context, tasks, permissions, audit
scripts/scenario_demo.py   Прогоняемый сценарий с 2 агентами
tests/                 unit + integration (41 тест)
```

## Команды разработчика

```bash
pytest -q                     # тесты
ruff check .                  # линтер
black .                       # форматирование
python scripts/scenario_demo.py
```

Windows: кодировка консоли `cp1251` может искажать кириллицу в выводе —
выполните `chcp 65001` перед запуском сценария.

---

## Что дальше

Полный план на оставшиеся 7 недель: [docs/TECHNICAL_SPEC.md](docs/TECHNICAL_SPEC.md)
(реалистичный объём, критерии приёмки, что вырезано и почему).
Задачи по шести ролям: [docs/ROLES.md](docs/ROLES.md)

## Лицензия

MIT
