"""Audit trail: только для чтения."""

from __future__ import annotations

import csv
import io
import json

from fastapi import APIRouter, Depends, Query, Response

from agentmyco.api.dependencies import AuditServiceDep, require
from agentmyco.core.security import Principal
from agentmyco.schemas import AuditRead, AuditVerifyResponse

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get(
    "/verify",
    response_model=AuditVerifyResponse,
    summary="Проверка целостности журнала (hash-цепочка)",
)
async def verify_logs(
    service: AuditServiceDep,
    _: Principal = Depends(require("audit:read")),
) -> AuditVerifyResponse:
    return AuditVerifyResponse(**await service.verify())


@router.get("/logs", response_model=list[AuditRead], summary="Журнал действий")
async def list_logs(
    service: AuditServiceDep,
    _: Principal = Depends(require("audit:read")),
    agent_id: str | None = Query(default=None),
    action: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
) -> list[AuditRead]:
    entries = await service.search(agent_id=agent_id, action=action, limit=limit)
    return [AuditRead.model_validate(entry) for entry in entries]


@router.get("/logs/{agent_id}", response_model=list[AuditRead], summary="Журнал по агенту")
async def logs_for_agent(
    agent_id: str,
    service: AuditServiceDep,
    _: Principal = Depends(require("audit:read")),
    limit: int = Query(default=200, ge=1, le=1000),
) -> list[AuditRead]:
    entries = await service.search(agent_id=agent_id, limit=limit)
    return [AuditRead.model_validate(entry) for entry in entries]


@router.post("/search", response_model=list[AuditRead], summary="Поиск по журналу")
async def search_logs(
    service: AuditServiceDep,
    payload: dict,
    _: Principal = Depends(require("audit:read")),
) -> list[AuditRead]:
    entries = await service.search(
        agent_id=payload.get("agent_id"),
        action=payload.get("action"),
        resource_id=payload.get("resource_id"),
        limit=int(payload.get("limit", 100)),
    )
    return [AuditRead.model_validate(entry) for entry in entries]


@router.get("/export", summary="Экспорт журнала (json/csv)")
async def export_logs(
    service: AuditServiceDep,
    _: Principal = Depends(require("audit:read")),
    format: str = Query(default="json", pattern="^(json|csv)$"),
    limit: int = Query(default=1000, ge=1, le=10000),
) -> Response:
    entries = [AuditRead.model_validate(entry) for entry in await service.search(limit=limit)]
    rows = [entry.model_dump(mode="json") for entry in entries]

    if format == "csv":
        buffer = io.StringIO()
        if rows:
            writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        return Response(
            content=buffer.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="audit_logs.csv"'},
        )

    return Response(
        content=json.dumps(rows, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="audit_logs.json"'},
    )
