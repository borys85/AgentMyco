"""Страница агентов: список, discovery, карточка."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from dashboard.api_client import get
from dashboard.i18n import lang, tr


def render() -> None:
    st.title("🤖 Agents")

    agents = get("/agents")
    if not agents:
        st.info(
            tr(
                "Нет агентов. Запустите `python scripts/scenario_demo.py`\n"
                "или зарегистрируйте агента через API."
            )
        )
        return

    # --- Stats row ---
    active = sum(1 for a in agents if a.get("is_active"))
    total = len(agents)
    col1, col2, col3 = st.columns(3)
    col1.metric(tr("Всего агентов"), total)
    col2.metric(tr("Активных"), active)
    avg_load = sum(a.get("current_load", 0) for a in agents) / max(total, 1)
    col3.metric(tr("Средняя загрузка"), f"{avg_load:.1%}")

    st.divider()

    # --- Discovery ---
    with st.expander(tr("🔍 Discovery — найти агентов по capabilities"), expanded=False):
        caps_input = st.text_input(
            tr("Capabilities (через запятую)"),
            placeholder="ticket_analysis, sentiment_detection",
        )
        if caps_input and st.button(tr("Найти")):
            caps = [c.strip() for c in caps_input.split(",") if c.strip()]
            params = {"capabilities": caps}
            found = get("/agents/discover", params=params)
            if found:
                if lang() == "en":
                    st.success(f"Found: {len(found)} agents")
                else:
                    st.success(f"Найдено: {len(found)} агентов")
                for item in found:
                    agent = item.get("agent", {})
                    score = item.get("match_score", 0)
                    matched = item.get("matched_capabilities", [])
                    covered = "covered" if lang() == "en" else "покрыто"
                    st.markdown(
                        f"**{agent.get('name', '?')}** — score: {score:.2f}, "
                        f"{covered}: {', '.join(matched)}"
                    )
            else:
                st.warning(tr("Ни один агент не найден."))

    st.divider()

    # --- Table ---
    st.subheader(tr("Список агентов"))
    rows = []
    for a in agents:
        rows.append(
            {
                "ID": a.get("id", ""),
                "Name": a.get("name", ""),
                "Role": a.get("role", ""),
                "Status": "🟢" if a.get("is_active") else "🔴",
                "Load": f"{a.get('current_load', 0):.0%}",
                "Capabilities": ", ".join(a.get("capabilities", [])),
                "Last heartbeat": str(a.get("last_heartbeat", ""))[:19],
            }
        )
    df = pd.DataFrame(rows)
    st.dataframe(df, use_container_width=True, hide_index=True)

    # --- Agent detail ---
    st.divider()
    agent_names = {a.get("name", ""): a.get("id", "") for a in agents}
    if agent_names:
        selected_name = st.selectbox(tr("Карточка агента"), list(agent_names.keys()))
        agent_id = agent_names[selected_name]
        agent_data = get(f"/agents/{agent_id}")
        if agent_data:
            _render_agent_card(agent_data)


def _render_agent_card(agent: dict[str, Any]) -> None:
    col1, col2 = st.columns(2)
    with col1:
        st.metric("Status", "🟢 Active" if agent.get("is_active") else "🔴 Inactive")
        st.metric("Role", agent.get("role", "—"))
        st.metric("Load", f"{agent.get('current_load', 0):.0%}")
    with col2:
        st.metric("ID", agent.get("id", "—")[:16])
        st.metric("Created", str(agent.get("created_at", ""))[:19])
        st.metric("Heartbeat", str(agent.get("last_heartbeat", ""))[:19])

    if agent.get("capabilities"):
        st.write("**Capabilities:**", ", ".join(agent["capabilities"]))
    if agent.get("description"):
        st.write("**Description:**", agent["description"])
    if agent.get("extra_metadata"):
        st.json(agent["extra_metadata"])
