"""Юнит-тесты LLM-клиента.

Главная проверка — приёмка из ТЗ: контур обязан работать при выключенном Ollama.
Поэтому здесь нет ни одного теста, которому нужен запущенный сервер: сетевой слой
подменяется ``httpx.MockTransport``, а недоступность модели моделируется ошибкой
транспорта.
"""

from __future__ import annotations

import json
import time

import httpx
import pytest

from agentmyco.ai.llm_client import (
    DEFAULT_MODEL,
    SUPPORTED_BACKENDS,
    LLMClient,
    LLMResponse,
    MockLLMClient,
    OllamaLLMClient,
    build_llm_client,
    get_llm_client,
    heuristic_completion,
    set_llm_client,
)
from agentmyco.ai.prompts import parse_plan
from agentmyco.core.exceptions import LLMUnavailableError


def ollama_client(handler, **kwargs):
    """Ollama-клиент с подменённым транспортом: запросы не уходят в сеть."""

    client = OllamaLLMClient(base_url="http://ollama.test", **kwargs)
    client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://ollama.test"
    )
    return client


def ok(text: str) -> httpx.Response:
    return httpx.Response(200, json={"response": text})


class TestMockLLMClient:
    async def test_answer_is_deterministic(self) -> None:
        client = MockLLMClient()
        first = await client.complete("Разбери инцидент: падает доставка")
        second = await client.complete("Разбери инцидент: падает доставка")
        assert first.text == second.text
        assert first.degraded is False
        assert first.source == "mock"

    async def test_answer_parses_as_plan(self) -> None:
        """Ответ заглушки обязан проходить схему плана — иначе демо нерабочее."""

        response = await MockLLMClient().complete("Разбери инцидент: доставка встала")
        plan = parse_plan(response.text)
        assert plan.root_cause
        assert plan.actions
        # Заглушка не выдумывает компетенции: их выбирает платформа.
        assert plan.required_capabilities == []

    async def test_responder_override(self) -> None:
        client = MockLLMClient(responder=lambda prompt: "CUSTOM")
        assert (await client.complete("любой")).text == "CUSTOM"

    async def test_latency_is_reported(self) -> None:
        client = MockLLMClient(latency_ms=40)
        started = time.perf_counter()
        response = await client.complete("тест")
        assert time.perf_counter() - started >= 0.03
        assert response.elapsed_ms >= 30

    async def test_aclose_is_noop(self) -> None:
        await MockLLMClient().aclose()

    def test_heuristic_truncates_hypotheses_to_evidence(self) -> None:
        without_evidence = json.loads(heuristic_completion("ЗАДАЧА\nИНЦИДЕНТ: доставка встала"))
        assert len(without_evidence["hypotheses"]) == 1


class TestOllamaClient:
    async def test_success_is_not_degraded(self) -> None:
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return ok('{"severity": "high", "root_cause": "хаб МСК-4", "confidence": 0.7}')

        response = await ollama_client(handler).complete("промпт", json_mode=True)
        assert response.degraded is False
        assert response.backend == "ollama"
        assert response.source == "ollama"
        assert seen[0]["format"] == "json"
        assert seen[0]["stream"] is False
        assert parse_plan(response.text).severity == "high"

    async def test_system_and_max_tokens_reach_server(self) -> None:
        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content))
            return ok("{}")

        await ollama_client(handler).complete("промпт", system="аналитик", max_tokens=111)
        assert seen[0]["system"] == "аналитик"
        assert seen[0]["options"]["num_predict"] == 111

    async def test_server_down_falls_back_to_mock(self) -> None:
        """Приёмка: выключенная Ollama не роняет вызов — ответ даёт заглушка."""

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        response = await ollama_client(handler).complete("Разбери инцидент: доставка встала")
        assert response.degraded is True
        assert "Ollama недоступна" in (response.error or "")
        assert response.source == "ollama+mock-fallback"
        # Текст пригоден для парсера: демо продолжает работать на фолбэке.
        assert parse_plan(response.text).root_cause

    async def test_timeout_is_not_retried(self) -> None:
        """Таймаут не повторяем: иначе худший случай удвоился бы."""

        attempts = []

        def handler(request: httpx.Request) -> httpx.Response:
            attempts.append(request)
            raise httpx.ReadTimeout("too slow", request=request)

        response = await ollama_client(handler, timeout=1.0).complete("промпт")
        assert response.degraded is True
        assert len(attempts) == 1
        assert "не ответила за 1.0 с" in (response.error or "")

    async def test_unknown_model_names_the_fix(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"error": "model not found"})

        response = await ollama_client(handler).complete("промпт")
        assert response.degraded is True
        assert "ollama pull" in (response.error or "")

    async def test_json_format_rejected_is_retried_once(self) -> None:
        """Старые версии Ollama не знают format=json — пробуем без него."""

        seen: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            seen.append(payload)
            if "format" in payload:
                return httpx.Response(400, text="unsupported format")
            return ok('{"severity": "low", "root_cause": "тест", "confidence": 0.4}')

        response = await ollama_client(handler).complete("промпт", json_mode=True)
        assert response.degraded is False
        assert len(seen) == 2
        assert "format" not in seen[1]

    async def test_server_error_falls_back(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="boom")

        response = await ollama_client(handler).complete("промпт")
        assert response.degraded is True
        assert "500" in (response.error or "")

    async def test_empty_response_field_falls_back(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"error": "no response field"})

        response = await ollama_client(handler).complete("промпт")
        assert response.degraded is True
        assert "response" in (response.error or "")

    async def test_aclose_closes_transport(self) -> None:
        client = ollama_client(lambda request: ok("{}"))
        inner = client._client
        await client.aclose()
        assert client._client is None
        assert inner.is_closed


class TestFactory:
    def test_mock_backend(self) -> None:
        assert build_llm_client("mock").backend == "mock"
        assert build_llm_client(" MOCK ").backend == "mock"

    def test_ollama_backend(self) -> None:
        client = build_llm_client("ollama", model="llama3:1b", timeout=7.0, max_tokens=64)
        assert isinstance(client, OllamaLLMClient)
        assert client.model_id == "llama3:1b"

    def test_unknown_backend_names_alternatives(self) -> None:
        with pytest.raises(LLMUnavailableError) as excinfo:
            build_llm_client("gpt")
        for backend in SUPPORTED_BACKENDS:
            assert backend in excinfo.value.message

    def test_default_model_is_documented(self) -> None:
        assert DEFAULT_MODEL == "qwen2.5-coder:7b"

    def test_clients_share_interface(self) -> None:
        assert issubclass(MockLLMClient, LLMClient)
        assert issubclass(OllamaLLMClient, LLMClient)


class TestSingleton:
    def test_get_returns_same_instance(self) -> None:
        set_llm_client(MockLLMClient(model_id="first"))
        assert get_llm_client() is get_llm_client()

    def test_set_none_rebuilds_from_settings(self) -> None:
        set_llm_client(MockLLMClient(model_id="custom"))
        set_llm_client(None)
        fresh = get_llm_client()
        assert isinstance(fresh, LLMClient)
        assert fresh.model_id != "custom"

    async def test_response_dataclass_source(self) -> None:
        resp = LLMResponse(text="x", backend="ollama", model="m")
        assert resp.source == "ollama"
        degraded = LLMResponse(text="x", backend="ollama", model="m", degraded=True)
        assert degraded.source == "ollama+mock-fallback"
