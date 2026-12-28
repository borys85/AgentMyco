"""Страница задач: список, карточка, создание."""

from __future__ import annotations

from typing import Any

import pandas as pd
import streamlit as st

from dashboard.api_client import get, post
from dashboard.i18n import lang, tr


def render() -> None:
    st.title("📋 Tasks")

    tasks = get("/tasks")
    if not tasks:
        st.info(tr("Нет задач. Создайте задачу через форму ниже или API."))

    # --- Stats ---
    if tasks:
        by_status: dict[str, int] = {}
        for t in tasks:
            s = t.get("status", "unknown")
            by_status[s] = by_status.get(s, 0) + 1
        cols = st.columns(min(len(by_status), 5))
        for i, (status, count) in enumerate(sorted(by_status.items())):
            cols[i % len(cols)].metric(status, count)
        st.divider()

    # --- Submit form ---
    with st.expander(tr("➕ Создать задачу"), expanded=False):
        description = st.text_area(tr("Описание задачи"), placeholder=tr("Что нужно сделать..."))
        caps = st.text_input(
            tr("Required capabilities (через запятую)"), placeholder="code_review, testing"
        )
        priority = st.selectbox(
            "Priority", ["normal", "low", "high", "critical"], key="task_priority"
        )
        if st.button(tr("Отправить")) and description and caps:
            body: dict[str, Any] = {
                "description": description,
                "required_capabilities": [c.strip() for c in caps.split(",") if c.strip()],
                "priority": priority,
            }
            resp = post("/tasks/submit", body)
            if resp:
                tid = resp.get("id", "")
                if lang() == "en":
                    st.success(f"Task created: {tid}")
                else:
                    st.success(f"Задача создана: {tid}")
                st.rerun()

    # --- Table ---
    if tasks:
        st.subheader(tr("Список задач"))
        all_label = "All" if lang() == "en" else "Все"
        status_filter = st.selectbox(
            tr("Фильтр по статусу"),
            [all_label, "pending", "routed", "in_progress", "completed", "failed", "recommended"],
            key="task_status_filter",
        )
        filtered = (
            tasks
            if status_filter == all_label
            else [t for t in tasks if t.get("status") == status_filter]
        )

        rows = []
        for t in filtered:
            rows.append(
                {
                    "ID": t.get("id", ""),
                    "Status": _status_icon(t.get("status", "")) + " " + t.get("status", ""),
                    "Priority": t.get("priority", ""),
                    "Description": t.get("description", "")[:50],
                    "Submitted by": t.get("submitted_by", "")[:16],
                    "Assigned to": _assigned(t),
                    "Score": f"{t.get('match_score', 0):.2f}" if t.get("match_score") else "—",
                    "Created": str(t.get("created_at", ""))[:19],
                }
            )
        df = pd.DataFrame(rows)
        st.dataframe(df, use_container_width=True, hide_index=True)

        # --- Detail ---
        st.divider()
        task_ids = {t.get("id", ""): t for t in filtered}
        if task_ids:
            selected_id = st.selectbox(tr("Карточка задачи"), list(task_ids.keys()))
            task = task_ids.get(selected_id)
            if task:
                _render_task_card(task)


def _status_icon(status: str) -> str:
    icons = {
        "pending": "⏳",
        "routed": "🔀",
        "in_progress": "🔧",
        "completed": "✅",
        "failed": "❌",
        "recommended": "📋",
    }
    return icons.get(status, "❓")


def _assigned(task: dict[str, Any]) -> str:
    assignees = task.get("assignees", [])
    if assignees:
        return ", ".join(a[:16] for a in assignees[:3])
    return task.get("assigned_to", "—")[:16]


def _render_task_card(task: dict[str, Any]) -> None:
    col1, col2, col3 = st.columns(3)
    with col1:
        st.metric("Status", _status_icon(task.get("status", "")) + " " + task.get("status", ""))
        st.metric("Priority", task.get("priority", "—"))
    with col2:
        st.metric("Submitted by", task.get("submitted_by", "—")[:20])
        st.metric("Assigned to", _assigned(task))
    with col3:
        score = task.get("match_score")
        st.metric("Match score", f"{score:.2f}" if score else "—")
        st.metric("Created", str(task.get("created_at", ""))[:19])

    st.write("**Description:**", task.get("description", ""))
    if task.get("required_capabilities"):
        st.write("**Required capabilities:**", ", ".join(task["required_capabilities"]))
    if task.get("context_refs"):
        st.write("**Context refs:**", ", ".join(task["context_refs"]))
    if task.get("result"):
        st.write("**Result:**")
        st.json(task["result"])
