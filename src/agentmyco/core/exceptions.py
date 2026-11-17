"""Доменные исключения. Маппятся на HTTP-коды в обработчиках FastAPI."""

from __future__ import annotations


class AgentMycoError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str = "") -> None:
        self.message = message or self.__class__.__doc__ or self.code
        super().__init__(self.message)


class NotFound(AgentMycoError):
    """Запрашиваемый объект не найден."""

    status_code = 404
    code = "not_found"


class Conflict(AgentMycoError):
    """Нарушение уникальности или состояния (например, дубликат имени агента)."""

    status_code = 409
    code = "conflict"


class Unauthorized(AgentMycoError):
    """API-ключ отсутствует или не распознан."""

    status_code = 401
    code = "unauthorized"


class Forbidden(AgentMycoError):
    """Агент аутентифицирован, но права на действие отсутствуют."""

    status_code = 403
    code = "forbidden"


class AgentNotFound(NotFound):
    """Агент не найден."""


class ContextNotFound(NotFound):
    """Контекст не найден."""


class TaskNotFound(NotFound):
    """Задача не найдена."""


class NoCapableAgent(AgentMycoError):
    """Ни один активный агент не покрывает требуемые capabilities."""

    status_code = 422
    code = "no_capable_agent"


class EmbeddingBackendError(AgentMycoError):
    """Выбранный эмбеддер недоступен: нет зависимости, модели или сервера."""

    status_code = 503
    code = "embedding_backend_unavailable"


class LLMUnavailableError(AgentMycoError):
    """LLM-бэкенд не ответил: таймаут, отказ соединения или неизвестная модель.

    Наружу обычно не выходит — ``OllamaLLMClient`` глотает его и включает
    mock-фолбэк, чтобы недоступность модели не останавливала демо.
    """

    status_code = 503
    code = "llm_unavailable"


class LLMResponseError(AgentMycoError):
    """Ответ LLM не разбирается или не проходит схему плана."""

    status_code = 502
    code = "llm_response_invalid"
