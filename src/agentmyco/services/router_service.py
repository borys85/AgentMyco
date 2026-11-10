"""Task Router: подбор агентов под требуемые возможности.

Алгоритм: жадное покрытие (greedy set cover). Задача может требоваться к
нескольким компетенциям одновременно, которых нет у одного агента, поэтому
роутер собирает минимальный набор агентов, покрывающий все требования, и
ранжирует его по совокупности покрытия и текущей загрузки.
"""

from __future__ import annotations

from agentmyco.models import Agent
from agentmyco.schemas import AgentSummary

COVERAGE_WEIGHT = 0.7
LOAD_WEIGHT = 0.3


def summarize(agent: Agent) -> AgentSummary:
    return AgentSummary(
        id=agent.id,
        name=agent.name,
        capabilities=list(agent.capabilities),
        current_load=agent.current_load,
    )


def score_agent(agent: Agent, required: set[str]) -> float:
    """Оценка пригодности: 70% — покрытие требований, 30% — свободная загрузка."""

    owned = {cap.lower() for cap in agent.capabilities}
    coverage = len(required & owned) / len(required) if required else 0.0
    load_score = max(0.0, min(1.0, 1.0 - agent.current_load))
    return round(coverage * COVERAGE_WEIGHT + load_score * LOAD_WEIGHT, 4)


def select_agents(agents: list[Agent], required: list[str]) -> list[tuple[Agent, list[str], float]]:
    """Возвращает ``[(агент, покрытые_возможности, оценка), ...]``.

    Пустой список означает, что требования покрыть нечем. Каждый следующий агент
    добавляется только если он приносит возможности, ещё не покрытые предыдущими.
    """

    remaining = {cap.lower() for cap in required}
    if not remaining:
        return []

    selected: list[tuple[Agent, list[str], float]] = []
    pool = [agent for agent in agents if agent.is_active]

    while remaining:
        # Сперва — максимум новых возможностей, затем наименьшая загрузка,
        # затем id, чтобы выбор оставался детерминированным.
        ranked = sorted(
            (
                (agent, covered, score_agent(agent, remaining))
                for agent in pool
                if (covered := remaining & {cap.lower() for cap in agent.capabilities})
            ),
            key=lambda item: (-len(item[1]), -item[2], item[0].id),
        )
        if not ranked:
            break
        agent, covered, agent_score = ranked[0]
        selected.append((agent, sorted(covered), agent_score))
        pool.remove(agent)
        remaining -= covered

    if remaining:
        return []
    return selected
