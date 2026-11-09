"""Доменные исключения. Маппятся на HTTP-коды в обработчиках FastAPI."""

from __future__ import annotations


class AgentMeshError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str = "") -> None:
        self.message = message or self.__class__.__doc__ or self.code
        super().__init__(self.message)


class NotFound(AgentMeshError):
    """Запрашиваемый объект не найден."""

    status_code = 404
    code = "not_found"


class Conflict(AgentMeshError):
    """Нарушение уникальности или состояния (например, дубликат имени агента)."""

    status_code = 409
    code = "conflict"


class Unauthorized(AgentMeshError):
    """API-ключ отсутствует или не распознан."""

    status_code = 401
    code = "unauthorized"


class Forbidden(AgentMeshError):
    """Агент аутентифицирован, но права на действие отсутствуют."""

    status_code = 403
    code = "forbidden"


class AgentNotFound(NotFound):
    """Агент не найден."""


class ContextNotFound(NotFound):
    """Контекст не найден."""


class TaskNotFound(NotFound):
    """Задача не найдена."""


class NoCapableAgent(AgentMeshError):
    """Ни один активный агент не покрывает требуемые capabilities."""

    status_code = 422
    code = "no_capable_agent"
