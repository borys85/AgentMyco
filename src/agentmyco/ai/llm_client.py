"""LLM-клиент: Ollama с таймаутом и обязательным mock-фолбэком.

Приёмка из ТЗ: тест обязан проходить при выключенном Ollama. Поэтому
``OllamaLLMClient.complete()`` не поднимает сетевую ошибку наверх, а возвращает
ответ ``MockLLMClient`` с флагом ``degraded``. Демо продолжает работать, но
вызывающий видит, что анализ делала не модель: факт подмены пишется в лог и в
``LLMResponse.error``. Молча выдать заглушку за результат LLM означало бы
соврать про качество анализа.

Клиент синхронно-асинхронный: ``complete()`` — coroutine, поэтому вызов из
FastAPI не блокирует event loop, в отличие от эмбеддеров, которым нужен поток.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("agentmyco.ai.llm")

DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_MODEL = "qwen2.5-coder:7b"
DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_TOKENS = 900

SUPPORTED_BACKENDS = ("mock", "ollama")


@dataclass(slots=True)
class LLMResponse:
    """Ответ модели и прозрачная метрика того, кто его сгенерировал."""

    text: str
    backend: str
    model: str
    degraded: bool = False
    error: str | None = None
    elapsed_ms: int = 0

    @property
    def source(self) -> str:
        """Откуда взялся текст: модель или подстраховка."""

        return f"{self.backend}+mock-fallback" if self.degraded else self.backend


class LLMClient(ABC):
    """Интерфейс генерации. Реализации переключаются настройкой ``LLM_BACKEND``."""

    backend: str = "abstract"

    def __init__(self, model_id: str = "") -> None:
        self.model_id = model_id

    @abstractmethod
    async def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Генерирует ответ на промпт. Реализации не должны бросать сетевые ошибки."""

    @abstractmethod
    async def aclose(self) -> None:
        """Освобождает соединение (для HTTP-клиентов)."""

    def describe(self) -> str:
        return f"{self.backend}:{self.model_id}"


