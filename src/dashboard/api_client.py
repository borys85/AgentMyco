"""HTTP-клиент для дашборда — один на все страницы.

Использует httpx синхронно (Streamlit работает в одном потоке).
Ключ и базовый URL берутся из session_state, вводит пользователь.
"""

from __future__ import annotations

from typing import Any

import httpx
import streamlit as st

from dashboard.i18n import lang


def _unavailable() -> str:
    if lang() == "en":
        return f"Server unavailable: {_base_url()}. Run `agentmyco` or check the URL."
    return f"Сервер недоступен: {_base_url()}. Запустите `agentmyco` или проверьте URL."


def _base_url() -> str:
    return st.session_state.get("api_base", "http://127.0.0.1:8000").rstrip("/")


def _admin_key() -> str:
    return st.session_state.get("admin_key", "")


def _headers() -> dict[str, str]:
    key = _admin_key()
    return {"X-API-Key": key, "Content-Type": "application/json"} if key else {}


def get(path: str, params: dict[str, Any] | None = None) -> Any:
    """GET-запрос к API. Возвращает JSON или None при ошибке."""
    try:
        r = httpx.get(f"{_base_url()}/api/v1{path}", headers=_headers(), params=params, timeout=15)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPStatusError as e:
        st.error(f"API error {e.response.status_code}: {e.response.text[:200]}")
    except httpx.ConnectError:
        st.error(_unavailable())
    return None


def post(path: str, json: dict[str, Any] | None = None) -> Any:
    """POST-запрос к API."""
    try:
        r = httpx.post(f"{_base_url()}/api/v1{path}", headers=_headers(), json=json, timeout=15)
        r.raise_for_status()
        return r.json()
    except httpx.HTTPStatusError as e:
        st.error(f"API error {e.response.status_code}: {e.response.text[:200]}")
    except httpx.ConnectError:
        st.error(_unavailable())
    return None


def health_check() -> dict[str, Any] | None:
    """Проверяет живость сервера и возвращает /health."""
    try:
        r = httpx.get(f"{_base_url()}/health", timeout=5)
        r.raise_for_status()
        return r.json()
    except Exception:
        return None
