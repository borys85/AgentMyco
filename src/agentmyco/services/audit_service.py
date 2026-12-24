"""Audit-журнал: фиксация каждого значимого действия + hash-цепочка.

Журнал append-only на уровне приложения, а неизменяемость подтверждается
hash-цепочкой: каждая запись хранит ``seq``, хеш предыдущей записи и свой
SHA-256. ``verify()`` пересчитывает цепочку и находит подмену, вставку или
удаление записи. Это tamper-evident защита без внешнего сервиса.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from agentmyco.core.database import utcnow
from agentmyco.models import AuditLog, new_id
from agentmyco.repositories.audit_repo import AuditRepository

# Хеш «до первой записи»: цепочка начинается с него.
GENESIS_HASH = "0" * 64


def _payload(entry: AuditLog) -> dict[str, Any]:
    """Канонические поля записи, которые защищает хеш."""

    return {
        "id": entry.id,
        "seq": entry.seq,
        "prev_hash": entry.prev_hash,
        "agent_id": entry.agent_id,
        "action": entry.action,
        "resource_type": entry.resource_type,
        "resource_id": entry.resource_id,
        "outcome": entry.outcome,
        "detail": entry.detail or {},
        "created_at": entry.created_at.isoformat(),
    }


def entry_hash(entry: AuditLog) -> str:
    """SHA-256 канонического JSON записи (ключи отсортированы)."""

    raw = json.dumps(_payload(entry), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class AuditService:
    def __init__(self, session: AsyncSession) -> None:
        self._repo = AuditRepository(session)

    async def record(
        self,
        action: str,
        agent_id: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        outcome: str = "success",
        detail: dict[str, Any] | None = None,
    ) -> AuditLog:
        last = await self._repo.last()
        seq = (last.seq or 0) + 1 if last else 1
        prev_hash = (last.hash or GENESIS_HASH) if last else GENESIS_HASH
        entry = AuditLog(
            id=new_id("aud"),
            seq=seq,
            prev_hash=prev_hash,
            agent_id=agent_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            detail=detail or {},
            created_at=utcnow(),
        )
        entry.hash = entry_hash(entry)
        return await self._repo.create(entry)

    async def verify(self) -> dict[str, Any]:
        """Пересчитывает hash-цепочку и возвращает результат проверки."""

        entries = await self._repo.chain()
        expected_prev = GENESIS_HASH
        checked = 0
        for index, entry in enumerate(entries, start=1):
            if entry.seq != index:
                return {
                    "ok": False,
                    "checked": checked,
                    "broken_at": entry.id,
                    "reason": f"seq gap: expected {index}, got {entry.seq}",
                }
            if entry.prev_hash != expected_prev:
                return {
                    "ok": False,
                    "checked": checked,
                    "broken_at": entry.id,
                    "reason": "prev_hash mismatch",
                }
            if entry.hash != entry_hash(entry):
                return {
                    "ok": False,
                    "checked": checked,
                    "broken_at": entry.id,
                    "reason": "hash mismatch",
                }
            expected_prev = entry.hash
            checked += 1
        return {"ok": True, "checked": checked, "broken_at": None, "reason": None}

    async def search(
        self,
        agent_id: str | None = None,
        action: str | None = None,
        resource_id: str | None = None,
        limit: int = 100,
    ) -> list[AuditLog]:
        return list(
            await self._repo.search(
                agent_id=agent_id, action=action, resource_id=resource_id, limit=limit
            )
        )
