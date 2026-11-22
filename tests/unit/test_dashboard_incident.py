"""Хелперы экрана инцидента: чистые функции без БД и Streamlit-рантайма."""

from __future__ import annotations

from datetime import datetime

from dashboard.incident import (
    INCIDENT_ID,
    audit_in_window,
    incident_events,
    incident_window,
    milestones_table,
    parse_time,
    timeline_frame,
)


def _event(topic: str, minute: int, **payload: object) -> dict:
    return {
        "id": f"evt_{topic}",
        "topic": topic,
        "created_at": datetime(2026, 11, 18, 10, minute).isoformat(),
        "payload": {"incident": INCIDENT_ID, **payload},
    }


def test_parse_time_accepts_iso_and_datetime() -> None:
    stamp = datetime(2026, 11, 18, 10, 25)
    assert parse_time(stamp.isoformat()) == stamp
    assert parse_time(stamp) == stamp
    assert parse_time(None) is None
    assert parse_time("не дата") is None


def test_incident_events_filters_by_payload() -> None:
    events = [
        _event("incident.opened", 0),
        {"id": "evt_other", "topic": "x", "created_at": "2026-11-18T10:00:00", "payload": {}},
    ]
    kept = incident_events(events)
    assert [e["topic"] for e in kept] == ["incident.opened"]


def test_incident_window_and_audit_filter() -> None:
    events = [_event("incident.opened", 0), _event("incident.resolved", 25)]
    window = incident_window(events)
    assert window is not None
    assert window[0] == datetime(2026, 11, 18, 10, 0)
    assert window[1] == datetime(2026, 11, 18, 10, 25)

    logs = [
        {"action": "task.submit", "created_at": datetime(2026, 11, 18, 10, 4).isoformat()},
        {"action": "task.submit", "created_at": datetime(2026, 11, 18, 9, 59).isoformat()},
        {"action": "task.submit", "created_at": datetime(2026, 11, 22, 12, 0).isoformat()},
    ]
    kept = audit_in_window(logs, window)
    assert len(kept) == 1


def test_timeline_frame_groups_actions_and_counts() -> None:
    logs = [
        {
            "action": "event.publish",
            "agent_id": "agt_1",
            "created_at": datetime(2026, 11, 18, 10, 0).isoformat(),
            "detail": {"topic": "incident.opened"},
        },
        {
            "action": "task.result",
            "agent_id": "agt_2",
            "created_at": datetime(2026, 11, 18, 10, 12).isoformat(),
            "detail": {},
        },
        # Регламентные действия не участвуют в хронике инцидента.
        {"action": "agent.register", "agent_id": "agt_1", "created_at": "2026-11-18T10:05:00"},
    ]
    frame, by_action = timeline_frame(logs, {"agt_1": "Coordinator", "agt_2": "Support Agent"})
    assert len(frame) == 2
    assert frame.iloc[0]["Метка"] == "Coordinator: Инцидент зарегистрирован"
    assert frame.iloc[1]["Agent"] == "Support Agent"
    assert by_action == {"event.publish": 1, "task.result": 1}


def test_timeline_frame_falls_back_to_system_agent() -> None:
    logs = [
        {
            "action": "task.route",
            "agent_id": None,
            "created_at": datetime(2026, 11, 18, 10, 4).isoformat(),
            "detail": {"match_score": 0.87},
        }
    ]
    frame, _ = timeline_frame(logs, {})
    assert frame.iloc[0]["Метка"] == "Система: маршрутизация (match 0.87)"


def test_milestones_table_covers_sla_points() -> None:
    events = [
        _event("incident.resolved", 25),
        _event("incident.opened", 0),
        _event("task.routed", 4),
    ]
    table = milestones_table(events)
    assert list(table["Время"]) == ["10:00", "10:04", "10:25"]
    assert "Инцидент закрыт" in list(table["Веха"])
