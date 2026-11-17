"""Юнит-тесты схемы плана: tolerant-парсинг ответа модели и grounding.

Модель отвечает не идеальным JSON, поэтому проверяется «грязный» ввод: markdown,
проза вокруг объекта, алиасы полей, строки вместо списков, confidence в процентах.
"""

from __future__ import annotations

import json

import pytest

from agentmyco.ai.llm_client import MockLLMClient
from agentmyco.ai.prompts import (
    IncidentPlan,
    extract_json,
    fallback_plan,
    ground_capabilities,
    ground_plan,
    incident_analysis_prompt,
    parse_plan,
    parse_prompt_sections,
    plan_incident,
)
from agentmyco.core.exceptions import LLMResponseError


class TestExtractJson:
    def test_plain_object(self) -> None:
        assert extract_json('{"severity": "low"}') == {"severity": "low"}

    def test_markdown_fence(self) -> None:
        raw = '```json\n{"severity": "low"}\n```'
        assert extract_json(raw) == {"severity": "low"}

    def test_prose_around_object(self) -> None:
        raw = 'Думаю, так: {"severity": "high"} Если что — уточни.'
        assert extract_json(raw) == {"severity": "high"}

    def test_nested_braces(self) -> None:
        raw = '{"actions": [{"title": "a"}, {"title": "b"}], "severity": "low"}'
        assert extract_json(raw)["actions"] == [{"title": "a"}, {"title": "b"}]

    def test_braces_inside_strings(self) -> None:
        raw = '{"root_cause": "баланс {не сломан}", "severity": "low"}'
        assert extract_json(raw)["root_cause"] == "баланс {не сломан}"

    def test_takes_first_object_only(self) -> None:
        raw = '{"severity": "low"} и ещё {"severity": "critical"}'
        assert extract_json(raw) == {"severity": "low"}

    def test_list_of_objects(self) -> None:
        raw = '[{"severity": "high"}]'
        assert extract_json(raw) == {"severity": "high"}

    def test_empty_raises(self) -> None:
        with pytest.raises(LLMResponseError, match="пустой"):
            extract_json("   ")

    def test_no_object_raises(self) -> None:
        with pytest.raises(LLMResponseError, match="нет JSON"):
            extract_json("плана нет, извините")

    def test_unbalanced_raises(self) -> None:
        with pytest.raises(LLMResponseError, match="незакрытая"):
            extract_json('{"severity": "high"')

    def test_broken_json_raises(self) -> None:
        with pytest.raises(LLMResponseError, match="не разбирается"):
            extract_json('{"severity": high}')


