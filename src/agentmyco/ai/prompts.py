"""Промпты и схема ответа: «инцидент + улики → JSON-план».

Ответ модели проходит через ``IncidentPlan``. Невалидный ответ — не авария:
сначала одна переформулированная попытка, затем консервативный план силами
платформы. Ограничение ТЗ переживает падение LLM именно так.

Компетенции для маршрутизации модель выбирает только из списка зарегистриро-
ванных (секция «ВОЗМОЖНОСТИ»), а выдуманные отсекает ``ground_plan``: план,
который нельзя смаршрутизировать, бесполезен.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypeAlias

from pydantic import BaseModel, Field, field_validator, model_validator

from agentmyco.ai.llm_client import LLMClient, LLMResponse
from agentmyco.core.exceptions import LLMResponseError

logger = logging.getLogger("agentmyco.ai.prompts")

Severity: TypeAlias = Literal["low", "medium", "high", "critical"]
SEVERITY_LEVELS: tuple[str, ...] = ("low", "medium", "high", "critical")

# План -> поле priority задачи. "medium" в схеме задач нет, поэтому отображаем.
SEVERITY_TO_PRIORITY: dict[str, str] = {
    "low": "low",
    "medium": "normal",
    "high": "high",
    "critical": "critical",
}

MAX_HYPOTHESES = 5
MAX_ACTIONS = 6
MAX_CAPABILITIES = 4
# Сколько компетенций признаём за одного автора улик (см. ground_capabilities).
# Одна: иначе агент с самым длинным списком вытесняет остальные роли, и
# немаршрутизируемая «команда» сворачивается в одного исполнителя.
MAX_CAPS_PER_AUTHOR = 1

SYSTEM_ANALYST = (
    "Ты — старший SRE-аналитик платформы координации агентов. Отвечай строго одним "
    "JSON-объектом без markdown и без пояснений. Опирайся только на переданные улики: "
    "не выдумывай названия систем, цифры и факты."
)

# Английский системный промпт: для --lang en модель должна отвечать по-английски,
# иначе qwen отвечает на языке промпта, даже когда данные инцидента английские.
SYSTEM_ANALYST_EN = (
    "You are a senior SRE analyst of an agent coordination platform. Reply with a single "
    "JSON object only, no markdown and no explanations. Rely only on the given evidence: "
    "do not invent system names, numbers or facts. Write all text fields in English."
)

# Уточняющая приставка для повторной попытки: модель часто добавляет к JSON
# прозу, поэтому второй запрос запрещает всё, кроме объекта.
RETRY_SUFFIX = (
    "\n\nОШИБКА ПРЕДЫДУЩЕЙ ПОПЫТКИ: ответ не разобран как валидный JSON-объект "
    "по схеме. Верни ТОЛЬКО JSON-объект, без текста до и после.\n"
)

RETRY_SUFFIX_EN = (
    "\n\nPREVIOUS ATTEMPT FAILED: the reply was not parsed as a valid JSON object "
    "against the schema. Return ONLY the JSON object, no text before or after.\n"
)

# Секции промпта: "ЗАГОЛОВОК:\n<тело>" до следующего заголовка.
_SECTION_RE = re.compile(
    r"^(?P<header>[А-ЯЁA-Z][А-ЯЁA-Z ]*):\n(?P<body>.*?)(?=^[А-ЯЁA-Z][А-ЯЁA-Z ]*:|\Z)",
    re.MULTILINE | re.DOTALL,
)

# Текст инцидента экранируется блоком: он сам может начинаться с "КРИТИЧЕСКИЙ
# ИНЦИДЕНТ:", что иначе разобралось бы как заголовок секции.
_INCIDENT_BLOCK = re.compile(r"<incident>\n(?P<body>.*?)\n</incident>", re.DOTALL)

_FENCE_RE = re.compile(r"```(?:json)?\s*(?P<body>.*?)```", re.DOTALL | re.IGNORECASE)

_ALIASES: dict[str, str] = {
    "steps": "actions",
    "plan": "actions",
    "capabilities": "required_capabilities",
    "skills": "required_capabilities",
    "summary": "root_cause",
    "cause": "root_cause",
    "diagnosis": "root_cause",
    "problem": "root_cause",
    "priority": "severity",
    "level": "severity",
}


class PlanAction(BaseModel):
    """Один шаг реагирования."""

    title: str = Field(min_length=1, max_length=200)
    capability: str | None = None
    detail: str = Field(default="", max_length=300)

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("пустой шаг плана")
        return cleaned

    @field_validator("capability", mode="before")
    @classmethod
    def _clean_capability(cls, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip().lower()
        return text or None


class IncidentPlan(BaseModel):
    """Структурированный план реагирования на инцидент."""

    severity: Severity = "medium"
    root_cause: str = ""
    hypotheses: list[str] = Field(default_factory=list)
    actions: list[PlanAction] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    confidence: float = 0.5
    # Кто определил компетенции: модель или платформа по авторам улик.
    grounded_by: Literal["llm", "platform"] = "llm"
    note: str = ""

    @model_validator(mode="before")
    @classmethod
    def _accept_loose_shape(cls, data: Any) -> Any:
        """Приводит «почти JSON» модели к схеме: алиасы, строки вместо объектов."""

        if not isinstance(data, dict):
            raise ValueError("ожидался JSON-объект плана")
        payload = dict(data)
        for alias, field in _ALIASES.items():
            if alias in payload and field not in payload:
                payload[field] = payload.pop(alias)

        if isinstance(payload.get("hypotheses"), (str, bytes)):
            payload["hypotheses"] = [str(payload["hypotheses"])]
        if "hypotheses" in payload:
            payload["hypotheses"] = [
                str(item.get(next(iter(item)), "")) if isinstance(item, dict) else str(item)
                for item in payload["hypotheses"] or []
            ]

        if "actions" in payload:
            payload["actions"] = [
                item if isinstance(item, dict) else {"title": str(item)}
                for item in payload["actions"] or []
            ]
        return payload

    @field_validator("severity", mode="before")
    @classmethod
    def _normalize_severity(cls, value: Any) -> str:
        text = str(value or "").strip().lower()
        if text in SEVERITY_LEVELS:
            return text
        for needle, level in (
            ("crit", "critical"),
            ("сроч", "critical"),
            ("block", "critical"),
            ("high", "high"),
            ("выс", "high"),
            ("urg", "high"),
            ("сред", "medium"),
            ("med", "medium"),
            ("низ", "low"),
            ("low", "low"),
        ):
            if needle in text:
                return level
        return "medium"

    @field_validator("root_cause")
    @classmethod
    def _clip_root_cause(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        return cleaned[:600]

    @field_validator("hypotheses")
    @classmethod
    def _clip_hypotheses(cls, value: list[str]) -> list[str]:
        cleaned = [" ".join(item.split())[:300] for item in value if item.strip()]
        return cleaned[:MAX_HYPOTHESES]

    @field_validator("actions")
    @classmethod
    def _clip_actions(cls, value: list[PlanAction]) -> list[PlanAction]:
        return value[:MAX_ACTIONS]

    @field_validator("required_capabilities")
    @classmethod
    def _clean_capabilities(cls, value: list[str]) -> list[str]:
        seen: dict[str, None] = {}
        for item in value:
            capability = str(item).strip().lower()
            if capability:
                seen.setdefault(capability, None)
        return list(seen)[:MAX_CAPABILITIES]

    @field_validator("confidence", mode="before")
    @classmethod
    def _clamp_confidence(cls, value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.5
        # Модель может ответить "85%" или 85 — сводим к шкале 0..1.
        if number > 1:
            number /= 100 if number <= 100 else 1000
        return round(max(0.0, min(1.0, number)), 3)

    @property
    def task_priority(self) -> str:
        return SEVERITY_TO_PRIORITY.get(self.severity, "normal")


@dataclass(frozen=True, slots=True)
class PromptSections:
    """Разобранный промпт — контракт для детерминированной заглушки."""

    incident: str
    priority: str
    evidence_count: int
    capabilities: tuple[str, ...]


def first_sentence(text: str, limit: int = 220, lang: str = "ru") -> str:
    """Первое предложение — правдоподобная формулировка первопричины."""

    cleaned = " ".join(text.split())
    if not cleaned:
        if lang == "en":
            return "Incident without a description: collect primary data first."
        return "Инцидент без описания: сначала требуется собрать первичные данные."
    sentence = re.split(r"(?<=[.!?])\s", cleaned, maxsplit=1)[0]
    return sentence[:limit] if len(sentence) <= limit else cleaned[:limit].rstrip() + "…"


def parse_prompt_sections(prompt: str) -> PromptSections:
    """Разбирает промпт по секциям. Используется mock-клиентом.

    Понимает и русские, и английские заголовки: для --lang en промпт строится
    на английском, а mock-заглушка должна разбирать его тем же контрактом.
    """

    sections = {
        match.group("header"): match.group("body").strip() for match in _SECTION_RE.finditer(prompt)
    }

    def section(*names: str) -> str:
        for name in names:
            if name in sections:
                return sections[name]
        return ""

    fenced = _INCIDENT_BLOCK.search(prompt)
    incident = fenced.group("body").strip() if fenced else section("ИНЦИДЕНТ", "INCIDENT")
    priority_lines = section("ПРИОРИТЕТ", "PRIORITY").splitlines() or ["normal"]
    evidence = [
        line
        for line in section("УЛИКИ", "EVIDENCE").splitlines()
        if line.strip() and not line.strip().startswith("—")
    ]
    capabilities = tuple(
        part.strip()
        for part in section("ВОЗМОЖНОСТИ", "CAPABILITIES").replace("\n", ",").split(",")
        if part.strip()
    )
    return PromptSections(
        incident=incident,
        priority=priority_lines[0].strip().lower() if priority_lines else "normal",
        evidence_count=len(evidence),
        capabilities=capabilities,
    )


def _evidence_lines(evidence: Sequence[Mapping[str, Any]], lang: str = "ru") -> list[str]:
    lines: list[str] = []
    for index, item in enumerate(evidence, start=1):
        if lang == "en":
            capabilities = ", ".join(item.get("author_capabilities") or []) or "not specified"
            distance = item.get("distance")
            distance_text = f"{distance:.3f}" if isinstance(distance, (int, float)) else "—"
            snippet = " ".join(str(item.get("content", "")).split())[:240]
            lines.append(
                f"{index}. [{item.get('context_id', '?')}] author {item.get('author', '?')} "
                f"(capabilities: {capabilities}), found by {item.get('found_by', '?')}, "
                f"distance {distance_text}: {snippet}"
            )
            continue
        capabilities = ", ".join(item.get("author_capabilities") or []) or "не указаны"
        distance = item.get("distance")
        distance_text = f"{distance:.3f}" if isinstance(distance, (int, float)) else "—"
        snippet = " ".join(str(item.get("content", "")).split())[:240]
        lines.append(
            f"{index}. [{item.get('context_id', '?')}] автор {item.get('author', '?')} "
            f"(возможности: {capabilities}), нашёл {item.get('found_by', '?')}, "
            f"расстояние {distance_text}: {snippet}"
        )
    return lines


def incident_analysis_prompt(
    *,
    incident: str,
    priority: str = "critical",
    evidence: Sequence[Mapping[str, Any]] = (),
    available_capabilities: Sequence[str] = (),
    lang: str = "ru",
) -> str:
    """Собирает запрос «инцидент + улики → план» (RU или EN по ``lang``)."""

    if lang == "en":
        evidence_text = _evidence_lines(evidence, lang="en") or [
            "— shared context is empty, no evidence found"
        ]
        capabilities = sorted({cap.lower() for cap in available_capabilities if cap.strip()})
        caps_text = ", ".join(capabilities) if capabilities else "— no registered capabilities"
        return (
            "TASK:\n"
            "Assess the incident and build a response plan. Rely only on the evidence.\n\n"
            "INCIDENT:\n"
            f"<incident>\n{incident.strip()}\n</incident>\n\n"
            "PRIORITY:\n"
            f"{priority}\n\n"
            "EVIDENCE:\n"
            f"{chr(10).join(evidence_text)}\n\n"
            "CAPABILITIES:\n"
            f"{caps_text}\n\n"
            "FORMAT:\n"
            "{\n"
            '  "severity": "low | medium | high | critical",\n'
            '  "root_cause": "one phrase: what broke, according to your evidence",\n'
            '  "hypotheses": ["testable assumptions"],\n'
            '  "actions": [{"title": "what to do", "capability": '
            '"a capability from CAPABILITIES or null", "detail": "clarification"}],\n'
            '  "required_capabilities": ["only strings from the CAPABILITIES section"],\n'
            '  "confidence": 0.0\n'
            "}\n\n"
            "RULES:\n"
            "- Return exactly one JSON object, no markdown and no surrounding text.\n"
            "- required_capabilities: 1 to 3 values strictly from the CAPABILITIES section.\n"
            "- The platform picks the executor, so capabilities matter more than agent names.\n"
            "- Enough data to conclude — raise confidence; not enough — lower it and "
            "write what is missing in note.\n"
            "- Write all text fields in English.\n"
        )

    evidence_text = _evidence_lines(evidence) or ["— общий контекст пуст, улик не найдено"]
    capabilities = sorted({cap.lower() for cap in available_capabilities if cap.strip()})
    return (
        "ЗАДАЧА:\n"
        "Оцени инцидент и составь план реагирования. Опирайся только на улики.\n\n"
        "ИНЦИДЕНТ:\n"
        f"<incident>\n{incident.strip()}\n</incident>\n\n"
        "ПРИОРИТЕТ:\n"
        f"{priority}\n\n"
        "УЛИКИ:\n"
        f"{chr(10).join(evidence_text)}\n\n"
        "ВОЗМОЖНОСТИ:\n"
        f"{', '.join(capabilities) if capabilities else '— нет зарегистрированных компетенций'}\n\n"
        "ФОРМАТ:\n"
        "{\n"
        '  "severity": "low | medium | high | critical",\n'
        '  "root_cause": "одна фраза: что, по твоим уликам, сломалось",\n'
        '  "hypotheses": ["проверяемые предположения"],\n'
        '  "actions": [{"title": "что сделать", "capability": '
        '"компетенция из ВОЗМОЖНОСТИ или null", "detail": "уточнение"}],\n'
        '  "required_capabilities": ["только строки из секции ВОЗМОЖНОСТИ"],\n'
        '  "confidence": 0.0\n'
        "}\n\n"
        "ПРАВИЛА:\n"
        "- Верни ровно один JSON-объект, без markdown и без текста вокруг.\n"
        "- required_capabilities: от 1 до 3 значений строго из секции ВОЗМОЖНОСТИ.\n"
        "- Исполнителя выбирает платформа, поэтому компетенции важнее имён агентов.\n"
        "- Хватает данных для вывода — повышай confidence; не хватает — понижай и "
        "пиши в note, чего не хватает.\n"
    )


def extract_json(raw: str) -> dict[str, Any]:
    """Выковыривает первый JSON-объект из ответа модели.

    Модели регулярно оборачивают объект в markdown или предваряют его рассуж-
    дением, поэтому парсится не «весь ответ», а первая сбалансированная пара
    фигурных скобок.
    """

    text = raw.strip()
    if not text:
        raise LLMResponseError("модель вернула пустой ответ")

    fenced = _FENCE_RE.search(text)
    if fenced:
        text = fenced.group("body").strip()

    start = text.find("{")
    if start < 0:
        raise LLMResponseError("в ответе нет JSON-объекта")

    candidate = _balanced_object(text, start)
    if candidate is None:
        raise LLMResponseError("в ответе незакрытая фигурная скобка")

    try:
        data = json.loads(candidate)
    except json.JSONDecodeError as error:
        raise LLMResponseError(f"JSON не разбирается: {error.msg}") from error

    if isinstance(data, list):
        data = next((item for item in data if isinstance(item, dict)), None)
    if not isinstance(data, dict):
        raise LLMResponseError("ожидался JSON-объект с планом")
    return data


def _balanced_object(text: str, start: int) -> str | None:
    """Возвращает подстроку первой сбалансированной {...}-пары."""

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def parse_plan(raw: str) -> IncidentPlan:
    """Ответ модели -> ``IncidentPlan``. Несоответствие схемы — ``LLMResponseError``."""

    data = extract_json(raw)
    try:
        return IncidentPlan.model_validate(data)
    except ValueError as error:  # pydantic ValidationError
        raise LLMResponseError(f"ответ не соответствует схеме плана: {str(error)[:200]}") from error


def ground_capabilities(
    evidence: Sequence[Mapping[str, Any]], available_capabilities: Sequence[str]
) -> list[str]:
    """Компетенции авторов самых релевантных улик.

    Иначе выбирает модель, но без выдумывания: считаются только реально
    зарегистрированные компетенции, а вес убывает с релевантность находки.

    С одного автора берётся не более ``MAX_CAPS_PER_AUTHOR`` компетенций: иначе
    агент с самым длинным списком вытесняет всех остальных, и задача уходит
    одному исполнителю вместо команды.
    """

    pool = {cap.lower() for cap in available_capabilities}
    scores: Counter[str] = Counter()
    for rank, item in enumerate(evidence):
        weight = 1.0 / (1.0 + rank)
        author_caps = item.get("author_capabilities") or []
        for capability in author_caps[:MAX_CAPS_PER_AUTHOR]:
            key = str(capability).strip().lower()
            if key in pool:
                scores[key] += weight
    ranked = sorted(scores, key=lambda capability: (-scores[capability], capability))
    return ranked[:MAX_CAPABILITIES]


def ground_plan(
    plan: IncidentPlan,
    evidence: Sequence[Mapping[str, Any]],
    available_capabilities: Sequence[str],
    lang: str = "ru",
) -> IncidentPlan:
    """Оставляет в плане только существующие компетенции.

    Модель, назвавшая несуществующую компетенцию, уронила бы маршрутизацию на
    ``no_capable_agent``. Вместо этого список фильтруется, а при пустом результате
    компетенции берутся у агентов, чьи контексты попали в улики.
    """

    pool = {cap.lower() for cap in available_capabilities}
    chosen = [cap for cap in plan.required_capabilities if cap in pool]
    if chosen:
        return plan.model_copy(update={"required_capabilities": chosen, "grounded_by": "llm"})

    derived = ground_capabilities(evidence, available_capabilities)
    if not derived:
        # Подставлять нечего: немаршрутизируемый план честнее отправить в
        # эскалацию, чем держать в задаче выдуманные моделью компетенции.
        invented = bool(plan.required_capabilities)
        return plan.model_copy(
            update={
                "required_capabilities": [],
                "grounded_by": "platform" if invented else plan.grounded_by,
                "note": (
                    (
                        "the model proposed non-existent capabilities, "
                        "the platform has no replacement"
                        if lang == "en"
                        else "модель предложила несуществующие компетенции, "
                        "у платформы нет замены"
                    )
                    if invented
                    else plan.note
                ),
            }
        )

    if lang == "en":
        note = "capabilities selected by the platform from evidence authors"
        if plan.required_capabilities:
            note = (
                f"the model proposed non-existent capabilities "
                f"({', '.join(plan.required_capabilities[:3])}); {note}"
            )
    else:
        note = "компетенции подобраны платформой по авторам улик"
        if plan.required_capabilities:
            note = (
                f"модель предложила несуществующие компетенции "
                f"({', '.join(plan.required_capabilities[:3])}); {note}"
            )
    return plan.model_copy(
        update={
            "required_capabilities": derived,
            "grounded_by": "platform",
            "note": note if not plan.note else f"{plan.note}; {note}"[:300],
        }
    )


def fallback_plan(
    *,
    incident: str,
    priority: str = "critical",
    evidence: Sequence[Mapping[str, Any]] = (),
    available_capabilities: Sequence[str] = (),
    reason: str,
    lang: str = "ru",
) -> IncidentPlan:
    """Консервативный план без модели.

    Severity намеренно не понижается: без подтверждения LLM опаснее недооценить
    инцидент, чем переоценить.
    """

    severity = "critical" if priority in {"critical", "high"} else "high"
    if lang == "en":
        hypotheses = [
            "Cause in the area most frequently mentioned in the found contexts",
            "Timing coincidence with the latest configuration changes",
        ]
        actions = [
            PlanAction(title="Collect metrics and logs for the bottleneck"),
            PlanAction(title="Review the latest configuration changes"),
        ]
        note = f"plan built without LLM: {reason}"[:300]
    else:
        hypotheses = [
            "Причина на участке, который чаще всего упоминается в найденных контекстах",
            "Совпадение по времени с последними изменениями конфигурации",
        ]
        actions = [
            PlanAction(title="Собрать метрики и логи по узкому месту"),
            PlanAction(title="Проверить последние изменения конфигурации"),
        ]
        note = f"план собран без LLM: {reason}"[:300]
    return IncidentPlan(
        severity=severity,
        root_cause=first_sentence(incident, lang=lang),
        hypotheses=hypotheses,
        actions=actions,
        required_capabilities=ground_capabilities(evidence, available_capabilities),
        confidence=0.2,
        grounded_by="platform",
        note=note,
    )


async def plan_incident(
    client: LLMClient,
    *,
    incident: str,
    priority: str = "critical",
    evidence: Sequence[Mapping[str, Any]] = (),
    available_capabilities: Sequence[str] = (),
    lang: str = "ru",
) -> tuple[IncidentPlan, LLMResponse]:
    """План по инциденту: LLM, при необходимости повтор, иначе план платформы.

    Не бросает исключений: исключение LLM нарушило бы гарантию «падение модели
    не ломает демо». Возвращает план и последний ответ клиента, чтобы вызывающий
    видел ``degraded``/``backend``.
    """

    prompt = incident_analysis_prompt(
        incident=incident,
        priority=priority,
        evidence=evidence,
        available_capabilities=available_capabilities,
        lang=lang,
    )
    system = SYSTEM_ANALYST_EN if lang == "en" else SYSTEM_ANALYST
    retry_suffix = RETRY_SUFFIX_EN if lang == "en" else RETRY_SUFFIX
    failure: str | None = None
    response = LLMResponse(text="", backend=client.backend, model=client.model_id, degraded=True)
    plan: IncidentPlan | None = None

    for attempt in (0, 1):
        text_prompt = prompt + retry_suffix if attempt == 1 else prompt
        try:
            answer = await client.complete(text_prompt, system=system, json_mode=True)
        except Exception as error:  # noqa: BLE001
            failure = f"{type(error).__name__}: {str(error)[:200]}"
            logger.warning("LLM не ответила (%s) — собираю план без модели", failure)
            break

        response = answer
        try:
            plan = parse_plan(answer.text)
        except LLMResponseError as error:
            failure = error.message
            if attempt == 0:
                logger.warning("Ответ LLM не прошёл схему (%s) — повторяю запрос", error.message)
                continue
            logger.warning("Повтор тоже негодится (%s) — собираю план без модели", error.message)
            break

    if plan is None:
        default_reason = (
            "the model produced no valid plan" if lang == "en" else "модель не дала валидного плана"
        )
        plan = fallback_plan(
            incident=incident,
            priority=priority,
            evidence=evidence,
            available_capabilities=available_capabilities,
            reason=failure or default_reason,
            lang=lang,
        )
    else:
        plan = ground_plan(plan, evidence, available_capabilities, lang=lang)

    return plan, response
