"""Rate limiting: скользящее окно на вызывающего.

Зачем: платформа принимает запросы от парка агентов, и один «заблудившийся»
исполнитель с вложенным циклом не должен обесценивать API для остальных. Это
ответ на пункт ТЗ «security hardening» — вместе с RBAC, хешированием ключей и
аудитом.

Хранение счётчиков in-memory, поэтому окно действует в пределах одного процесса.
Для горизонтального масштабирования оно переносится в Redis (``INCR`` +
``EXPIRE``) — интерфейс :meth:`SlidingWindowLimiter.decide` при этом не меняется,
ровно как event hub в ``services/realtime.py``.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

# Ключей в словаре не должно расти бесконечно: клиент с новым IP — это новый ключ.
_MAX_TRACKED_KEYS = 4096


@dataclass
class Decision:
    """Итог проверки лимита: пустить или отказать, и сколько запросов осталось."""

    allowed: bool
    remaining: int
    limit: int
    retry_after: float


class SlidingWindowLimiter:
    """Точное скользящее окно: помнит метку времени каждого запроса.

    Фиксированное окно (сброс раз в минуту) пропустило бы двойной всплеск на
    границе, поэтому здесь хранятся сами метки и устаревающие выбрасываются.
    """

    def __init__(self, limit: int, window_seconds: float = 60.0) -> None:
        self._limit = max(0, int(limit))
        self._window = float(window_seconds)
        self._hits: dict[str, deque[float]] = {}

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def window_seconds(self) -> float:
        return self._window

    @property
    def tracked_keys(self) -> int:
        """Число ключей, за которыми следит окно — метрика для /metrics."""

        return len(self._hits)

    def decide(self, key: str) -> Decision:
        """Учитывает запрос и говорит, разрешён ли он."""

        if self._limit <= 0:
            return Decision(allowed=True, remaining=0, limit=0, retry_after=0.0)

        now = time.monotonic()
        hits = self._hits.setdefault(key, deque())
        cutoff = now - self._window
        while hits and hits[0] <= cutoff:
            hits.popleft()

        if len(hits) >= self._limit:
            # Отказ засчитывается в окно не должен: счётчик не растёт, пока
            # клиент ожидает, иначе 429 сами вытесняют честные запросы.
            return Decision(
                allowed=False,
                remaining=0,
                limit=self._limit,
                retry_after=max(1.0, self._window - (now - hits[0])),
            )

        hits.append(now)
        if len(self._hits) > _MAX_TRACKED_KEYS:
            self._prune(cutoff)
        return Decision(
            allowed=True, remaining=self._limit - len(hits), limit=self._limit, retry_after=0.0
        )

    def reset(self) -> None:
        self._hits.clear()

    def _prune(self, cutoff: float) -> None:
        """Сбрасывает ключи, у которых не осталось запросов в окне."""

        stale = [key for key, hits in self._hits.items() if not hits or hits[-1] <= cutoff]
        for key in stale:
            del self._hits[key]


def client_key(scope: dict[str, Any]) -> str:
    """Ключ лимитирования: SHA-256 API-ключа, иначе адрес клиента.

    Лимит по ключу, а не только по IP, потому что за одним NAT может работать
    несколько агентов — ограничивать их коллективно некорректно. Сам секрет в
    память не кладётся: так же, как в БД, хранится только его хеш.
    """

    for name, value in scope.get("headers", []):
        if name in (b"x-api-key", b"authorization"):
            return hashlib.sha256(value).hexdigest()[:16]

    client = scope.get("client")
    host = client[0] if client else "unknown"
    return f"ip:{host}"


class RateLimitMiddleware:
    """Чистый ASGI-middleware: лимит на вызывающего, HTTP-запросы.

    ``BaseHTTPMiddleware`` не используется: он добавляет свою очередь на каждый
    ответ и мешает потоковым ответам и WebSocket, а здесь нужен только разбор
    заголовков до вызова приложения.
    """

    def __init__(
        self, app: Any, limiter: SlidingWindowLimiter, *, exempt_prefixes: tuple[str, ...] = ()
    ) -> None:
        self._app = app
        self._limiter = limiter
        self._exempt = exempt_prefixes

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or self._limiter.limit <= 0:
            await self._app(scope, receive, send)
            return
        if str(scope.get("path", "")).startswith(self._exempt):
            await self._app(scope, receive, send)
            return

        decision = self._limiter.decide(client_key(scope))
        if not decision.allowed:
            await self._reject(send, decision)
            return

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(
                    [
                        (b"x-ratelimit-limit", str(decision.limit).encode()),
                        (b"x-ratelimit-remaining", str(max(0, decision.remaining)).encode()),
                    ]
                )
                message = {**message, "headers": headers}
            await send(message)

        await self._app(scope, receive, send_with_headers)

    async def _reject(self, send: Any, decision: Decision) -> None:
        body = json.dumps(
            {
                "error": "rate_limit_exceeded",
                "detail": (
                    f"Превышен лимит {decision.limit} запросов в минуту. "
                    f"Повторите через {int(decision.retry_after)} с."
                ),
            }
        ).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", str(int(decision.retry_after)).encode()),
                    (b"x-ratelimit-limit", str(decision.limit).encode()),
                    (b"x-ratelimit-remaining", b"0"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
