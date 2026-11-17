"""Страница контекста: поиск, публикация, карточка."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from dashboard.api_client import get, post


def render() -> None:
    st.title("📚 Shared Context")

    # --- Semantic search ---
    st.subheader("🔍 Семантический поиск")
    col1, col2 = st.columns([4, 1])
    with col1:
        query = st.text_input(
            "Запрос",
            placeholder="опишите проблему своими словами...",
            key="ctx_query",
        )
    with col2:
        st.write("")
        st.write("")
        n_results = st.number_input("Top-K", min_value=1, max_value=50, value=5, key="ctx_topk")

    if query and st.button("Найти", key="ctx_search_btn"):
        result = post("/context/query", {"query": query, "n_results": int(n_results)})
        if result:
            hits = result.get("hits", [])
            examined = result.get("examined", 0)
            st.success(f"Найдено: {len(hits)} из {examined} просмотренных")
            for hit in hits:
                _render_hit(hit)
        st.divider()

    # --- Publish form ---
    with st.expander("📝 Опубликовать контекст", expanded=False):
        content = st.text_area("Содержание", height=100, placeholder="Опишите контекст...")
        col1, col2, col3 = st.columns(3)
        with col1:
            priority = st.selectbox("Priority", ["normal", "low", "high", "critical"])
        with col2:
            category = st.text_input("Category", placeholder="support, infra...")
        with col3:
            access = st.text_input("Access control", placeholder="*, agent_id", value="*")
        if st.button("Опубликовать") and content:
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
                st.success(f"Опубликован контекст: {resp.get('id', '')}")
                st.rerun()

    st.divider()

    # --- Recent context (history by agent) ---
    st.subheader("История контекста агента")
    agents = get("/agents")
    if agents:
        agent_names = {a.get("name", ""): a.get("id", "") for a in agents}
        if agent_names:
            selected = st.selectbox("Агент", list(agent_names.keys()), key="ctx_agent_select")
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
                st.info("У этого агента пока нет контекста.")


def _render_hit(hit: dict[str, Any]) -> None:
    distance = hit.get("distance", 1)
    color = "🟢" if distance < 0.4 else "🟡" if distance < 0.7 else "🔴"
    st.markdown(f"{color} **dist={distance:.3f}** — {hit.get('content', '')[:100]}")
    if hit.get("metadata"):
        with st.expander("metadata", expanded=False):
            st.json(hit["metadata"])
