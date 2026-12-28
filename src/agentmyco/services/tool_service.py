"""Инструменты агентов: реальные действия с проверяемым эффектом.

Агент не просто пишет отчёт о плане: исполнитель вызывает инструмент, который
меняет состояние демонстрационной среды складской сети (загрузку сортировочных
хабов), а независимая проверка подтверждает результат. Это делает автономность
наблюдаемой: в trace и аудите видно, что именно изменилось.

Демонстрационная среда — детерминированная модель без внешних сервисов, поэтому
демо воспроизводимо и работает офлайн. Это не продакшн-интеграция с WMS.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Начальное состояние сети: загрузка хабов в процентах проектной мощности.
# Значения взяты из улик демо-сценария: МСК-4 перегружен (118%), у Домодедово
# есть резерв (55%).
DEFAULT_HUBS: dict[str, float] = {
    "MSK-4": 118.0,
    "Domodedovo": 55.0,
}

# Резерв Домодедово — 40% потока МСК-4 (улика capacity_plan).
MAX_SHARE = 0.4

# Домодедово вдвое мощнее МСК-4, поэтому 1% потока МСК-4 даёт 0.5% его загрузки.
TRANSFER_FACTOR = 0.5

CAPACITY_LIMIT = 100.0

# Компетенции, которыми агент может выполнить действие.
ACTION_CAPABILITIES: tuple[str, ...] = ("logistics_optimization", "warehouse_management")
# Компетенции, которыми другой агент независимо проверяет результат.
VERIFY_CAPABILITIES: tuple[str, ...] = ("data_analysis", "kpi_monitoring", "anomaly_detection")


@dataclass(slots=True)
class ToolResult:
    """Итог вызова инструмента: аргументы, эффект и признак успеха."""

    tool: str
    arguments: dict[str, Any]
    ok: bool
    detail: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "arguments": self.arguments,
            "ok": self.ok,
            "detail": self.detail,
            "error": self.error,
        }


class WarehouseTools:
    """Демонстрационная среда сети хабов и инструменты действий/проверки."""

    def __init__(self, hubs: dict[str, float] | None = None) -> None:
        self._hubs = dict(hubs or DEFAULT_HUBS)

    def snapshot(self) -> dict[str, float]:
        return dict(self._hubs)

    def reallocate_load(
        self,
        *,
        source: str = "MSK-4",
        target: str = "Domodedovo",
        share: float = MAX_SHARE,
    ) -> ToolResult:
        """Перебрасывает долю потока source на target и возвращает «до/после»."""

        arguments = {"source": source, "target": target, "share": share}
        if source not in self._hubs or target not in self._hubs:
            return ToolResult(
                tool="reallocate_load",
                arguments=arguments,
                ok=False,
                error=f"неизвестный хаб: {source} -> {target}",
            )
        share = max(0.0, min(float(share), MAX_SHARE))
        before = self.snapshot()
        moved = self._hubs[source] * share
        self._hubs[source] = round(self._hubs[source] - moved, 1)
        self._hubs[target] = round(self._hubs[target] + moved * TRANSFER_FACTOR, 1)
        return ToolResult(
            tool="reallocate_load",
            arguments={"source": source, "target": target, "share": share},
            ok=True,
            detail={"before": before, "after": self.snapshot()},
        )

    def verify_capacity(self) -> ToolResult:
        """Независимая проверка: ни один хаб не превышает проектную мощность."""

        hubs = self.snapshot()
        overloaded = {name: load for name, load in hubs.items() if load > CAPACITY_LIMIT}
        return ToolResult(
            tool="verify_capacity",
            arguments={"limit": CAPACITY_LIMIT},
            ok=not overloaded,
            detail={"hubs": hubs, "overloaded": overloaded, "limit": CAPACITY_LIMIT},
        )


def action_capability(required: list[str]) -> str | None:
    """Первая компетенция из списка, для которой есть инструмент действия."""

    for capability in required:
        if capability in ACTION_CAPABILITIES:
            return capability
    return None


def verify_capability(required: list[str]) -> str | None:
    """Компетенция, которой можно поручить независимую проверку результата."""

    for capability in required:
        if capability in VERIFY_CAPABILITIES:
            return capability
    return None