def heuristic_completion(prompt: str, lang: str = "ru") -> str:
    """Ответ заглушки: JSON плана, собранный из текста запроса без модели.

    Формат промпта владеет ``prompts`` — он же описывает схему ответа, поэтому
    разбор секций берётся оттуда (ленивый импорт, чтобы не зациклить модули).

    План отдаётся без ``required_capabilities``: выбирать компетенции обязана
    платформа, а не заглушка. ``prompts.plan_incident`` достраивает их по
    авторам найденных контекстов, поэтому офлайн-демо получает маршрутизируемую
    задачу, но не выдуманные моделью компетенции.

    ``lang`` (``ru``/``en``) задаёт язык гипотез и шагов: заглушка отвечает на
    языке прогона, чтобы английский дубль не содержал русских слов.
    """

    from agentmyco.ai.prompts import first_sentence, parse_prompt_sections

    sections = parse_prompt_sections(prompt)
    severity = "critical" if sections.priority in {"critical", "high"} else "medium"
    count = max(1, min(3, sections.evidence_count or 1))
    if lang == "en":
        hypotheses = [
            "Degradation of the bottleneck most frequently mentioned in the reports",
            "Configuration change or release coinciding in time with the report surge",
            "External factor (supplier, infrastructure) affecting the whole region",
        ][:count]
        actions = [
            {"title": "Collect metrics and logs for the bottleneck", "capability": None},
            {"title": "Temporarily redistribute the load", "capability": None},
            {"title": "Test the hypothesis on a control group", "capability": None},
        ]
    else:
        hypotheses = [
            "Деградация узкого места, которое чаще всего упоминается в обращениях",
            "Изменение конфигурации или релиз, совпавшие по времени с ростом обращений",
            "Внешний фактор (поставщик, инфраструктура), затрагивающий весь регион",
        ][:count]
        actions = [
            {"title": "Собрать метрики и логи по узкому месту", "capability": None},
            {"title": "Временно перераспределить нагрузку", "capability": None},
            {"title": "Проверить гипотезу на контрольной группе", "capability": None},
        ]

    payload = {
        "severity": severity,
        "root_cause": first_sentence(sections.incident, lang=lang),
        "hypotheses": hypotheses,
        "actions": actions,
        "required_capabilities": [],
        "confidence": 0.3,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


class MockLLMClient(LLMClient):
    """Детерминированная заглушка: офлайн-демо, CI и тесты.

    Один и тот же запрос всегда даёт один и тот же ответ, поэтому сценарий
    воспроизводим. Через ``responder`` подменяют поведение в тестах.
    """

    backend = "mock"

    def __init__(
        self,
        model_id: str = "mock-deterministic",
        *,
        responder: Callable[[str], str] | None = None,
        latency_ms: int = 0,
        lang: str = "ru",
    ) -> None:
        super().__init__(model_id)
        self._responder = responder
        self._latency_ms = latency_ms
        self._lang = lang

    async def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        started = time.perf_counter()
        if self._latency_ms:
            await asyncio.sleep(self._latency_ms / 1000)
        text = (
            self._responder(prompt)
            if self._responder
            else heuristic_completion(prompt, lang=self._lang)
        )
        return LLMResponse(
            text=text,
            backend=self.backend,
            model=self.model_id,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )

    async def aclose(self) -> None:
        """Заглушке нечего освобождать."""


class _FormatRejected(Exception):
    """Модель не приняла ``format=json`` — пробуем тот же запрос без него."""


class OllamaLLMClient(LLMClient):
    """Локальная Ollama: данные не покидают контур, ответ ждёт под таймаутом.

    Единственный исключительный случай для повторной попытки — отказ сервера от
    ``format=json`` (это 4xx, приходит мгновенно). Таймаут и отказ соединения не
    повторяются: иначе худший случай удвоился бы, а демо обязано оставаться
    быстрым.
    """

    backend = "ollama"

    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_URL,
        model_id: str = DEFAULT_MODEL,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        fallback: LLMClient | None = None,
        lang: str = "ru",
    ) -> None:
        super().__init__(model_id)
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_tokens = max_tokens
        self._lang = lang
        self._fallback = fallback or MockLLMClient(model_id=f"mock-fallback({model_id})", lang=lang)
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            # Генерация дольше установки соединения: connect отсекаем раньше.
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=httpx.Timeout(self._timeout, connect=min(10.0, self._timeout)),
            )
        return self._client

    async def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        started = time.perf_counter()
        limit = max_tokens or self._max_tokens
        try:
            text = await self._generate(
                prompt, system=system, max_tokens=limit, json_mode=json_mode
            )
        except _FormatRejected as error:
            logger.warning("Ollama отвергла format=json (%s) — повторяю без формата", error)
            try:
                text = await self._generate(
                    prompt, system=system, max_tokens=limit, json_mode=False
                )
            except Exception as retry_error:  # noqa: BLE001
                return await self._degraded(prompt, retry_error, started, system=system)
        except Exception as error:  # noqa: BLE001 — фолбэк обязан поглотить любой сбой
            return await self._degraded(prompt, error, started, system=system)

        return LLMResponse(
            text=text,
            backend=self.backend,
            model=self.model_id,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
        )

    async def _degraded(
        self, prompt: str, error: Exception, started: float, *, system: str | None
    ) -> LLMResponse:
        reason = f"{type(error).__name__}: {str(error)[:200]}"
        if self._lang == "en":
            logger.warning(
                "Ollama did not respond (%s) — answering with deterministic stub", reason
            )
        else:
            logger.warning("Ollama не ответила (%s) — отвечаю детерминированной заглушкой", reason)
        response = await self._fallback.complete(prompt, system=system)
        # backend — кого спрашивали (иначе ``source`` не отличить подмену от
        # честного mock-запроса); model остаётся ``mock-fallback(...)`` — кто ответил.
        response.backend = self.backend
        response.degraded = True
        response.error = reason
        response.elapsed_ms = int((time.perf_counter() - started) * 1000)
        return response

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        await self._fallback.aclose()

    async def _generate(
        self, prompt: str, *, system: str | None, max_tokens: int, json_mode: bool
    ) -> str:
        import httpx

        payload: dict[str, Any] = {
            "model": self.model_id,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.2, "num_predict": max_tokens},
        }
        if system:
            payload["system"] = system
        if json_mode:
            payload["format"] = "json"

        client = self._get_client()
        en = self._lang == "en"
        try:
            response = await client.post("/api/generate", json=payload)
        except httpx.TimeoutException as error:
            raise _llm_error(
                f"Ollama {self._base_url} did not respond within {self._timeout}s — "
                "increase LLM_TIMEOUT or use LLM_BACKEND=mock"
                if en
                else f"Ollama {self._base_url} не ответила за {self._timeout} с — "
                "увеличьте LLM_TIMEOUT или используйте LLM_BACKEND=mock"
            ) from error
        except httpx.HTTPError as error:
            raise _llm_error(
                f"Ollama is unavailable at {self._base_url}: check ollama serve "
                "or set LLM_BACKEND=mock"
                if en
                else f"Ollama недоступна по адресу {self._base_url}: проверьте ollama serve "
                "или поставьте LLM_BACKEND=mock"
            ) from error

        if response.status_code in (400, 422) and payload.get("format") == "json":
            raise _FormatRejected(response.text[:200])
        if response.status_code == 404:
            raise _llm_error(
                f"Ollama does not know model {self.model_id!r}: ollama pull {self.model_id}"
                if en
                else f"Ollama не знает модель {self.model_id!r}: ollama pull {self.model_id}"
            )
        if response.status_code >= 400:
            raise _llm_error(
                f"Ollama rejected the request ({response.status_code}): " f"{response.text[:200]}"
                if en
                else f"Ollama отклонила запрос ({response.status_code}): " f"{response.text[:200]}"
            )

        try:
            body = response.json()
        except (ValueError, json.JSONDecodeError) as error:
            raise _llm_error(
                "Ollama returned non-JSON" if en else "Ollama вернула не JSON"
            ) from error

        text = body.get("response")
        if not isinstance(text, str) or not text.strip():
            raise _llm_error(
                f"Ollama response has no 'response' field: {str(body)[:200]}"
                if en
                else f"В ответе Ollama нет поля 'response': {str(body)[:200]}"
            )
        return text


