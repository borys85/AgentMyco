"""Юнит-тесты ядра: ключи агентов, хеш-ембединги, скоринг роутера."""

from __future__ import annotations

import pytest

from agentmyco.core.exceptions import Unauthorized
from agentmyco.core.security import hash_secret, issue_credentials, parse_api_key
from agentmyco.models import Agent
from agentmyco.services.router_service import score_agent, select_agents


def _agent(agent_id: str, capabilities: list[str], load: float = 0.0) -> Agent:
    return Agent(
        id=agent_id,
        name=agent_id,
        capabilities=capabilities,
        api_key_hash="x",
        current_load=load,
        is_active=True,
    )


class TestApiKeys:
    def test_roundtrip_preserves_agent_id(self) -> None:
        # agent_id содержит подчёркивание — ключ обязан разбираться однозначно.
        api_key, digest = issue_credentials("agt_abc123")
        assert api_key.startswith("am_agt_abc123_")
        assert parse_api_key(api_key) == ("agt_abc123", api_key.rsplit("_", 1)[1])
        assert digest == hash_secret(api_key.rsplit("_", 1)[1])

    def test_hash_is_not_reversible_from_key(self) -> None:
        _, digest = issue_credentials("agt_abc123")
        assert len(digest) == 64
        assert "am_" not in digest

    def test_malformed_key_rejected(self) -> None:
        with pytest.raises(Unauthorized):
            parse_api_key("garbage")


class TestEmbeddings:
    def test_similar_texts_are_closer_than_unrelated(self) -> None:
        from agentmyco.vectorstore import cosine_distance, embed

        query = embed("клиенты жалуются на задержку доставки")
        related = embed("задержка доставки: клиенты недовольны сроками")
        unrelated = embed("кластер kubernetes завершил плановое обновление")
        assert cosine_distance(query, related) < cosine_distance(query, unrelated)

    def test_embedding_is_normalized_and_deterministic(self) -> None:
        from agentmyco.vectorstore import embed

        first = embed("тестовый текст")
        second = embed("тестовый текст")
        assert first == second
        assert abs(sum(value * value for value in first) - 1.0) < 1e-9

    def test_empty_text_does_not_break(self) -> None:
        from agentmyco.vectorstore import embed

        assert len(embed("")) == 256


class TestRouterScoring:
    def test_full_coverage_scores_higher_than_partial(self) -> None:
        full = _agent("a_full", ["data_analysis", "delivery_tracking"])
        partial = _agent("a_partial", ["data_analysis"])
        required = ["data_analysis", "delivery_tracking"]
        assert score_agent(full, set(required)) > score_agent(partial, set(required))

    def test_lower_load_wins_on_equal_coverage(self) -> None:
        busy = _agent("a_busy", ["data_analysis"], load=0.9)
        free = _agent("a_free", ["data_analysis"], load=0.1)
        assert score_agent(free, {"data_analysis"}) > score_agent(busy, {"data_analysis"})


class TestSelectAgents:
    def test_single_agent_covering_all_is_preferred(self) -> None:
        solo = _agent("a_solo", ["data_analysis", "delivery_tracking"])
        helper = _agent("a_helper", ["data_analysis"])
        selected = select_agents([helper, solo], ["data_analysis", "delivery_tracking"])
        assert [agent.id for agent, _, _ in selected] == ["a_solo"]

    def test_two_agents_combined_when_nobody_covers_all(self) -> None:
        first = _agent("a_first", ["data_analysis"])
        second = _agent("a_second", ["delivery_tracking"])
        selected = select_agents([first, second], ["data_analysis", "delivery_tracking"])
        assert {agent.id for agent, _, _ in selected} == {"a_first", "a_second"}

    def test_no_cover_returns_empty(self) -> None:
        selected = select_agents(
            [_agent("a_one", ["data_analysis"])], ["data_analysis", "kubernetes"]
        )
        assert selected == []

    def test_inactive_agents_are_ignored(self) -> None:
        inactive = _agent("a_off", ["data_analysis"])
        inactive.is_active = False
        assert select_agents([inactive], ["data_analysis"]) == []

    def test_selection_is_deterministic(self) -> None:
        pool = [_agent("a_one", ["x"]), _agent("a_two", ["x"]), _agent("a_three", ["x", "y"])]
        required = ["x", "y"]
        first = [agent.id for agent, _, _ in select_agents(pool, required)]
        second = [agent.id for agent, _, _ in select_agents(list(reversed(pool)), required)]
        assert first == second
