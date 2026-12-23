"""Страница аудита: журнал, фильтры, экспорт CSV/JSON."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from dashboard.api_client import get
from dashboard.i18n import lang, tr


def render() -> None:
    st.title("📜 Audit Trail")

    # --- Filters ---
    st.subheader(tr("Фильтры"))
    col1, col2, col3 = st.columns(3)
    with col1:
        agent_filter = st.text_input("Agent ID", placeholder="agt_...", key="audit_agent")
    with col2:
        action_filter = st.text_input("Action", placeholder="context.publish", key="audit_action")
    with col3:
        limit = st.number_input("Limit", min_value=1, max_value=1000, value=200, key="audit_limit")

    # --- Fetch ---
    params: dict[str, Any] = {"limit": int(limit)}
    if agent_filter:
        params["agent_id"] = agent_filter
    if action_filter:
        params["action"] = action_filter

    logs = get("/audit/logs", params=params)

    # --- Export buttons ---
    col1, col2 = st.columns(2)
    with col1:
        if logs:
            csv_data = _to_csv(logs)
            st.download_button(
                tr("📥 Скачать CSV"),
                data=csv_data,
                file_name="audit_logs.csv",
                mime="text/csv",
            )
    with col2:
        if logs:
            import json

            json_data = json.dumps(logs, ensure_ascii=False, indent=2)
            st.download_button(
                tr("📥 Скачать JSON"),
                data=json_data,
                file_name="audit_logs.json",
                mime="application/json",
            )

    st.divider()

    # --- Table ---
    if logs:
        if lang() == "en":
            st.subheader(f"Log ({len(logs)} entries)")
        else:
            st.subheader(f"Журнал ({len(logs)} записей)")
        rows = []
        for entry in logs:
            rows.append(
                {
                    "Time": str(entry.get("created_at", ""))[:19],
                    "Agent": entry.get("agent_id", "—")[:16] if entry.get("agent_id") else "—",
                    "Action": entry.get("action", ""),
                    "Resource": (
                        f"{entry.get('resource_type', '')}:{entry.get('resource_id', '')}"
                        if entry.get("resource_type")
                        else "—"
                    ),
                    "Outcome": entry.get("outcome", ""),
                    "Detail": str(entry.get("detail", ""))[:60],
                }
            )
        df = pd.DataFrame(rows)
        st.dataframe(df, use_container_width=True, hide_index=True)

        # --- Detail expand ---
        st.divider()
        st.subheader(tr("Детали записи"))

        def _format_log_label(index: int) -> str:
            entry = logs[index]
            time_str = str(entry.get("created_at", ""))[:19]
            action = entry.get("action", "")
            outcome = entry.get("outcome", "")
            return f"{time_str}  {action}  {outcome}"

        selected_idx = st.selectbox(
            tr("Выберите запись"),
            range(len(logs)),
            format_func=_format_log_label,
            key="audit_detail_select",
        )
        if logs:
            entry = logs[selected_idx]
            col1, col2 = st.columns(2)
            with col1:
                st.metric("Action", entry.get("action", "—"))
                st.metric(
                    "Agent", entry.get("agent_id", "—")[:20] if entry.get("agent_id") else "—"
                )
                st.metric("Outcome", entry.get("outcome", "—"))
            with col2:
                st.metric(
                    "Resource",
                    (
                        f"{entry.get('resource_type', '')}:{entry.get('resource_id', '')}"
                        if entry.get("resource_type")
                        else "—"
                    ),
                )
                st.metric("Time", str(entry.get("created_at", ""))[:19])
                st.metric("ID", entry.get("id", "—")[:20])
            if entry.get("detail"):
                st.json(entry["detail"])
    else:
        st.info(tr("Нет записей аудита."))


def _to_csv(logs: list[dict[str, Any]]) -> str:
    """Конвертирует список словарей в CSV-строку."""
    import csv
    import io

    if not logs:
        return ""
    buffer = io.StringIO()
    fieldnames = list(logs[0].keys())
    writer = csv.DictWriter(buffer, fieldnames=fieldnames)
    writer.writeheader()
    for row in logs:
        flat = {}
        for k, v in row.items():
            if isinstance(v, dict):
                import json

                flat[k] = json.dumps(v, ensure_ascii=False)
            else:
                flat[k] = v
        writer.writerow(flat)
    return buffer.getvalue()
