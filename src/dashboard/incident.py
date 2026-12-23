"""TechStore incident screen: timeline of INC-2026-1118 (10:00 → 10:25).

Data sources: event bus (incident storyline) + audit log (agent actions) +
investigation context. The seed places these records in a fixed window
(``agentmyco.seed.incident_time``), so the screen works without hardcoding
timestamps: the window boundaries are derived from the incident events.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pandas as pd
import plotly.express as px
import streamlit as st

from dashboard.api_client import get
from dashboard.i18n import lang, tr

#: Incident ID — matches the seed storyline (``agentmyco.seed.INCIDENT_ID``).
INCIDENT_ID = "INC-2026-1118"

#: Timeline bar length: audit actions are point-in-time, and a one-minute
#: bar looks better on the chart than zero length.
BAR_DURATION = timedelta(minutes=1)

#: Action labels for the legend (Russian).
ACTION_LABELS = {
    "context.publish": "Context published",
    "task.submit": "Task created",
    "task.route": "Task routed",
    "task.result": "Task result",
    "event.publish": "Event on the bus",
}

#: Milestones: topic -> KPI caption (Russian).
MILESTONE_TOPICS = {
    "incident.opened": "Инцидент зарегистрирован",
    "incident.detected": "Аномалия обнаружена",
    "sla.warning": "Предупреждение SLA",
    "task.routed": "Первый ответ",
    "task.completed": "Инцидент локализован",
    "incident.resolved": "Инцидент закрыт",
}


def parse_time(value: Any) -> datetime | None:
    """ISO-строка API -> naive datetime; None если формат неизвестен."""
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def incident_events(
    events: list[dict[str, Any]], incident_id: str = INCIDENT_ID
) -> list[dict[str, Any]]:
    """Only events whose payload mentions the incident (all 6 from the seed)."""
    return [
        event for event in events if (event.get("payload") or {}).get("incident") == incident_id
    ]


def incident_window(events: list[dict]) -> tuple[datetime, datetime] | None:
    """Window [min..max] by incident event time; None if there are no events."""
    times = [parse_time(event.get("created_at")) for event in events]
    stamps = [stamp for stamp in times if stamp is not None]
    if not stamps:
        return None
    return min(stamps), max(stamps)


def audit_in_window(logs: list[dict], window: tuple[datetime, datetime]) -> list[dict]:
    """Audit entries within the incident window (inclusive)."""
    start, end = window
    kept = []
    for entry in logs:
        stamp = parse_time(entry.get("created_at"))
        if stamp is not None and start <= stamp <= end:
            kept.append(entry)
    return kept


def timeline_frame(logs: list[dict], agents: dict[str, str]) -> tuple[pd.DataFrame, dict[str, int]]:
    """DataFrame for px.timeline: rows x minutes x agents.

    Returns the frame and counts by action — for KPIs.
    """

    rows = []
    by_action: dict[str, int] = {}
    for entry in logs:
        action = entry.get("action", "")
        stamp = parse_time(entry.get("created_at"))
        if stamp is None or action not in ACTION_LABELS:
            continue
        agent_name = agents.get(entry.get("agent_id") or "", tr("Система"))
        rows.append(
            {
                "Start": stamp,
                "Finish": stamp + BAR_DURATION,
                "Agent": agent_name,
                "Действие": ACTION_LABELS[action],
                "Метка": _describe(entry, agent_name),
                "Время": stamp,
            }
        )
        by_action[action] = by_action.get(action, 0) + 1
    frame = pd.DataFrame(rows)
    if not frame.empty:
        frame = frame.sort_values("Start").reset_index(drop=True)
    return frame, by_action


def _describe(entry: dict, agent_name: str) -> str:
    """Timeline row label: who, what, and with what outcome."""
    action = entry.get("action", "")
    detail = entry.get("detail") or {}
    if action == "event.publish" and detail.get("topic"):
        topic = detail["topic"]
        return f"{agent_name}: {tr(MILESTONE_TOPICS.get(topic, topic))}"
    if action == "task.route" and detail.get("match_score") is not None:
        label = "routing" if lang() == "en" else "маршрутизация"
        return f"{agent_name}: {label} (match {detail['match_score']:.2f})"
    if action == "context.publish" and detail.get("category"):
        if lang() == "en":
            return f"{agent_name}: context '{detail['category']}'"
        return f"{agent_name}: контекст «{detail['category']}»"
    return f"{agent_name}: {ACTION_LABELS.get(action, action)}"


def milestones_table(events: list[dict]) -> pd.DataFrame:
    """SLA table: milestone -> time (by incident events)."""
    rows = []
    for event in sorted(events, key=lambda e: str(e.get("created_at", ""))):
        topic = event.get("topic", "")
        caption = MILESTONE_TOPICS.get(topic)
        if caption is None:
            continue
        stamp = parse_time(event.get("created_at"))
        rows.append(
            {
                tr("Веха"): tr(caption),
                tr("Время"): stamp.strftime("%H:%M") if stamp else "—",
                tr("Топик"): topic,
            }
        )
    return pd.DataFrame(rows)


def render() -> None:
    st.title(tr("🚨 Инцидент TechStore"))
    if lang() == "en":
        st.caption(f"Timeline `{INCIDENT_ID}`: delivery complaint surge investigated by agents.")
    else:
        st.caption(f"Хроника `{INCIDENT_ID}`: всплеск жалоб на доставку, расследованной агентами.")

    events_raw = get("/events", params={"limit": 500})
    if events_raw is None:
        return
    events = incident_events(events_raw)
    window = incident_window(events)
    if not events or window is None:
        st.warning(tr("Событий инцидента нет — выполните наполнение: `python scripts/seed.py`."))
        return

    logs_raw = get("/audit/logs", params={"limit": 1000})
    agents_raw = get("/agents") or []
    agents = {a.get("id", ""): a.get("name", "") for a in agents_raw}
    window_logs = audit_in_window(logs_raw or [], window)
    frame, by_action = timeline_frame(window_logs, agents)

    # --- KPI ---
    opened = next((e for e in events if e.get("topic") == "incident.opened"), None)
    payload = (opened or {}).get("payload") or {}
    duration = (window[1] - window[0]).total_seconds() / 60
    col1, col2, col3, col4 = st.columns(4)
    col1.metric(tr("Пострадало заказов"), payload.get("orders", "—"))
    duration_label = f"{duration:.0f} min" if lang() == "en" else f"{duration:.0f} мин"
    col2.metric(tr("Длительность"), duration_label)
    col3.metric(tr("Событий в шине"), len(events))
    col4.metric(tr("Действий агентов"), len(window_logs))
    window_label = "Incident window" if lang() == "en" else "Окно инцидента"
    st.caption(f"{window_label}: {window[0]:%H:%M} → {window[1]:%H:%M} " f"{window[0]:%d.%m.%Y}")

    # --- Timeline ---
    st.subheader(tr("Хроника"))
    if frame.empty:
        st.info(tr("Нет действий агентов в окне инцидента — перезапустите seed."))
    else:
        fig = px.timeline(
            frame,
            x_start="Start",
            x_end="Finish",
            y="Agent",
            color="Действие",
            hover_name="Метка",
            color_discrete_map={
                "Context published": "#8e44ad",
                "Task created": "#2980b9",
                "Task routed": "#f39c12",
                "Task result": "#27ae60",
                "Event on the bus": "#c0392b",
            },
        )
        fig.update_yaxes(autorange="reversed")
        fig.update_layout(
            height=360,
            margin={"l": 10, "r": 10, "t": 30, "b": 10},
            legend_title="",
            xaxis_title=None,
            yaxis_title=None,
        )
        st.plotly_chart(fig, use_container_width=True)

    # --- Milestones and context ---
    left, right = st.columns(2)
    with left:
        st.subheader(tr("Контрольные точки SLA"))
        st.dataframe(milestones_table(events), use_container_width=True, hide_index=True)
    with right:
        st.subheader(tr("Контекст расследования"))
        context_logs = [e for e in window_logs if e.get("action") == "context.publish"]
        for entry in context_logs:
            record = get(f"/context/{entry.get('resource_id')}")
            if not record:
                continue
            stamp = parse_time(record.get("created_at"))
            agent_name = agents.get(record.get("agent_id", ""), "")
            st.markdown(
                f"**{stamp:%H:%M} · {agent_name}**\n\n" f"{record.get('content', '')[:220]}…"
            )
