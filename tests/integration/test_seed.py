"""Демо-наполнение: объёмы, целостность, идемпотентность и детерминизм."""

from __future__ import annotations

from sqlalchemy import select

from agentmyco.models import Agent, ContextRecord, PermissionGrant, Task
from agentmyco.seed import AGENTS, HERO_CONTEXTS, TASK_SPECS, seed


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
