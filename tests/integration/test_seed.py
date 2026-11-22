"""Демо-наполнение: объёмы, целостность, идемпотентность и детерминизм."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from agentmyco.models import Agent, AuditLog, ContextRecord, Event, PermissionGrant, Task
from agentmyco.seed import (
    AGENTS,
    EVENT_MINUTES,
    HERO_CONTEXT_MINUTES,
    HERO_CONTEXTS,
    INCIDENT_ID,
    TASK_SPECS,
    incident_time,
    seed,
)

WINDOW = (incident_time(0), incident_time(25))


async def test_seed_fills_all_entities() -> None:
    stats = await seed(contexts=40, rng_seed=5)

    assert not stats.skipped
    assert stats.agents == len(AGENTS)
    assert stats.contexts == 40 + len(HERO_CONTEXTS)
    assert stats.tasks == len(TASK_SPECS)
    assert stats.events == 6
    assert stats.subscriptions == 4
    assert stats.audit > 0


async def test_second_run_is_skipped() -> None:
    await seed(contexts=20, rng_seed=1)
    stats = await seed(contexts=20, rng_seed=1)

    assert stats.skipped
    assert stats.agents == len(AGENTS)
    assert stats.contexts == 20 + len(HERO_CONTEXTS)


async def test_reset_recreates_without_duplicates() -> None:
    await seed(contexts=25, rng_seed=2)
    stats = await seed(contexts=25, reset=True, rng_seed=2)

    assert not stats.skipped
    assert stats.contexts == 25 + len(HERO_CONTEXTS)
    assert stats.agents == len(AGENTS)


async def test_every_context_has_existing_owner_and_access(session) -> None:
    await seed(contexts=30, rng_seed=3)

    agent_ids = set(await session.scalars(select(Agent.id)))
    records = (await session.scalars(select(ContextRecord))).all()

    assert records
    for record in records:
        assert record.agent_id in agent_ids
        # Владелец всегда в access_control: иначе запись не прочитает даже он.
        assert record.agent_id in record.access_control


async def test_access_control_and_ttl_are_mixed(session) -> None:
    await seed(contexts=80, rng_seed=6)

    records = (await session.scalars(select(ContextRecord))).all()
    controls = {item for record in records for item in record.access_control}

    assert "*" in controls
    assert "role:manager" in controls
    assert any(record.expires_at is not None for record in records)


async def test_permissions_follow_roles(session) -> None:
    await seed(contexts=0, rng_seed=4)

    grants = (await session.scalars(select(PermissionGrant))).all()
    granted = {grant.permission for grant in grants}

    assert len(grants) >= 8 * len(AGENTS)
    assert {"context:publish", "context:read", "tasks:result"} <= granted


async def test_tasks_cover_every_status_and_are_routed(session) -> None:
    await seed(contexts=0, rng_seed=4)

    tasks = (await session.scalars(select(Task))).all()
    statuses = {task.status for task in tasks}

    assert statuses == {"pending", "routed", "in_progress", "completed", "failed"}
    routed = [task for task in tasks if task.status != "pending"]
    assert all(task.assignees for task in routed)
    assert all(task.match_score and task.match_score > 0 for task in routed)


async def test_generator_is_deterministic(session) -> None:
    await seed(contexts=25, rng_seed=9)
    first = sorted(await session.scalars(select(ContextRecord.content)))
    # Закрываем читающую транзакцию: иначе SQLite заблокирует DELETE при reset.
    await session.rollback()

    await seed(contexts=25, reset=True, rng_seed=9)
    second = sorted(await session.scalars(select(ContextRecord.content)))

    assert first == second


# --- Экран «Инцидент TechStore»: времена сюжета лежат в окне 10:00 → 10:25 ---


async def test_incident_events_form_ordered_timeline(session) -> None:
    await seed(contexts=10, rng_seed=11)

    events = list(await session.scalars(select(Event).order_by(Event.created_at)))
    assert len(events) == len(EVENT_MINUTES)
    # Открытие и решение — границы окна; порядок минут задан seed'ом.
    assert events[0].topic == "incident.opened"
    assert events[0].created_at == WINDOW[0]
    assert events[-1].topic == "incident.resolved"
    assert events[-1].created_at == WINDOW[1]
    assert all(WINDOW[0] <= event.created_at <= WINDOW[1] for event in events)
    for event in events:
        assert (event.payload or {}).get("incident") == INCIDENT_ID


async def test_hero_contexts_of_incident_are_in_window(session) -> None:
    await seed(contexts=10, rng_seed=12)

    # Hero-контексты с минутой (инцидентные) — привязываемся по content,
    # чтобы не зависеть от ORM-identity и случайных коллизий генератора.
    incident_contents = {
        content
        for content, minute in zip([h[1] for h in HERO_CONTEXTS], HERO_CONTEXT_MINUTES, strict=True)
        if minute is not None
    }
    records = {r.content: r for r in await session.scalars(select(ContextRecord))}
    for content in incident_contents:
        record = records[content]
        assert WINDOW[0] <= record.created_at <= WINDOW[1]
    # Фоновые hero-записи (минута None) остаются «на момент наполнения».
    background_minutes = [minute for minute in HERO_CONTEXT_MINUTES if minute is None]
    background = [r for r in records.values() if r.content not in incident_contents]
    assert len(background) >= len(background_minutes)


async def test_incident_tasks_are_in_window_and_ordered(session) -> None:
    await seed(contexts=10, rng_seed=13)

    tasks = list(await session.scalars(select(Task).where(Task.created_at >= WINDOW[0])))
    assert len(tasks) == len(TASK_SPECS)
    for task in tasks:
        assert task.created_at <= task.updated_at
    complaint = next(t for t in tasks if "всплеск жалоб" in t.description)
    assert complaint.created_at == incident_time(4)
    assert complaint.updated_at == incident_time(12)


async def test_incident_audit_window_is_populated(session) -> None:
    await seed(contexts=10, rng_seed=14)

    logs = list(
        await session.scalars(
            select(AuditLog).where(
                AuditLog.created_at >= WINDOW[0], AuditLog.created_at <= WINDOW[1]
            )
        )
    )
    # Сюжет даёт dense-хронику: события, задачи, контексты.
    assert len(logs) >= 25
    actions = {log.action for log in logs}
    expected = {"context.publish", "task.submit", "task.route", "task.result", "event.publish"}
    assert expected <= actions
    # Каждое событие инцидента имеет audit-запись в окне.
    published = [log for log in logs if log.action == "event.publish"]
    topics = {log.detail["topic"] for log in published}
    assert {"incident.opened", "incident.resolved"} <= topics


async def test_audit_task_result_time_matches_task_completion(session) -> None:
    await seed(contexts=10, rng_seed=15)

    tasks = {task.id: task for task in await session.scalars(select(Task))}
    results = list(
        await session.scalars(
            select(AuditLog).where(
                AuditLog.action == "task.result", AuditLog.created_at >= WINDOW[0]
            )
        )
    )
    assert results
    for entry in results:
        task = tasks[entry.resource_id]
        assert entry.created_at == task.updated_at


def test_incident_time_helper_is_monotonic() -> None:
    stamps = [incident_time(minute) for minute in range(26)]
    assert stamps == sorted(stamps)
    assert stamps[0] == datetime(2026, 11, 18, 10, 0)
    assert stamps[25] == datetime(2026, 11, 18, 10, 25)