class TestPlanParsing:
    def test_full_object(self) -> None:
        plan = parse_plan(
            '{"severity": "critical", "root_cause": "хаб МСК-4 перегружен", '
            '"hypotheses": ["рост заказов"], "actions": [{"title": "перебросить 40%"}], '
            '"required_capabilities": ["logistics_optimization"], "confidence": 0.8}'
        )
        assert plan.severity == "critical"
        assert plan.root_cause == "хаб МСК-4 перегружен"
        assert plan.actions[0].title == "перебросить 40%"
        assert plan.task_priority == "critical"

    def test_alias_fields(self) -> None:
        plan = parse_plan(
            '{"priority": "Высокий", "summary": "нет мощности", "steps": ["проверить хаб"], '
            '"skills": ["Data_Analysis"]}'
        )
        assert plan.severity == "high"
        assert plan.root_cause == "нет мощности"
        assert plan.actions[0].title == "проверить хаб"
        assert plan.required_capabilities == ["data_analysis"]

    def test_severity_normalized_from_prose(self) -> None:
        assert parse_plan('{"severity": "CRITICAL!"}').severity == "critical"
        assert parse_plan('{"severity": "blocker"}').severity == "critical"
        assert parse_plan('{"severity": "средняя"}').severity == "medium"
        assert parse_plan('{"severity": "какая-то"}').severity == "medium"

    def test_confidence_scaled(self) -> None:
        assert parse_plan('{"confidence": 85}').confidence == 0.85
        assert parse_plan('{"confidence": 1500}').confidence == 1.0
        assert parse_plan('{"confidence": -3}').confidence == 0.0
        assert parse_plan('{"confidence": "0.4"}').confidence == 0.4
        assert parse_plan('{"confidence": "много"}').confidence == 0.5

    def test_limits_applied(self) -> None:
        raw = json.dumps(
            {
                "hypotheses": ["гипотеза"] * 9,
                "actions": [{"title": "шаг"}] * 9,
                "required_capabilities": [f"cap{i}" for i in range(9)],
            }
        )
        plan = parse_plan(raw)
        assert len(plan.hypotheses) == 5
        assert len(plan.actions) == 6
        assert len(plan.required_capabilities) == 4

    def test_capabilities_deduplicated(self) -> None:
        plan = parse_plan('{"required_capabilities": ["a", "A", "a", "b", "c", "d", "e"]}')
        assert plan.required_capabilities == ["a", "b", "c", "d"]

    def test_string_action_becomes_object(self) -> None:
        plan = parse_plan('{"actions": ["собрать метрики", {"title": "масштабировать"}]}')
        assert [action.title for action in plan.actions] == ["собрать метрики", "масштабировать"]

    def test_empty_title_action_rejected(self) -> None:
        with pytest.raises(LLMResponseError):
            parse_plan('{"actions": [{"title": "   "}]}')


class TestPromptSections:
    def test_incident_block_protects_text(self) -> None:
        """Текст «КРИТИЧЕСКИЙ ИНЦИДЕНТ:» внутри блока не считается секцией."""

        prompt = incident_analysis_prompt(
            incident="КРИТИЧЕСКИЙ ИНЦИДЕНТ: доставка легла",
            priority="critical",
            available_capabilities=["data_analysis"],
        )
        sections = parse_prompt_sections(prompt)
        assert sections.incident == "КРИТИЧЕСКИЙ ИНЦИДЕНТ: доставка легла"
        assert sections.priority == "critical"
        assert sections.capabilities == ("data_analysis",)

    def test_evidence_count(self) -> None:
        prompt = incident_analysis_prompt(
            incident="упало",
            evidence=[{"context_id": "c1", "content": "раз"}] * 2,
        )
        assert parse_prompt_sections(prompt).evidence_count == 2

    def test_missing_evidence_placeholder(self) -> None:
        prompt = incident_analysis_prompt(incident="упало")
        assert "улик не найдено" in prompt
        assert parse_prompt_sections(prompt).evidence_count == 0


class TestGrounding:
    def test_keeps_only_registered_capabilities(self) -> None:
        plan = IncidentPlan(required_capabilities=["data_analysis", "kubernetes"])
        grounded = ground_plan(plan, [], ["data_analysis", "reporting"])
        assert grounded.required_capabilities == ["data_analysis"]
        assert grounded.grounded_by == "llm"

    def test_case_insensitive_match(self) -> None:
        plan = IncidentPlan(required_capabilities=["Data_Analysis"])
        grounded = ground_plan(plan, [], ["data_analysis"])
        assert grounded.required_capabilities == ["data_analysis"]

    def test_invented_capabilities_fall_back_to_authors(self) -> None:
        plan = IncidentPlan(required_capabilities=["quantum_teleportation"])
        evidence = [
            {"author_capabilities": ["data_analysis", "reporting"]},
            {"author_capabilities": ["logistics_optimization"]},
        ]
        grounded = ground_plan(plan, evidence, ["data_analysis", "logistics_optimization"])
        assert grounded.grounded_by == "platform"
        assert grounded.required_capabilities[0] == "data_analysis"
        assert "несуществующие компетенции" in grounded.note

    def test_weights_decay_with_rank(self) -> None:
        evidence = [
            {"author_capabilities": ["first"]},
            {"author_capabilities": ["second"]},
            {"author_capabilities": ["second", "first"]},
        ]
        caps = ground_capabilities(evidence, ["first", "second", "other"])
        assert caps == ["first", "second"]

    def test_one_capability_per_author(self) -> None:
        """Длинный список прав одного агента не вытесняет остальные роли."""

        evidence = [
            {"author_capabilities": ["a1", "a2", "a3", "a4"]},
            {"author_capabilities": ["b1", "b2"]},
        ]
        caps = ground_capabilities(evidence, ["a1", "a2", "a3", "a4", "b1", "b2"])
        assert caps == ["a1", "b1"]

    def test_no_evidence_no_capabilities(self) -> None:
        assert ground_capabilities([], ["a"]) == []