def _llm_error(message: str) -> Exception:
    """Служебная ошибка клиента: наружу она не уходит — её глотает фолбэк."""

    from agentmyco.core.exceptions import LLMUnavailableError

    return LLMUnavailableError(message)


def build_llm_client(
    backend: str = "mock",
    *,
    model: str | None = None,
    base_url: str = DEFAULT_OLLAMA_URL,
    ollama_model: str = DEFAULT_MODEL,
    timeout: float = DEFAULT_TIMEOUT,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    fallback: LLMClient | None = None,
    lang: str = "ru",
) -> LLMClient:
    """Создаёт клиент по имени бэкенда; тяжёлые зависимости не импортируются."""

    normalized = backend.strip().lower()
    if normalized == "mock":
        return MockLLMClient(model_id=model or "mock-deterministic", lang=lang)
    if normalized == "ollama":
        return OllamaLLMClient(
            base_url=base_url,
            model_id=model or ollama_model,
            timeout=timeout,
            max_tokens=max_tokens,
            fallback=fallback,
            lang=lang,
        )
    from agentmyco.core.exceptions import LLMUnavailableError

    raise LLMUnavailableError(
        f"Неизвестный LLM_BACKEND {backend!r}. Доступны: {', '.join(SUPPORTED_BACKENDS)}"
    )


_client: LLMClient | None = None


def get_llm_client() -> LLMClient:
    """LLM-клиент из настроек (singleton на процесс)."""

    global _client
    if _client is None:
        from agentmyco.config import get_settings

        settings = get_settings()
        _client = build_llm_client(
            settings.llm_backend,
            model=settings.llm_model,
            base_url=settings.ollama_base_url,
            ollama_model=DEFAULT_MODEL,
            timeout=settings.llm_timeout,
            max_tokens=settings.llm_max_tokens,
        )
        logger.info("LLM-клиент: %s", _client.describe())
    return _client


def set_llm_client(client: LLMClient | None) -> None:
    """Инжекция клиента (тесты, сценарии)."""

    global _client
    _client = client
