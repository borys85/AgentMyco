"""Демо-данные AgentMyco: 5 агентов, контекст, задачи и события.

Зачем: пустая БД превращает демонстрацию в «нажми и посмотри на пустую
таблицу». Здесь собирается связный набор данных TechStore — инцидент с
задержками доставки, его расследование и решения, — на котором работают
дашборд, семантический поиск и замеры производительности.

Генератор детерминированный: ``rng_seed`` фиксирует тексты и распределения,
поэтому прогоны воспроизводимы. Идентификаторы записей случайны (uuid) — это
не мешает воспроизводимости содержания, но исключает конфликты при вставке.

Повторный запуск безопасен: если демо-агенты уже есть, наполнение пропускается
(``SeedStats.skipped``). Пересоздать данные — ``reset=True``: удаляются строки
приложения, схема и ревизия Alembic не трогаются.
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agentmyco.config import get_settings
from agentmyco.core.database import (
    get_engine,
    get_session_factory,
    init_db,
    utcnow,
)
from agentmyco.core.security import Principal
from agentmyco.embeddings import embed_texts
from agentmyco.models import (
    Agent,
    AuditLog,
    ContextRecord,
    Event,
    EventDelivery,
    EventSubscription,
    Task,
    new_id,
)
from agentmyco.schemas import (
    AgentRegisterRequest,
    ContextPublishRequest,
    TaskSubmitRequest,
)
from agentmyco.services.agent_service import AgentService
from agentmyco.services.context_service import ContextService
from agentmyco.services.event_service import EventService
from agentmyco.services.permission_service import PermissionService
from agentmyco.services.task_service import TaskService
from agentmyco.vectorstore import get_vector_store

DEFAULT_CONTEXTS = 1000
RNG_SEED = 2026
BATCH_SIZE = 200
INDEX_BATCH = 64

# --- Таймлайн демо-инцидента TechStore: 18.11.2026, 10:00 → 10:25 ---
# Индекс в названии инцидента (``INC-2026-1118``) — дата 18.11.2026. Момент
# таймлайна = ``incident_time(минуты от 10:00)``. Hero-записи (контексты,
# события, задачи, audit) получают эти времена, и дашборд строит по ним
# «Инцидент TechStore». Фоновые записи генератора сохраняют случайные времена
# за последний месяц. Времена — naive UTC, как и везде в схеме (``utcnow``).
INCIDENT_ID = "INC-2026-1118"
INCIDENT_DAY = date(2026, 11, 18)
INCIDENT_WINDOW_MINUTES = 25


def incident_time(minutes: int) -> datetime:
    """Точка таймлайна инцидента: 10:00 ``INCIDENT_DAY`` + ``minutes``."""
    return datetime(INCIDENT_DAY.year, INCIDENT_DAY.month, INCIDENT_DAY.day, 10, 0) + timedelta(
        minutes=minutes
    )


#: Минуты таймлайна для hero-контекстов (порядок ``HERO_CONTEXTS``);
#: ``None`` — фоновая запись, время не привязывается к окну инцидента.
HERO_CONTEXT_MINUTES: tuple[int | None, ...] = (0, 6, 2, None, 25, None, None, None)

#: Минуты таймлайна для событий (порядок ``EVENT_SPECS``).
EVENT_MINUTES: tuple[int, ...] = (0, 2, 6, 4, 12, 25)

#: Задачи инцидента: индекс ``TASK_SPECS`` -> (создание, результат) в минутах.
#: ``None`` в паре — операция не выполнялась либо задача вне сюжета инцидента.
TASK_MINUTES: dict[int, tuple[int, int | None]] = {
    0: (4, 12),
    1: (6, 20),
    2: (2, 10),
    3: (8, None),
    4: (10, None),
    5: (14, None),
    6: (16, None),
    7: (18, None),
    8: (0, 25),
    9: (12, 22),
}

# Имена агентов — константы: на них ссылаются задачи, события и сюжетный контекст.
SUPPORT = "Support Agent"
OPS = "Ops Agent"
ANALYTICS = "Analytics Agent"
FINANCE = "Finance Agent"
COORDINATOR = "Coordinator"

REGIONS = (
    "Москва",
    "Санкт-Петербург",
    "Казань",
    "Екатеринбург",
    "Новосибирск",
    "Краснодар",
    "Нижний Новгород",
    "Самара",
)
WAREHOUSES = ("МСК-4", "Домодедово", "СПБ-2", "Казань-1", "ЕКБ-3")
CARRIERS = ("СДЭК", "Деловые Линии", "ПЭК", "Boxberry", "Почта России")
CHANNELS = ("чат", "email", "телефон", "Telegram")
TONES = ("негативная", "нейтральная", "требует эскалации")
COMPANIES = (
    "ООО «Ромашка»",
    "ИП Смирнов",
    "АО «ТехноСклад»",
    "ООО «Вектор»",
    "ИП Кузнецова",
    "АО «Мегаполис»",
)
METRICS = (
    "среднее время доставки",
    "доля возвратов",
    "стоимость последней мили",
    "NPS",
    "загрузка складов",
)
PERIODS = ("неделю", "месяц", "квартал")
SYMPTOMS = (
    "сортировочный хаб перегружен",
    "сбой маршрутизации заказов",
    "перевозчик не забрал партию",
    "склад закрыт на инвентаризацию",
)
CAUSES = (
    "перегрузка хаба",
    "ошибка в правилах маршрутизации",
    "поломка погрузочной техники",
)
CONDITIONS = (
    "заказ старше 3 дней без движения",
    "клиент повторно открыл обращение",
    "остаток ниже страхового запаса",
)
ACTIONS = (
    "эскалировать координатору инцидентов",
    "переоформить возврат",
    "переключить перевозчика",
)
OWNER_ROLES = ("Ops Agent", "Support Agent", "Finance Agent")


@dataclass(frozen=True, slots=True)
class AgentSpec:
    name: str
    role: str
    capabilities: tuple[str, ...]
    description: str
    load: float
    team: str


AGENTS = (
    AgentSpec(
        name=SUPPORT,
        role="worker",
        capabilities=("customer_communication", "ticket_analysis", "sentiment_detection"),
        description="Обработка обращений клиентов TechStore, разбор жалоб и возвратов",
        load=0.35,
        team="support",
    ),
    AgentSpec(
        name=OPS,
        role="worker",
        capabilities=("transport_scheduling", "warehouse_management", "route_optimization"),
        description="Логистика: маршруты, склады, перевозчики, загрузка хабов",
        load=0.55,
        team="operations",
    ),
    AgentSpec(
        name=ANALYTICS,
        role="analyst",
        capabilities=("data_analysis", "anomaly_detection", "reporting"),
        description="Анализ метрик, поиск аномалий и подготовка отчётов",
        load=0.20,
        team="analytics",
    ),
    AgentSpec(
        name=FINANCE,
        role="analyst",
        capabilities=("cost_analysis", "invoice_processing", "budget_planning"),
        description="Счета перевозчиков, стоимость последней мили, бюджет логистики",
        load=0.10,
        team="finance",
    ),
    AgentSpec(
        name=COORDINATOR,
        role="manager",
        capabilities=("incident_management", "task_delegation", "sla_monitoring"),
        description="Координация инцидентов, распределение задач и контроль SLA",
        load=0.15,
        team="operations",
    ),
)

# Категория контекста -> агент-владелец. Так истории агентов выглядят связно:
# жалобы у поддержки, склады у логистики, счета у финансов.
CATEGORY_OWNERS = {
    "customer_complaints": SUPPORT,
    "delivery_reports": OPS,
    "warehouse": OPS,
    "inventory": OPS,
    "finance": FINANCE,
    "incidents": COORDINATOR,
    "analytics": ANALYTICS,
    "knowledge_base": COORDINATOR,
}
_CATEGORIES = tuple(CATEGORY_OWNERS)
_CATEGORY_WEIGHTS = (30, 18, 12, 10, 8, 10, 7, 5)
_PRIORITIES = ("low", "normal", "high", "critical")
_PRIORITY_WEIGHTS = (15, 60, 18, 7)

# Сюжет демо: инцидент 18.11.2026, 10:00-10:25. Эти записи публикуются через
# сервис (а не bulk-вставкой), поэтому попадают в audit trail и в векторный
# индекс — именно их находит семантический поиск на защите.
HERO_CONTEXTS = (
    (
        SUPPORT,
        "КРИТИЧЕСКИЙ ИНЦИДЕНТ: за последний час 47 жалоб на задержку доставки. "
        "Среднее время доставки выросло с 2 до 7 дней, 83% обращений из Московского "
        "региона. Клиенты угрожают отменой заказов.",
        "customer_complaints",
        "critical",
        ("*",),
        {"incident": "INC-2026-1118", "region": "moscow", "affected_orders": 47},
    ),
    (
        OPS,
        "Сортировочный хаб МСК-4 перегружен: загрузка 112%, очередь на отгрузку 340 "
        "заказов. Рекомендация: перераспределить 40% потока на склад Домодедово.",
        "delivery_reports",
        "high",
        ("*",),
        {"incident": "INC-2026-1118", "warehouse": "МСК-4", "queue": 340},
    ),
    (
        ANALYTICS,
        "Аномалия метрики «среднее время доставки»: +250% к базовой линии за неделю. "
        "Начало отклонения — вторник, 10:05. Коррелирует с ростом очереди на МСК-4.",
        "analytics",
        "high",
        ("*",),
        {"incident": "INC-2026-1118", "metric": "delivery_time"},
    ),
    (
        OPS,
        "Перевозчик «Деловые Линии» не забрал партию из 120 заказов 12 ноября: "
        "причина — сбой слота забора. Партия перенесена на следующий день.",
        "delivery_reports",
        "normal",
        ("*",),
        {"carrier": "Деловые Линии", "affected_orders": 120},
    ),
    (
        COORDINATOR,
        "SLA инцидента INC-2026-1118: первый ответ 10:04, локализация 10:12, "
        "решение 10:25. Пострадало 47 заказов, компенсации согласованы.",
        "incidents",
        "high",
        ("*",),
        {"incident": "INC-2026-1118", "time_to_resolve_min": 25},
    ),
    (
        SUPPORT,
        "Клиент TechStore сообщает: заказ №482913 доставлен с повреждённой упаковкой, "
        "возврат оформлен, компенсация 1500 ₽ начислена.",
        "customer_complaints",
        "normal",
        ("*",),
        {"order_id": 482913, "compensation_rub": 1500},
    ),
    (
        FINANCE,
        "Стоимость последней мили в Московском регионе выросла на 18% за месяц из-за "
        "перераспределения потока на Домодедово. Бюджет перевозок: 2.4 млн ₽.",
        "finance",
        "normal",
        ("role:manager",),
        {"region": "moscow", "budget_rub": 2_400_000},
    ),
    (
        COORDINATOR,
        "Регламент KB-114: при загрузке склада выше 95% переключать приёмку на "
        "резервный хаб и уведомлять координатора инцидентов.",
        "knowledge_base",
        "normal",
        ("*",),
        {"regulation": "KB-114", "threshold_pct": 95},
    ),
)


@dataclass(frozen=True, slots=True)
class TaskSpec:
    description: str
    capabilities: tuple[str, ...]
    priority: str
    status: str
    result: dict[str, Any] | None = None


# Жизненный цикл задач: все статусы дашборда заполнены, а маршрутизация идёт
# настоящим ``select_agents`` — назначения в демо не выдуманы.
TASK_SPECS = (
    TaskSpec(
        "Разобрать всплеск жалоб на задержки доставки в Московском регионе",
        ("ticket_analysis", "sentiment_detection"),
        "critical",
        "completed",
        {"root_cause": "перегрузка сортировочного хаба МСК-4", "handled_tickets": 47},
    ),
    TaskSpec(
        "Перераспределить поток заказов с перегруженного хаба МСК-4",
        ("transport_scheduling", "warehouse_management"),
        "critical",
        "completed",
        {"moved_share": 0.4, "target_warehouse": "Домодедово", "queue_after": 120},
    ),
    TaskSpec(
        "Подтвердить аномалию среднего времени доставки по данным за неделю",
        ("data_analysis", "anomaly_detection"),
        "high",
        "completed",
        {"deviation_pct": 250, "baseline_days": 2.0, "current_days": 7.0},
    ),
    TaskSpec(
        "Сверить счета перевозчиков за ноябрь и найти расхождения",
        ("invoice_processing", "cost_analysis"),
        "normal",
        "in_progress",
    ),
    TaskSpec(
        "Подготовить отчёт по SLA за неделю для координатора инцидентов",
        ("reporting", "sla_monitoring"),
        "normal",
        "routed",
    ),
    TaskSpec(
        "Обновить регламент обработки возвратов повреждённой упаковки",
        ("customer_communication", "ticket_analysis"),
        "low",
        "pending",
    ),
    TaskSpec(
        "Оценить бюджет перевозок на декабрь с учётом роста тарифов",
        ("budget_planning",),
        "high",
        "routed",
    ),
    TaskSpec(
        "Проверить остатки на складе Домодедово после перераспределения потока",
        ("warehouse_management", "data_analysis"),
        "normal",
        "pending",
    ),
    TaskSpec(
        "Разобрать инцидент INC-2026-1118 и зафиксировать таймлайн",
        ("incident_management", "transport_scheduling"),
        "critical",
        "completed",
        {"incident": "INC-2026-1118", "time_to_resolve_min": 25, "affected_orders": 47},
    ),
    TaskSpec(
        "Найти первопричину роста возвратов за последний квартал",
        ("data_analysis", "ticket_analysis"),
        "high",
        "failed",
        {"reason": "недостаточно данных за квартал: часть выгрузок утеряна"},
    ),
)


@dataclass(frozen=True, slots=True)
class EventSpec:
    topic: str
    publisher: str
    payload: dict[str, Any]
    priority: str = "normal"


EVENT_SPECS = (
    EventSpec(
        "incident.opened",
        COORDINATOR,
        {"incident": "INC-2026-1118", "region": "moscow", "orders": 47},
        "critical",
    ),
    EventSpec(
        "incident.detected",
        ANALYTICS,
        {"incident": "INC-2026-1118", "signal": "delivery_time_anomaly"},
        "high",
    ),
    EventSpec(
        "sla.warning",
        OPS,
        {"incident": "INC-2026-1118", "warehouse": "МСК-4", "queue": 340, "threshold": 300},
        "high",
    ),
    EventSpec(
        "task.routed",
        COORDINATOR,
        {"incident": "INC-2026-1118", "task": "Разобрать всплеск жалоб", "assignee": SUPPORT},
    ),
    EventSpec(
        "task.completed",
        SUPPORT,
        {"incident": "INC-2026-1118", "task": "Разобрать всплеск жалоб", "handled_tickets": 47},
    ),
    EventSpec(
        "incident.resolved",
        COORDINATOR,
        {"incident": "INC-2026-1118", "time_to_resolve_min": 25},
        "high",
    ),
)

SUBSCRIPTIONS = (
    (COORDINATOR, "incident.*"),
    (OPS, "incident.*"),
    (SUPPORT, "task.*"),
    (ANALYTICS, "sla.*"),
)

# Порядок удаления учитывает FK: сначала конверты и подписки, затем агенты.
_RESET_ORDER = (
    "event_deliveries",
    "event_subscriptions",
    "events",
    "permission_grants",
    "context_records",
    "tasks",
    "audit_logs",
    "agents",
)


@dataclass(slots=True)
class SeedStats:
    agents: int = 0
    contexts: int = 0
    tasks: int = 0
    events: int = 0
    subscriptions: int = 0
    audit: int = 0
    indexed: int = 0
    skipped: bool = False
    elapsed: float = 0.0


def _money(amount: int) -> str:
    return f"{amount:,}".replace(",", " ")


def _generate_context(rng: random.Random) -> tuple[str, str, dict[str, Any]]:
    """Один контекст: (категория, текст, метаданные). Распределения заданы весами."""

    category = rng.choices(_CATEGORIES, weights=_CATEGORY_WEIGHTS, k=1)[0]
    region = rng.choice(REGIONS)

    if category == "customer_complaints":
        order = rng.randrange(100_000, 999_999)
        days = rng.randrange(1, 9)
        if rng.random() < 0.6:
            content = (
                f"Клиент {rng.choice(COMPANIES)} из {region} сообщает о задержке заказа "
                f"№{order} на {days} дн. Канал: {rng.choice(CHANNELS)}. "
                f"Тональность: {rng.choice(TONES)}."
            )
        else:
            content = (
                f"Обращение по заказу №{order} ({region}): доставка переносилась {days} раз, "
                f"клиент просит компенсацию. Перевозчик: {rng.choice(CARRIERS)}."
            )
        meta = {"region": region, "order_id": order}
    elif category == "delivery_reports":
        carrier = rng.choice(CARRIERS)
        planned = rng.randrange(80, 400)
        late = rng.randrange(0, planned // 4 + 1)
        content = (
            f"Отчёт перевозчика {carrier}: доставлено {planned - late} из {planned} заказов, "
            f"опозданий {late}, среднее время в пути {rng.randrange(18, 96)} ч. "
            f"Регион: {region}."
        )
        meta = {"region": region, "carrier": carrier}
    elif category == "warehouse":
        warehouse = rng.choice(WAREHOUSES)
        load = rng.randrange(55, 118)
        content = (
            f"Склад {warehouse}: загрузка {load}%, свободно {rng.randrange(0, 90)} паллетомест, "
            f"обработано за смену {rng.randrange(400, 2600)} заказов. Регион: {region}."
        )
        meta = {"region": region, "warehouse": warehouse, "load_pct": load}
    elif category == "inventory":
        warehouse = rng.choice(WAREHOUSES)
        sku = f"SKU-{rng.randrange(1000, 9999)}"
        content = (
            f"Остаток {sku} на складе {warehouse}: {rng.randrange(0, 400)} шт при страховом "
            f"запасе {rng.randrange(80, 200)} шт. Требуется дозаказ у поставщика."
        )
        meta = {"region": region, "warehouse": warehouse, "sku": sku}
    elif category == "finance":
        carrier = rng.choice(CARRIERS)
        amount = rng.randrange(50_000, 900_000)
        content = (
            f"Счёт №{rng.randrange(10_000, 99_999)} от {carrier} на {_money(amount)} ₽, "
            f"срок оплаты {rng.randrange(1, 29):02d}.{rng.randrange(1, 13):02d}.2026, "
            f"статус: согласование."
        )
        meta = {"region": region, "carrier": carrier, "amount_rub": amount}
    elif category == "incidents":
        code = f"INC-2026-{rng.randrange(1000, 9999)}"
        if rng.random() < 0.5:
            content = (
                f"Инцидент {code}: {rng.choice(SYMPTOMS)}. Затронуто "
                f"{rng.randrange(10, 200)} заказов, регион {region}, SLA под угрозой."
            )
        else:
            content = (
                f"Инцидент {code} закрыт: причина — {rng.choice(CAUSES)}, восстановление "
                f"{rng.randrange(5, 90)} мин, пострадало {rng.randrange(10, 200)} заказов."
            )
        meta = {"region": region, "incident": code}
    elif category == "analytics":
        metric = rng.choice(METRICS)
        content = (
            f"Аномалия метрики «{metric}»: отклонение {rng.randrange(15, 260)}% от базовой "
            f"линии за {rng.choice(PERIODS)}. Регион: {region}."
        )
        meta = {"region": region, "metric": metric}
    else:
        code = f"KB-{rng.randrange(100, 999)}"
        content = (
            f"Регламент {code}: при условии «{rng.choice(CONDITIONS)}» выполнить "
            f"«{rng.choice(ACTIONS)}». Владелец процесса — {rng.choice(OWNER_ROLES)}."
        )
        meta = {"region": region, "regulation": code}

    return category, content, {"source": "seed", **meta}


def _generate_context_en(rng: random.Random) -> tuple[str, str, dict[str, Any]]:
    """Английский аналог ``_generate_context``: те же категории и веса."""

    category = rng.choices(_CATEGORIES, weights=_CATEGORY_WEIGHTS, k=1)[0]
    region = rng.choice(REGIONS_EN)

    if category == "customer_complaints":
        order = rng.randrange(100_000, 999_999)
        days = rng.randrange(1, 9)
        if rng.random() < 0.6:
            content = (
                f"Customer {rng.choice(COMPANIES_EN)} from {region} reports order "
                f"#{order} delayed by {days} days. Channel: {rng.choice(CHANNELS_EN)}. "
                f"Sentiment: {rng.choice(TONES_EN)}."
            )
        else:
            content = (
                f"Ticket for order #{order} ({region}): delivery was rescheduled {days} times, "
                f"the customer requests compensation. Carrier: {rng.choice(CARRIERS_EN)}."
            )
        meta = {"region": region, "order_id": order}
    elif category == "delivery_reports":
        carrier = rng.choice(CARRIERS_EN)
        planned = rng.randrange(80, 400)
        late = rng.randrange(0, planned // 4 + 1)
        content = (
            f"Carrier {carrier} report: delivered {planned - late} of {planned} orders, "
            f"late {late}, average transit time {rng.randrange(18, 96)} h. "
            f"Region: {region}."
        )
        meta = {"region": region, "carrier": carrier}
    elif category == "warehouse":
        warehouse = rng.choice(WAREHOUSES_EN)
        load = rng.randrange(55, 118)
        content = (
            f"Warehouse {warehouse}: load {load}%, free {rng.randrange(0, 90)} pallet slots, "
            f"processed per shift {rng.randrange(400, 2600)} orders. Region: {region}."
        )
        meta = {"region": region, "warehouse": warehouse, "load_pct": load}
    elif category == "inventory":
        warehouse = rng.choice(WAREHOUSES_EN)
        sku = f"SKU-{rng.randrange(1000, 9999)}"
        content = (
            f"Stock {sku} at warehouse {warehouse}: {rng.randrange(0, 400)} pcs against "
            f"safety stock {rng.randrange(80, 200)} pcs. Reorder from the supplier required."
        )
        meta = {"region": region, "warehouse": warehouse, "sku": sku}
    elif category == "finance":
        carrier = rng.choice(CARRIERS_EN)
        amount = rng.randrange(50_000, 900_000)
        content = (
            f"Invoice #{rng.randrange(10_000, 99_999)} from {carrier} for {_money(amount)} RUB, "
            f"due {rng.randrange(1, 29):02d}.{rng.randrange(1, 13):02d}.2026, "
            f"status: pending approval."
        )
        meta = {"region": region, "carrier": carrier, "amount_rub": amount}
    elif category == "incidents":
        code = f"INC-2026-{rng.randrange(1000, 9999)}"
        if rng.random() < 0.5:
            content = (
                f"Incident {code}: {rng.choice(SYMPTOMS_EN)}. Affected "
                f"{rng.randrange(10, 200)} orders, region {region}, SLA at risk."
            )
        else:
            content = (
                f"Incident {code} resolved: cause is {rng.choice(CAUSES_EN)}, recovery "
                f"{rng.randrange(5, 90)} min, {rng.randrange(10, 200)} orders affected."
            )
        meta = {"region": region, "incident": code}
    elif category == "analytics":
        metric = rng.choice(METRICS_EN)
        content = (
            f"Metric anomaly '{metric}': deviation {rng.randrange(15, 260)}% from the baseline "
            f"over the {rng.choice(PERIODS_EN)}. Region: {region}."
        )
        meta = {"region": region, "metric": metric}
    else:
        code = f"KB-{rng.randrange(100, 999)}"
        content = (
            f"Regulation {code}: when '{rng.choice(CONDITIONS_EN)}' occurs, perform "
            f"'{rng.choice(ACTIONS_EN)}'. Process owner: {rng.choice(OWNER_ROLES_EN)}."
        )
        meta = {"region": region, "regulation": code}

    return category, content, {"source": "seed", **meta}


def _access_control(rng: random.Random, owner_id: str, agent_ids: list[str]) -> list[str]:
    """Кому виден контекст: публичный, только менеджерам или одному агенту."""

    roll = rng.random()
    if roll < 0.86:
        control = ["*"]
    elif roll < 0.94:
        control = ["role:manager"]
    else:
        control = [rng.choice([agent_id for agent_id in agent_ids if agent_id != owner_id])]
    return sorted({owner_id, *control})


async def reset_data() -> None:
    """Удаляет строки приложения. Схема и ``alembic_version`` остаются."""

    engine = get_engine()
    async with engine.begin() as conn:
        for table in _RESET_ORDER:
            await conn.execute(text(f"DELETE FROM {table}"))
    await get_vector_store().reset()


async def _existing_demo_agents(
    factory: async_sessionmaker[AsyncSession],
) -> list[str]:
    async with factory() as session:
        service = AgentService(session)
        found = []
        for spec in AGENTS:
            if await service.get_by_name(spec.name) is not None:
                found.append(spec.name)
    return found


# --- Английский набор демо-данных (seed --lang en) ---------------------------
# Тот же сюжет и распределения, тексты на английском. Нужен для английской
# версии демо (видео EN): дашборд и семантический поиск не должны показывать
# русские записи. Набор по умолчанию — русский (выше), его поведение не меняется.

REGIONS_EN = (
    "Moscow",
    "Saint Petersburg",
    "Kazan",
    "Yekaterinburg",
    "Novosibirsk",
    "Krasnodar",
    "Nizhny Novgorod",
    "Samara",
)
WAREHOUSES_EN = ("MSK-4", "Domodedovo", "SPB-2", "Kazan-1", "EKB-3")
CARRIERS_EN = ("CDEK", "Delovye Linii", "PEK", "Boxberry", "Russian Post")
CHANNELS_EN = ("chat", "email", "phone", "Telegram")
TONES_EN = ("negative", "neutral", "escalation requested")
COMPANIES_EN = (
    "Romashka LLC",
    "IP Smirnov",
    "TekhnoSklad JSC",
    "Vektor LLC",
    "IP Kuznetsova",
    "Megapolis JSC",
)
METRICS_EN = (
    "average delivery time",
    "return rate",
    "last-mile cost",
    "NPS",
    "warehouse load",
)
PERIODS_EN = ("week", "month", "quarter")
SYMPTOMS_EN = (
    "sorting hub overloaded",
    "order routing failure",
    "carrier missed pickup",
    "warehouse closed for inventory",
)
CAUSES_EN = (
    "hub overload",
    "routing rules error",
    "loading equipment failure",
)
CONDITIONS_EN = (
    "order older than 3 days without movement",
    "customer reopened the ticket",
    "stock below safety level",
)
ACTIONS_EN = (
    "escalate to incident coordinator",
    "reissue the return",
    "switch carrier",
)
OWNER_ROLES_EN = ("Ops Agent", "Support Agent", "Finance Agent")

AGENTS_EN = (
    AgentSpec(
        name=SUPPORT,
        role="worker",
        capabilities=("customer_communication", "ticket_analysis", "sentiment_detection"),
        description="Handling TechStore customer tickets, complaints and returns",
        load=0.35,
        team="support",
    ),
    AgentSpec(
        name=OPS,
        role="worker",
        capabilities=("transport_scheduling", "warehouse_management", "route_optimization"),
        description="Logistics: routes, warehouses, carriers, hub load",
        load=0.55,
        team="operations",
    ),
    AgentSpec(
        name=ANALYTICS,
        role="analyst",
        capabilities=("data_analysis", "anomaly_detection", "reporting"),
        description="Metric analysis, anomaly detection and reporting",
        load=0.20,
        team="analytics",
    ),
    AgentSpec(
        name=FINANCE,
        role="analyst",
        capabilities=("cost_analysis", "invoice_processing", "budget_planning"),
        description="Carrier invoices, last-mile cost, logistics budget",
        load=0.10,
        team="finance",
    ),
    AgentSpec(
        name=COORDINATOR,
        role="manager",
        capabilities=("incident_management", "task_delegation", "sla_monitoring"),
        description="Incident coordination, task delegation and SLA control",
        load=0.15,
        team="operations",
    ),
)

HERO_CONTEXTS_EN = (
    (
        SUPPORT,
        "CRITICAL INCIDENT: 47 delivery delay complaints in the last hour. "
        "Average delivery time grew from 2 to 7 days, 83% of reports from the Moscow "
        "region. Customers threaten to cancel orders.",
        "customer_complaints",
        "critical",
        ("*",),
        {"incident": "INC-2026-1118", "region": "moscow", "affected_orders": 47},
    ),
    (
        OPS,
        "MSK-4 sorting hub is overloaded: load 112%, dispatch queue 340 orders. "
        "Recommendation: redistribute 40% of the flow to the Domodedovo warehouse.",
        "delivery_reports",
        "high",
        ("*",),
        {"incident": "INC-2026-1118", "warehouse": "MSK-4", "queue": 340},
    ),
    (
        ANALYTICS,
        "Metric anomaly 'average delivery time': +250% vs baseline over the week. "
        "Deviation started Tuesday, 10:05. Correlates with the MSK-4 queue growth.",
        "analytics",
        "high",
        ("*",),
        {"incident": "INC-2026-1118", "metric": "delivery_time"},
    ),
    (
        OPS,
        "Carrier 'Delovye Linii' did not pick up a batch of 120 orders on November 12: "
        "cause is a pickup slot failure. The batch was moved to the next day.",
        "delivery_reports",
        "normal",
        ("*",),
        {"carrier": "Delovye Linii", "affected_orders": 120},
    ),
    (
        COORDINATOR,
        "SLA of incident INC-2026-1118: first response 10:04, localization 10:12, "
        "resolution 10:25. 47 orders affected, compensations approved.",
        "incidents",
        "high",
        ("*",),
        {"incident": "INC-2026-1118", "time_to_resolve_min": 25},
    ),
    (
        SUPPORT,
        "A TechStore customer reports: order #482913 delivered with damaged packaging, "
        "return filed, compensation of 1500 RUB credited.",
        "customer_complaints",
        "normal",
        ("*",),
        {"order_id": 482913, "compensation_rub": 1500},
    ),
    (
        FINANCE,
        "Last-mile cost in the Moscow region grew by 18% over the month due to "
        "flow redistribution to Domodedovo. Transportation budget: 2.4M RUB.",
        "finance",
        "normal",
        ("role:manager",),
        {"region": "moscow", "budget_rub": 2_400_000},
    ),
    (
        COORDINATOR,
        "Regulation KB-114: when warehouse load exceeds 95%, switch intake to "
        "the reserve hub and notify the incident coordinator.",
        "knowledge_base",
        "normal",
        ("*",),
        {"regulation": "KB-114", "threshold_pct": 95},
    ),
)

TASK_SPECS_EN = (
    TaskSpec(
        "Handle the surge of delivery delay complaints in the Moscow region",
        ("ticket_analysis", "sentiment_detection"),
        "critical",
        "completed",
        {"root_cause": "MSK-4 sorting hub overload", "handled_tickets": 47},
    ),
    TaskSpec(
        "Redistribute order flow from the overloaded MSK-4 hub",
        ("transport_scheduling", "warehouse_management"),
        "critical",
        "completed",
        {"moved_share": 0.4, "target_warehouse": "Domodedovo", "queue_after": 120},
    ),
    TaskSpec(
        "Confirm the average delivery time anomaly using weekly data",
        ("data_analysis", "anomaly_detection"),
        "high",
        "completed",
        {"deviation_pct": 250, "baseline_days": 2.0, "current_days": 7.0},
    ),
    TaskSpec(
        "Reconcile carrier invoices for November and find discrepancies",
        ("invoice_processing", "cost_analysis"),
        "normal",
        "in_progress",
    ),
    TaskSpec(
        "Prepare the weekly SLA report for the incident coordinator",
        ("reporting", "sla_monitoring"),
        "normal",
        "routed",
    ),
    TaskSpec(
        "Update the return handling regulation for damaged packaging",
        ("customer_communication", "ticket_analysis"),
        "low",
        "pending",
    ),
    TaskSpec(
        "Estimate the December transportation budget given tariff growth",
        ("budget_planning",),
        "high",
        "routed",
    ),
    TaskSpec(
        "Check Domodedovo warehouse stock after the flow redistribution",
        ("warehouse_management", "data_analysis"),
        "normal",
        "pending",
    ),
    TaskSpec(
        "Handle incident INC-2026-1118 and record the timeline",
        ("incident_management", "transport_scheduling"),
        "critical",
        "completed",
        {"incident": "INC-2026-1118", "time_to_resolve_min": 25, "affected_orders": 47},
    ),
    TaskSpec(
        "Find the root cause of the return growth over the last quarter",
        ("data_analysis", "ticket_analysis"),
        "high",
        "failed",
        {"reason": "insufficient quarterly data: some exports were lost"},
    ),
)

EVENT_SPECS_EN = (
    EventSpec(
        "incident.opened",
        COORDINATOR,
        {"incident": "INC-2026-1118", "region": "moscow", "orders": 47},
        "critical",
    ),
    EventSpec(
        "incident.detected",
        ANALYTICS,
        {"incident": "INC-2026-1118", "signal": "delivery_time_anomaly"},
        "high",
    ),
    EventSpec(
        "sla.warning",
        OPS,
        {"incident": "INC-2026-1118", "warehouse": "MSK-4", "queue": 340, "threshold": 300},
        "high",
    ),
    EventSpec(
        "task.routed",
        COORDINATOR,
        {"incident": "INC-2026-1118", "task": "Handle the complaint surge", "assignee": SUPPORT},
    ),
    EventSpec(
        "task.completed",
        SUPPORT,
        {
            "incident": "INC-2026-1118",
            "task": "Handle the complaint surge",
            "handled_tickets": 47,
        },
    ),
    EventSpec(
        "incident.resolved",
        COORDINATOR,
        {"incident": "INC-2026-1118", "time_to_resolve_min": 25},
        "high",
    ),
)


async def _seed_agents(
    session: AsyncSession, specs: tuple[AgentSpec, ...] = AGENTS
) -> dict[str, Agent]:
    service = AgentService(session)
    seeded: dict[str, Agent] = {}
    for spec in specs:
        agent, _api_key = await service.register(
            AgentRegisterRequest(
                name=spec.name,
                description=spec.description,
                capabilities=list(spec.capabilities),
                role=spec.role,
                extra_metadata={"team": spec.team, "seed": True},
            )
        )
        # Загрузка видна в дашборде и влияет на match_score при discovery.
        seeded[spec.name] = await service.heartbeat(agent.id, spec.load)
    return seeded


async def _principals(session: AsyncSession, agents: dict[str, Agent]) -> dict[str, Principal]:
    """Principal с реальными правами из БД: сервисы проверяют RBAC по ним."""

    service = PermissionService(session)
    return {
        agent.id: await service.principal(agent.id, agent.name, agent.role)
        for agent in agents.values()
    }


async def _seed_hero_contexts(
    session: AsyncSession,
    agents: dict[str, Agent],
    principals: dict[str, Principal],
    hero: tuple = HERO_CONTEXTS,
) -> list[tuple[str, int]]:
    """Публикует hero-контексты и возвращает [(id, минута таймлайна)].

    Записи с минутой ``None`` (фоновые) не участвуют в окне инцидента.
    """

    service = ContextService(session)
    placed: list[tuple[str, int]] = []
    for index, (agent_name, content, category, priority, access, metadata) in enumerate(hero):
        record = await service.publish(
            principals[agents[agent_name].id],
            ContextPublishRequest(
                content=content,
                category=category,
                priority=priority,
                access_control=list(access),
                extra_metadata=dict(metadata),
            ),
        )
        minute = HERO_CONTEXT_MINUTES[index]
        if minute is not None:
            placed.append((record.id, minute))
    return placed


async def _seed_contexts(
    session: AsyncSession,
    agents: dict[str, Agent],
    principals: dict[str, Principal],
    count: int,
    rng: random.Random,
    now: datetime,
    lang: str = "ru",
) -> list[ContextRecord]:
    agent_ids = list(principals)
    records: list[ContextRecord] = []
    generator = _generate_context_en if lang == "en" else _generate_context
    for _ in range(count):
        category, content, meta = generator(rng)
        owner = agents[CATEGORY_OWNERS[category]]
        roll = rng.random()
        if roll < 0.06:
            expires_at: datetime | None = now - timedelta(hours=rng.randrange(2, 72))
        elif roll < 0.12:
            expires_at = now + timedelta(hours=rng.randrange(12, 72))
        else:
            expires_at = None
        records.append(
            ContextRecord(
                id=new_id("ctx"),
                agent_id=owner.id,
                content=content,
                category=category,
                priority=rng.choices(_PRIORITIES, weights=_PRIORITY_WEIGHTS, k=1)[0],
                access_control=_access_control(rng, owner.id, agent_ids),
                extra_metadata=meta,
                expires_at=expires_at,
                created_at=now - timedelta(minutes=rng.randrange(0, 60 * 24 * 30)),
            )
        )

    for start in range(0, len(records), BATCH_SIZE):
        session.add_all(records[start : start + BATCH_SIZE])
        await session.commit()
    return records


async def _seed_tasks(
    session: AsyncSession,
    agents: dict[str, Agent],
    principals: dict[str, Principal],
    specs: tuple = TASK_SPECS,
) -> list[tuple[str, int, int | None]]:
    """Выполняет полный цикл задач и возвращает [(task_id, create_min, result_min)].

    ``result_min`` — None для задач без результата (pending, in_progress, routed).
    """

    service = TaskService(session)
    coordinator = principals[agents[COORDINATOR].id]
    placed: list[tuple[str, int, int | None]] = []

    for index, spec in enumerate(specs):
        create_min, result_min = TASK_MINUTES.get(index, (None, None))
        task = await service.submit(
            coordinator,
            TaskSubmitRequest(
                description=spec.description,
                required_capabilities=list(spec.capabilities),
                priority=spec.priority,
            ),
        )
        if spec.status == "pending":
            placed.append((task.id, create_min, None))
            continue
        task, selected = await service.route(coordinator, task.id)
        if spec.status == "routed":
            placed.append((task.id, create_min, None))
            continue
        assignee = principals[selected[0][0].id]
        await service.start(assignee, task.id)
        if spec.status == "in_progress":
            placed.append((task.id, create_min, None))
            continue
        await service.submit_result(assignee, task.id, spec.status, dict(spec.result or {}))
        placed.append((task.id, create_min, result_min))

    return placed


async def _seed_events(
    session: AsyncSession,
    agents: dict[str, Agent],
    principals: dict[str, Principal],
    specs: tuple = EVENT_SPECS,
) -> list[tuple[str, int]]:
    """Публикует события и возвращает [(event_id, минута таймлайна)]."""

    service = EventService(session)
    for agent_name, topic in SUBSCRIPTIONS:
        await service.subscribe(principals[agents[agent_name].id], topic)

    placed: list[tuple[str, int]] = []
    for index, spec in enumerate(specs):
        event, _ = await service.publish(
            principals[agents[spec.publisher].id],
            spec.topic,
            dict(spec.payload),
            spec.priority,
        )
        placed.append((event.id, EVENT_MINUTES[index]))
    return placed


async def _apply_incident_timeline(
    session: AsyncSession,
    hero_contexts: list[tuple[str, int]],
    tasks: list[tuple[str, int, int | None]],
    events: list[tuple[str, int]],
) -> None:
    """Ставит записям сюжета явные времена из окна 10:00→10:25.

    Сервисы создают всё «в одну секунду» (``utcnow``), поэтому без этого шага
    таймлайн инцидента на дашборде построить нельзя: порядок есть, а момента
    времени нет. Обновления идут поверх записанных сервисами строк (id те же),
    audit-строки сюжета подтягиваются по resource_id.

    Только типизированный ``update()``: сырой SQL с datetime-параметром отдаёт
    значение адаптеру sqlite (без микросекунд), и строковое сравнение на границе
    окна начинает терять ровно-минутные записи.
    """

    for context_id, minute in hero_contexts:
        when = incident_time(minute)
        await session.execute(
            update(ContextRecord).where(ContextRecord.id == context_id).values(created_at=when)
        )
        await session.execute(
            update(AuditLog)
            .where(AuditLog.resource_id == context_id, AuditLog.action == "context.publish")
            .values(created_at=when)
        )

    for event_id, minute in events:
        when = incident_time(minute)
        await session.execute(update(Event).where(Event.id == event_id).values(created_at=when))
        await session.execute(
            update(EventDelivery).where(EventDelivery.event_id == event_id).values(created_at=when)
        )
        await session.execute(
            update(AuditLog)
            .where(AuditLog.resource_id == event_id, AuditLog.action == "event.publish")
            .values(created_at=when)
        )

    for task_id, create_min, result_min in tasks:
        if create_min is None:
            continue
        created = incident_time(create_min)
        await session.execute(
            update(AuditLog)
            .where(
                AuditLog.resource_id == task_id,
                AuditLog.action.in_(("task.submit", "task.route")),
            )
            .values(created_at=created)
        )
        await session.execute(
            update(Task).where(Task.id == task_id).values(created_at=created, updated_at=created)
        )
        if result_min is not None:
            finished = incident_time(result_min)
            await session.execute(
                update(AuditLog)
                .where(AuditLog.resource_id == task_id, AuditLog.action == "task.result")
                .values(created_at=finished)
            )
            await session.execute(
                update(Task).where(Task.id == task_id).values(updated_at=finished)
            )

    await session.commit()


async def _index_contexts(records: list[ContextRecord]) -> int:
    """Считает векторы для вставленных записей пачками (нужно для ChromaDB)."""

    store = get_vector_store()
    indexed = 0
    for start in range(0, len(records), INDEX_BATCH):
        batch = records[start : start + INDEX_BATCH]
        vectors = await embed_texts([record.content for record in batch])
        await store.upsert_many(
            [
                (
                    record.id,
                    record.content,
                    vector,
                    {
                        "agent_id": record.agent_id,
                        "category": record.category or "",
                        "priority": record.priority,
                    },
                )
                for record, vector in zip(batch, vectors, strict=True)
            ]
        )
        indexed += len(batch)
    return indexed


async def _collect_stats(
    factory: async_sessionmaker[AsyncSession],
    *,
    indexed: int,
    skipped: bool,
    elapsed: float,
) -> SeedStats:
    async with factory() as session:

        async def count(model: type) -> int:
            return (await session.scalar(select(func.count()).select_from(model))) or 0

        return SeedStats(
            agents=await count(Agent),
            contexts=await count(ContextRecord),
            tasks=await count(Task),
            events=await count(Event),
            subscriptions=await count(EventSubscription),
            audit=await count(AuditLog),
            indexed=indexed,
            skipped=skipped,
            elapsed=elapsed,
        )


async def seed(
    contexts: int = DEFAULT_CONTEXTS,
    *,
    reset: bool = False,
    index_vectors: bool | None = None,
    rng_seed: int = RNG_SEED,
    lang: str = "ru",
) -> SeedStats:
    """Наполняет БД демо-данными и возвращает фактические объёмы.

    ``index_vectors=None`` — решить по настройке: in-memory индекс всё равно
    собирается при старте API из БД, а для ChromaDB запись обязательна.
    ``lang="en"`` — английский набор текстов (агенты, контексты, задачи, события).
    """

    started = time.perf_counter()
    await init_db()
    factory = get_session_factory()

    existing = await _existing_demo_agents(factory)
    if existing and not reset:
        if len(existing) == len(AGENTS):
            return await _collect_stats(
                factory,
                indexed=0,
                skipped=True,
                elapsed=time.perf_counter() - started,
            )
        names = ", ".join(sorted(existing))
        raise RuntimeError(
            f"В БД уже есть часть демо-агентов ({names}). "
            "Запустите с --reset, чтобы пересоздать набор."
        )

    if reset:
        await reset_data()

    en = lang == "en"
    agent_specs = AGENTS_EN if en else AGENTS
    hero_specs = HERO_CONTEXTS_EN if en else HERO_CONTEXTS
    task_specs = TASK_SPECS_EN if en else TASK_SPECS
    event_specs = EVENT_SPECS_EN if en else EVENT_SPECS

    rng = random.Random(rng_seed)
    now = utcnow()

    async with factory() as session:
        agents = await _seed_agents(session, agent_specs)
        principals = await _principals(session, agents)
        hero_contexts = await _seed_hero_contexts(session, agents, principals, hero_specs)
        records = await _seed_contexts(session, agents, principals, contexts, rng, now, lang=lang)
        tasks = await _seed_tasks(session, agents, principals, task_specs)
        events = await _seed_events(session, agents, principals, event_specs)
        await _apply_incident_timeline(session, hero_contexts, tasks, events)

    if index_vectors is None:
        index_vectors = get_settings().vector_store == "chroma"
    indexed = await _index_contexts(records) if index_vectors else 0

    return await _collect_stats(
        factory,
        indexed=indexed,
        skipped=False,
        elapsed=time.perf_counter() - started,
    )


def run() -> None:
    """Точка входа ``agentmyco-seed`` для контейнера.

    В образе нет ``scripts/`` (исключён в ``.dockerignore``), поэтому наполнить
    демо-БД можно командой ``docker compose exec api agentmyco-seed``.
    Подробный отчёт с объёмами — у хостового ``scripts/seed.py``.
    """

    stats = asyncio.run(seed())
    if stats.skipped:
        print("Демо-данные уже есть — наполнение пропущено.")
        return
    print(
        f"Демо-данные загружены за {stats.elapsed:.1f} с: "
        f"агентов={stats.agents}, контекст={stats.contexts}, задач={stats.tasks}, "
        f"событий={stats.events}, audit={stats.audit}"
    )
    if get_settings().vector_store == "memory":
        # Наполнение шло в отдельном процессе: у работающего API индекс пуст.
        print("In-memory индекс соберётся при рестарте API: docker compose restart api")
