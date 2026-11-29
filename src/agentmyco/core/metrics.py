"""Метрики приложения в текстовом формате Prometheus — без новой зависимости.

Зачем: в стеке ТЗ заявлены Prometheus и Grafana, а тянуть ``prometheus_client``
ради нескольких счётчиков не хотелось — формат экспозиции простой и стабильный,
его понимает любой совместимый сборщик. Кардинальность меток ограничена: путь
нормализуется (``/api/v1/agents/agt_1f4c`` -> ``/api/v1/agents/{id}``), иначе
каждый id агента породил бы новую временную ряд.

Одно приложение = один event loop, поэтому блокировки нет: инкременты происходят
в том же цикле, что и обработка запроса.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

# Сегменты пути, которые нельзя класть в метку как есть: id агентов, контекстов,
# задач и UUID всегда разные, а временных рядов должно быть конечное число.
_ID_PREFIXES = ("agt_", "ctx_", "tsk_", "evt_", "adm_")
_LONG_TOKEN_RE = re.compile(r"^[0-9a-f-]{16,}$")


def normalize_path(path: str) -> str:
    """Прячет идентификаторы из пути за ``{id}``, ограничивая кардинальность меток."""

    parts = []
    for segment in path.split("/"):
        if not segment:
            parts.append(segment)
            continue
        if segment.startswith(_ID_PREFIXES) or _LONG_TOKEN_RE.match(segment):
            parts.append("{id}")
            continue
        parts.append(segment)
    return "/".join(parts) or "/"


@dataclass
class RouteStats:
    """Счётчики одной пары «метод + маршрут»."""

    count: int = 0
    total_seconds: float = 0.0
    max_seconds: float = 0.0
    by_status: dict[str, int] = field(default_factory=dict)

    def observe(self, status: str, seconds: float) -> None:
        self.count += 1
        self.total_seconds += seconds
        self.max_seconds = max(self.max_seconds, seconds)
        self.by_status[status] = self.by_status.get(status, 0) + 1


class Metrics:
    """Реестр метрик HTTP: число запросов, суммарное и максимальное время."""

    def __init__(self) -> None:
        self._routes: dict[tuple[str, str], RouteStats] = {}
        self._rejections = 0
        self._started = time.monotonic()

    def observe(self, method: str, path: str, status: int, seconds: float) -> None:
        stats = self._routes.setdefault((method, normalize_path(path)), RouteStats())
        stats.observe(str(status), seconds)

    def observe_rejection(self) -> None:
        """Считает ответы 429 — видно, когда лимит начинает мешать клиенту."""

        self._rejections += 1

    @property
    def uptime_seconds(self) -> float:
        return time.monotonic() - self._started

    def snapshot(self) -> dict[str, Any]:
        """Машинный срез метрик — удобен тестам и отладке."""

        return {
            "uptime_seconds": round(self.uptime_seconds, 3),
            "rejections": self._rejections,
            "routes": {
                f"{method} {route}": {
                    "count": stats.count,
                    "total_seconds": round(stats.total_seconds, 6),
                    "max_seconds": round(stats.max_seconds, 6),
                    "by_status": dict(stats.by_status),
                }
                for (method, route), stats in sorted(self._routes.items())
            },
        }

    def render(self, *, info: dict[str, str] | None = None) -> str:
        """Текст экспозиции Prometheus (``text/plain; version=0.0.4``)."""

        lines: list[str] = []

        lines.append("# HELP agentmyco_http_requests_total HTTP-запросы по маршрутам и статусам.")
        lines.append("# TYPE agentmyco_http_requests_total counter")
        for (method, route), stats in sorted(self._routes.items()):
            for status, count in sorted(stats.by_status.items()):
                lines.append(
                    f'agentmyco_http_requests_total{{method="{method}",route="{route}",'
                    f'status="{status}"}} {count}'
                )

        lines.append("# HELP agentmyco_http_request_duration_seconds Время обработки маршрута.")
        lines.append("# TYPE agentmyco_http_request_duration_seconds summary")
        for (method, route), stats in sorted(self._routes.items()):
            labels = f'{{method="{method}",route="{route}"}}'
            lines.append(f"agentmyco_http_request_duration_seconds_count{labels} {stats.count}")
            lines.append(
                "agentmyco_http_request_duration_seconds_sum" f"{labels} {stats.total_seconds:.6f}"
            )
            lines.append(
                "agentmyco_http_request_duration_seconds_max" f"{labels} {stats.max_seconds:.6f}"
            )

        lines.append("# HELP agentmyco_rate_limit_rejections_total Ответы 429 от лимитера.")
        lines.append("# TYPE agentmyco_rate_limit_rejections_total counter")
        lines.append(f"agentmyco_rate_limit_rejections_total {self._rejections}")

        lines.append("# HELP agentmyco_uptime_seconds Время работы процесса.")
        lines.append("# TYPE agentmyco_uptime_seconds gauge")
        lines.append(f"agentmyco_uptime_seconds {self.uptime_seconds:.3f}")

        if info:
            labels = ",".join(f'{key}="{value}"' for key, value in sorted(info.items()))
            lines.append("# HELP agentmyco_build_info Профиль сборки и активные бэкенды.")
            lines.append("# TYPE agentmyco_build_info gauge")
            lines.append(f"agentmyco_build_info{{{labels}}} 1")

        return "\n".join(lines) + "\n"


_metrics: Metrics | None = None


def get_metrics() -> Metrics:
    """Singleton метрик: тот же приём, что у vector store, hub и LLM-клиента."""

    global _metrics
    if _metrics is None:
        _metrics = Metrics()
    return _metrics


def set_metrics(metrics: Metrics | None) -> None:
    global _metrics
    _metrics = metrics


class MetricsMiddleware:
    """Считает запросы и их длительность; WebSocket не трогает."""

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        started = time.perf_counter()
        status = 0

        async def send_and_count(message: dict[str, Any]) -> None:
            nonlocal status
            if message.get("type") == "http.response.start":
                status = int(message.get("status", 0))
            await send(message)

        try:
            await self._app(scope, receive, send_and_count)
        finally:
            elapsed = time.perf_counter() - started
            # status == 0 значит, что приложение упало до отправки заголовков:
            # для сборщика это 500, а не «неизвестно».
            metrics = get_metrics()
            final_status = status or 500
            metrics.observe(
                str(scope.get("method", "GET")), str(scope.get("path", "/")), final_status, elapsed
            )
            if final_status == 429:
                metrics.observe_rejection()
