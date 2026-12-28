"""Pydantic-схемы API (вход/выход)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Priority = Literal["low", "normal", "high", "critical"]
# `recommended` — исход оркестратора, когда действие через инструмент выполнить
# нечего (нет инструмента/исполнителя): сформирована рекомендация, а не выполненный
# инцидент. Внешний исполнитель присылает только completed/failed.
TaskStatus = Literal["pending", "routed", "in_progress", "completed", "failed", "recommended"]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Agents ---------------------------------------------------------------


class AgentRegisterRequest(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    description: str | None = None
    capabilities: list[str] = Field(min_length=1)
    role: str = "worker"
    extra_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("capabilities")
    @classmethod
    def _normalize(cls, value: list[str]) -> list[str]:
        cleaned = sorted({item.strip() for item in value if item.strip()})
        if not cleaned:
            raise ValueError("capabilities не может быть пустым")
        return cleaned


class AgentRegisterResponse(BaseModel):
    """API-ключ выдаётся один раз при регистрации — повторно получить нельзя."""

    agent: AgentRead
    api_key: str


class AgentRead(ORMModel):
    id: str
    name: str
    description: str | None = None
    capabilities: list[str]
    role: str
    is_active: bool
    current_load: float
    extra_metadata: dict[str, Any]
    last_heartbeat: datetime
    created_at: datetime


class AgentSummary(BaseModel):
    id: str
    name: str
    capabilities: list[str]
    current_load: float


class DiscoveryResult(BaseModel):
    agent: AgentSummary
    match_score: float
    matched_capabilities: list[str]


# --- Context --------------------------------------------------------------


class ContextPublishRequest(BaseModel):
    content: str = Field(min_length=1)
    category: str | None = Field(default=None, max_length=64)
    priority: Priority = "normal"
    access_control: list[str] = Field(default_factory=list)
    extra_metadata: dict[str, Any] = Field(default_factory=dict)
    ttl_seconds: int | None = Field(default=None, ge=1)


class ContextRead(ORMModel):
    id: str
    agent_id: str
    content: str
    category: str | None = None
    priority: str
    access_control: list[str]
    extra_metadata: dict[str, Any]
    version: int
    expires_at: datetime | None = None
    created_at: datetime


class ContextPublishResponse(BaseModel):
    id: str
    version: int
    created_at: datetime


class ContextQueryRequest(BaseModel):
    query: str = Field(min_length=1)
    filters: dict[str, Any] = Field(default_factory=dict)
    n_results: int = Field(default=5, ge=1, le=50)


class ContextHit(BaseModel):
    id: str
    content: str
    metadata: dict[str, Any]
    distance: float


class ContextQueryResponse(BaseModel):
    hits: list[ContextHit]
    examined: int


# --- Tasks ----------------------------------------------------------------


class TaskSubmitRequest(BaseModel):
    description: str = Field(min_length=1)
    required_capabilities: list[str] = Field(min_length=1)
    priority: Priority = "normal"
    context_refs: list[str] = Field(default_factory=list)


class TaskRead(ORMModel):
    id: str
    submitted_by: str
    assigned_to: str | None = None
    assignees: list[str] = Field(default_factory=list)
    description: str
    required_capabilities: list[str]
    priority: str
    status: TaskStatus
    match_score: float | None = None
    context_refs: list[str]
    result: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime


class TaskRouteResponse(BaseModel):
    task_id: str
    status: str
    assigned_to: str
    assignees: list[str]
    match_score: float
    candidates: list[dict[str, Any]]


class TaskResultRequest(BaseModel):
    status: Literal["completed", "failed"] = "completed"
    result: dict[str, Any] = Field(default_factory=dict)


# --- Permissions ----------------------------------------------------------


class PermissionGrantRequest(BaseModel):
    agent_id: str
    permission: str


class PermissionValidateRequest(BaseModel):
    agent_id: str
    permission: str


class PermissionValidateResponse(BaseModel):
    agent_id: str
    permission: str
    allowed: bool


class PermissionsRead(BaseModel):
    agent_id: str
    permissions: list[str]


# --- Audit ----------------------------------------------------------------


class AuditRead(ORMModel):
    id: str
    seq: int | None = None
    prev_hash: str | None = None
    hash: str | None = None
    agent_id: str | None = None
    action: str
    resource_type: str | None = None
    resource_id: str | None = None
    outcome: str
    detail: dict[str, Any]
    created_at: datetime


class AuditVerifyResponse(BaseModel):
    """Результат проверки hash-цепочки журнала."""

    ok: bool
    checked: int
    broken_at: str | None = None
    reason: str | None = None


class AuditSearchRequest(BaseModel):
    action: str | None = None
    agent_id: str | None = None
    resource_id: str | None = None
    limit: int = Field(default=100, ge=1, le=1000)


# --- Events ---------------------------------------------------------------


class EventPublishRequest(BaseModel):
    topic: str = Field(min_length=2, max_length=128, examples=["task.routed"])
    payload: dict[str, Any] = Field(default_factory=dict)
    priority: Priority = "normal"

    @field_validator("topic")
    @classmethod
    def _normalize_topic(cls, value: str) -> str:
        topic = value.strip().lower()
        if not topic:
            raise ValueError("topic не может быть пустым")
        return topic


class EventRead(ORMModel):
    id: str
    topic: str
    publisher_id: str | None = None
    payload: dict[str, Any]
    priority: str
    created_at: datetime


class EventPublishResponse(BaseModel):
    """Событие принято и разложено по подпискам: ``delivered`` — число конвертов."""

    event: EventRead
    subscribers: int


class EventEnvelope(BaseModel):
    """Конверт доставки: событие плюс id записи, которую агент подтвердит через ack."""

    delivery_id: str
    event: EventRead


class EventAckRequest(BaseModel):
    delivery_ids: list[str] = Field(min_length=1)


class SubscriptionCreateRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=128, examples=["task.*"])
    agent_id: str | None = Field(
        default=None, description="Только для admin: подписать другого агента"
    )

    @field_validator("topic")
    @classmethod
    def _normalize_topic(cls, value: str) -> str:
        topic = value.strip().lower()
        if not topic:
            raise ValueError("topic не может быть пустым")
        return topic


class SubscriptionRead(ORMModel):
    id: str
    agent_id: str
    topic: str
    is_active: bool
    created_at: datetime


class EventStats(BaseModel):
    events: int
    subscriptions: int
    pending_deliveries: int
    unread_for_caller: int


AgentRegisterResponse.model_rebuild()
