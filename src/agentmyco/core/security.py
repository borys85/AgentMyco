"""Безопасность: генерация и проверка API-ключей агентов.

Каждому агенту выдаётся ключ вида ``am_<agent_id>_<secret>``. В БД хранится
только SHA-256 хеш секрета, поэтому дамп таблицы не раскрывает ключи.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field

from agentmyco.core.exceptions import Unauthorized

KEY_PREFIX = "am"
SECRET_BYTES = 24


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def issue_credentials(agent_id: str) -> tuple[str, str]:
    """Возвращает ``(api_key, secret_hash)`` для хранения в БД."""

    secret = secrets.token_hex(SECRET_BYTES)
    return f"{KEY_PREFIX}_{agent_id}_{secret}", hash_secret(secret)


def parse_api_key(api_key: str) -> tuple[str, str]:
    """Разбирает ключ на ``(agent_id, secret)``.

    Секрет — hex-строка без подчёркиваний, поэтому ключ разделяется по последнему
    ``_``: ``agent_id`` сам содержит подчёркивания (``agt_<hex>``). Сам по себе
    ``agent_id`` — не секрет, он лишь подсказка для поиска записи; подлинность
    подтверждается сравнением хеша секрета.
    """

    body = api_key.removeprefix(f"{KEY_PREFIX}_")
    agent_id, _, secret = body.rpartition("_")
    if not agent_id or not secret:
        raise Unauthorized("Некорректный формат API-ключа")
    return agent_id, secret


@dataclass(slots=True)
class Principal:
    """Аутентифицированный вызывающий (агент или сервисный администратор)."""

    agent_id: str
    name: str
    permissions: set[str] = field(default_factory=set)
    role: str = "worker"
    is_admin: bool = False

    def can(self, permission: str) -> bool:
        return self.is_admin or permission in self.permissions
