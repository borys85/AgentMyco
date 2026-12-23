"""Страница контекста: поиск, публикация, карточка."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from dashboard.api_client import get, post
from dashboard.i18n import lang, tr


def render() -> None:
    st.title("📚 Shared Context")

    # --- Semantic search ---
    st.subheader(tr("🔍 Семантический поиск"))

    # Прямая ссылка ?q=... подставляет запрос и сразу показывает результаты —
    # так экран поиска открывается без ручного ввода (демо и съёмка).
    preset_query = st.query_params.get("q", "")

    # Форма вместо пары «поле + кнопка»: обычный text_input применяет значение
    # только по Enter, и до этого кнопка поиска не отрисовывается вовсе — в кадре
    # остаётся поле с подсказкой «Press Enter to apply». Форма отправляет запрос
    # кликом по кнопке, без клавиатуры.
    with st.form("ctx_search_form", border=False):
        col1, col2, col3 = st.columns([4, 1, 1])
        with col1:
            query = st.text_input(
                tr("Запрос"),
                value=preset_query,
                placeholder=tr("опишите проблему своими словами..."),
                key="ctx_query",
            )
        with col2:
            n_results = st.number_input("Top-K", min_value=1, max_value=50, value=5, key="ctx_topk")
        with col3:
            st.write("")
            st.write("")
            submitted = st.form_submit_button(tr("Найти"), use_container_width=True)

    if (submitted or (preset_query and query == preset_query)) and query:
        result = post("/context/query", {"query": query, "n_results": int(n_results)})
        if result:
            hits = result.get("hits", [])
            examined = result.get("examined", 0)
            if lang() == "en":
                st.success(f"Found: {len(hits)} of {examined} examined")
            else:
                st.success(f"Найдено: {len(hits)} из {examined} просмотренных")
            for hit in hits:
                _render_hit(hit)
        st.divider()

    # --- Publish form ---
    with st.expander(tr("📝 Опубликовать контекст"), expanded=False):
        content = st.text_area(tr("Содержание"), height=100, placeholder=tr("Опишите контекст..."))
        col1, col2, col3 = st.columns(3)
        with col1:
            priority = st.selectbox("Priority", ["normal", "low", "high", "critical"])
        with col2:
            category = st.text_input("Category", placeholder="support, infra...")
        with col3:
            access = st.text_input("Access control", placeholder="*, agent_id", value="*")
        if st.button(tr("Опубликовать")) and content:
            body: dict[str, Any] = {
                "content": content,
                "priority": priority,
            }
            if category:
                body["category"] = category
            access_list = [a.strip() for a in access.split(",") if a.strip()]
            body["access_control"] = access_list or ["*"]
            resp = post("/context/publish", body)
            if resp:
                if lang() == "en":
                    st.success(f"Context published: {resp.get('id', '')}")
                else:
                    st.success(f"Опубликован контекст: {resp.get('id', '')}")
                st.rerun()

    st.divider()

    # --- Recent context (history by agent) ---
    st.subheader(tr("История контекста агента"))
    agents = get("/agents")
    if agents:
        agent_names = {a.get("name", ""): a.get("id", "") for a in agents}
        if agent_names:
            selected = st.selectbox(tr("Агент"), list(agent_names.keys()), key="ctx_agent_select")
            agent_id = agent_names[selected]
            history = get(f"/context/history/{agent_id}")
            if history:
                rows = []
                for ctx in history:
                    rows.append(
                        {
                            "ID": ctx.get("id", ""),
                            "Priority": ctx.get("priority", ""),
                            "Content": ctx.get("content", "")[:60],
                            "Category": ctx.get("category", ""),
                            "Version": ctx.get("version", ""),
                            "Created": str(ctx.get("created_at", ""))[:19],
                            "Expires": (
                                str(ctx.get("expires_at", ""))[:19]
                                if ctx.get("expires_at")
                                else "∞"
                            ),
                        }
                    )
                df = pd.DataFrame(rows)
                st.dataframe(df, use_container_width=True, hide_index=True)
            else:
                st.info(tr("У этого агента пока нет контекста."))


def _render_hit(hit: dict[str, Any]) -> None:
    distance = hit.get("distance", 1)
    color = "🟢" if distance < 0.4 else "🟡" if distance < 0.7 else "🔴"
    st.markdown(f"{color} **dist={distance:.3f}** — {hit.get('content', '')[:100]}")
    if hit.get("metadata"):
        with st.expander("metadata", expanded=False):
            st.json(hit["metadata"])
