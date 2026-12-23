"""Локализация дашборда: RU (по умолчанию) и EN.

Язык выбирается query-параметром ``?lang=en`` — тот же паттерн съёмочных
параметров, что уже используются для ``?page=`` (страница) и ``?q=`` (поиск
в Context). Это позволяет снять английский дубль без кликов и без изменения
поведения RU-демо по умолчанию.

``tr(text)`` возвращает английский эквивалент, если язык EN и строка есть в
словаре; иначе — исходную строку. Для интерполированных строк (с переменными)
используются условные выражения прямо на странице, потому что словарь не
покрывает динамические значения.
"""

from __future__ import annotations

import streamlit as st

#: Английские эквиваленты русским UI-строкам дашборда.
_EN: dict[str, str] = {
    # --- app.py: сайдбар ---
    "⚙️ Настройки": "⚙️ Settings",
    "Адрес запущенного сервера AgentMyco": "Address of the running AgentMyco server",
    "Bootstrap-ключ администратора (X-API-Key)": "Administrator bootstrap key (X-API-Key)",
    "Сервер недоступен. Запустите `agentmyco` или `uvicorn agentmyco.main:app`.": (
        "Server unavailable. Run `agentmyco` or `uvicorn agentmyco.main:app`."
    ),
    "Навигация": "Navigation",
    # --- incident.py ---
    "🚨 Инцидент TechStore": "🚨 TechStore Incident",
    "Событий инцидента нет — выполните наполнение: `python scripts/seed.py`.": (
        "No incident events — run seeding: `python scripts/seed.py`."
    ),
    "Пострадало заказов": "Orders affected",
    "Длительность": "Duration",
    "Событий в шине": "Bus events",
    "Действий агентов": "Agent actions",
    "Хроника": "Timeline",
    "Нет действий агентов в окне инцидента — перезапустите seed.": (
        "No agent actions in the incident window — re-run seed."
    ),
    "Контрольные точки SLA": "SLA milestones",
    "Контекст расследования": "Investigation context",
    "Инцидент зарегистрирован": "Incident registered",
    "Аномалия обнаружена": "Anomaly detected",
    "Предупреждение SLA": "SLA warning",
    "Первый ответ": "First response",
    "Инцидент локализован": "Incident localized",
    "Инцидент закрыт": "Incident resolved",
    "Система": "System",
    "Веха": "Milestone",
    "Время": "Time",
    "Топик": "Topic",
    "Действие": "Action",
    "Метка": "Label",
    # --- agents.py ---
    "Нет агентов. Запустите `python scripts/scenario_demo.py`\n"
    "или зарегистрируйте агента через API.": (
        "No agents. Run `python scripts/scenario_demo.py`\n" "or register an agent via the API."
    ),
    "Всего агентов": "Total agents",
    "Активных": "Active",
    "Средняя загрузка": "Average load",
    "🔍 Discovery — найти агентов по capabilities": ("🔍 Discovery — find agents by capabilities"),
    "Capabilities (через запятую)": "Capabilities (comma-separated)",
    "Найти": "Find",
    "Ни один агент не найден.": "No agents found.",
    "Список агентов": "Agent list",
    "Карточка агента": "Agent card",
    # --- context.py ---
    "🔍 Семантический поиск": "🔍 Semantic search",
    "Запрос": "Query",
    "опишите проблему своими словами...": "describe the problem in your own words...",
    "📝 Опубликовать контекст": "📝 Publish context",
    "Содержание": "Content",
    "Опишите контекст...": "Describe the context...",
    "Опубликовать": "Publish",
    "История контекста агента": "Agent context history",
    "Агент": "Agent",
    "У этого агента пока нет контекста.": "This agent has no context yet.",
    # --- audit.py ---
    "Фильтры": "Filters",
    "📥 Скачать CSV": "📥 Download CSV",
    "📥 Скачать JSON": "📥 Download JSON",
    "Детали записи": "Entry details",
    "Выберите запись": "Select an entry",
    "Нет записей аудита.": "No audit entries.",
    # --- tasks.py ---
    "Нет задач. Создайте задачу через форму ниже или API.": (
        "No tasks. Create a task via the form below or the API."
    ),
    "➕ Создать задачу": "➕ Create task",
    "Описание задачи": "Task description",
    "Что нужно сделать...": "What needs to be done...",
    "Required capabilities (через запятую)": "Required capabilities (comma-separated)",
    "Отправить": "Submit",
    "Список задач": "Task list",
    "Фильтр по статусу": "Filter by status",
    "Карточка задачи": "Task card",
}


def lang() -> str:
    """Текущий язык дашборда: ``en`` если ``?lang=en``, иначе ``ru``."""
    try:
        value = (st.query_params.get("lang") or "").strip().lower()
    except Exception:  # noqa: BLE001 — query_params может быть недоступен вне Streamlit
        return "ru"
    return "en" if value == "en" else "ru"


def tr(text: str) -> str:
    """Переводит русскую UI-строку в английскую при языке EN."""
    if lang() == "en":
        return _EN.get(text, text)
    return text
