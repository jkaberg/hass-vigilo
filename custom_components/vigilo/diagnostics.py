"""Diagnostics: structure and counts only, no personal data or tokens."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import VigiloConfigEntry


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: VigiloConfigEntry) -> dict[str, Any]:
    """Counts per child and coordinator health. Children are numbered, not named."""
    coordinator = entry.runtime_data
    timetable = coordinator.timetable
    lessons = (timetable.data if timetable else None) or {}
    children = []
    for n, (child_id, data) in enumerate((coordinator.data or {}).items(), start=1):
        child = data.get("child") or {}
        children.append(
            {
                "child": n,
                "type": child.get("type"),
                "organizational_units": len(child.get("organizationalUnits") or []),
                "meetings": len(data.get("meetings") or []),
                "registrations": len(data.get("registrations") or []),
                "threads": len(data.get("threads") or []),
                "news": len(data.get("news") or []),
                "news_types": sorted({i.get("type") for i in data.get("news") or [] if i.get("type")}),
                "unread_messages": data.get("unread_messages"),
                "unread_news": data.get("unread_news"),
                "unread_absences": data.get("unread_absences"),
                "lessons": len(lessons[child_id]) if child_id in lessons else None,
            }
        )
    return {
        "entry": {"version": entry.version, "options": dict(entry.options), "data_keys": sorted(entry.data)},
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "update_interval": str(coordinator.update_interval),
            "failing_sections": sorted(coordinator._failing),
        },
        "timetable": {
            "last_update_success": timetable.last_update_success if timetable else None,
            "update_interval": str(timetable.update_interval) if timetable else None,
            "weeks": timetable.weeks if timetable else None,
        },
        "children": children,
    }
