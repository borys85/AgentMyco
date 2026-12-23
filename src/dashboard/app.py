"""AgentMyco Dashboard — Streamlit UI.

Запуск:
    streamlit run src/dashboard/app.py

Перед запуском поднимите API-сервер:
    agentmyco   # или uvicorn agentmyco.main:app --reload
"""

from __future__ import annotations

import streamlit as st

from dashboard.i18n import lang, tr

# --- Page config (must be first st call) ---
st.set_page_config(
    page_title="AgentMyco Dashboard",
    page_icon="🤖",
    layout="wide",
    initial_sidebar_state="expanded",
)


def _init_session_state() -> None:
    defaults = {
        "api_base": "http://127.0.0.1:8000",
        "admin_key": "am_admin_demo-key",
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


_init_session_state()

#: Разделы дашборда в порядке навигации.
PAGES = ["🚨 Incident", "🤖 Agents", "📚 Context", "📋 Tasks", "📜 Audit"]


def _initial_page() -> int:
    """Индекс раздела из ``?page=`` — прямая ссылка на экран.

    Нужен для съёмки и демонстраций: каждый экран открывается отдельным
    адресом (``?page=agents``) без ручных кликов по навигации.
    """
    requested = (st.query_params.get("page") or "").strip().lower()
    for index, page in enumerate(PAGES):
        if requested and requested in page.lower():
            return index
    return 0


def _sidebar() -> None:
    with st.sidebar:
        st.title(tr("⚙️ Настройки"))

        api_base = st.text_input(
            "API Base URL",
            value=st.session_state.get("api_base", "http://127.0.0.1:8000"),
            help=tr("Адрес запущенного сервера AgentMyco"),
        )
        if api_base:
            st.session_state["api_base"] = api_base.rstrip("/")

        admin_key = st.text_input(
            "Admin API Key",
            value=st.session_state.get("admin_key", "am_admin_demo-key"),
            type="password",
            help=tr("Bootstrap-ключ администратора (X-API-Key)"),
        )
        st.session_state["admin_key"] = admin_key

        st.divider()

        # Health check
        from dashboard.api_client import health_check

        health = health_check()
        if health:
            backend = health.get("embedding_backend", "?")
            store = health.get("vector_store", "?")
            if lang() == "en":
                st.success(f"Server: {health.get('status', '?')} v{health.get('version', '?')}")
                st.caption(f"Vector: {store} | Embedder: {backend}")
            else:
                st.success(f"Сервер: {health.get('status', '?')} v{health.get('version', '?')}")
                st.caption(f"Вектор: {store} | Эмбеддер: {backend}")
        else:
            st.error(
                tr("Сервер недоступен. Запустите `agentmyco` или `uvicorn agentmyco.main:app`.")
            )

        st.divider()

        # Navigation
        page = st.radio(
            tr("Навигация"),
            PAGES,
            index=_initial_page(),
            label_visibility="collapsed",
        )

    return page


def main() -> None:
    page = _sidebar()

    if page == "🚨 Incident":
        from dashboard.incident import render

        render()
    elif page == "🤖 Agents":
        from dashboard.agents import render

        render()
    elif page == "📚 Context":
        from dashboard.context import render

        render()
    elif page == "📋 Tasks":
        from dashboard.tasks import render

        render()
    elif page == "📜 Audit":
        from dashboard.audit import render

        render()


if __name__ == "__main__":
    main()