class TestFallbackPlan:
    def test_severity_is_not_downgraded(self) -> None:
        low_priority = fallback_plan(incident="упало", priority="low", reason="нет модели")
        assert low_priority.severity == "high"

    def test_critical_priority_stays_critical(self) -> None:
        plan = fallback_plan(incident="упало", priority="critical", reason="нет модели")
        assert plan.severity == "critical"
        assert plan.task_priority == "critical"

    def test_root_cause_from_first_sentence(self) -> None:
        plan = fallback_plan(incident="Хаб встал. Клиенты жалуются.", reason="нет модели")
        assert plan.root_cause == "Хаб встал."

    def test_capabilities_from_evidence_authors(self) -> None:
        plan = fallback_plan(
            incident="упало",
            evidence=[{"author_capabilities": ["data_analysis"]}],
            available_capabilities=["data_analysis"],
            reason="нет модели",
        )
        assert plan.required_capabilities == ["data_analysis"]
        assert plan.grounded_by == "platform"

    def test_note_explains_reason(self) -> None:
        plan = fallback_plan(incident="упало", reason="модель молчит")
        assert "план собран без LLM: модель молчит" in plan.note


class TestPlanIncident:
    async def test_mock_plan_is_routable(self) -> None:
        """Офлайн-контур: без модели план всё равно содержит компетенции."""

        plan, response = await plan_incident(
            MockLLMClient(),
            incident="КРИТИЧЕСКИЙ ИНЦИДЕНТ: доставка легла",
            priority="critical",
            evidence=[{"author_capabilities": ["data_analysis"]}],
            available_capabilities=["data_analysis", "reporting"],
        )
        assert response.degraded is False
        assert plan.required_capabilities == ["data_analysis"]
        assert plan.grounded_by == "platform"

    async def test_garbage_answer_retries_then_falls_back(self) -> None:
        calls: list[str] = []

        def responder(prompt: str) -> str:
            calls.append(prompt)
            return "Я не смог, извините."

        plan, response = await plan_incident(
            MockLLMClient(responder=responder),
            incident="упало",
            priority="high",
            available_capabilities=["reporting"],
        )
        assert len(calls) == 2
        assert "ОШИБКА ПРЕДЫДУЩЕЙ ПОПЫТКИ" in calls[1]
        assert plan.grounded_by == "platform"
        assert "план собран без LLM" in plan.note
        assert response.backend == "mock"

    async def test_second_attempt_can_succeed(self) -> None:
        answers = iter(["не json", '{"severity": "high", "root_cause": "хаб"}'])

        plan, response = await plan_incident(
            MockLLMClient(responder=lambda prompt: next(answers)),
            incident="упало",
        )
        assert plan.root_cause == "хаб"
        assert plan.grounded_by == "llm"

    async def test_client_exception_does_not_propagate(self) -> None:
        class Broken(MockLLMClient):
            async def complete(self, *args, **kwargs):  # type: ignore[override]
                raise RuntimeError("модель упала")

        plan, response = await plan_incident(Broken(), incident="упало", priority="critical")
        assert plan.severity == "critical"
        assert plan.grounded_by == "platform"
        assert response.text == ""
