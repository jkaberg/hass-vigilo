"""One calendar per child: meeting times and registration deadlines."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import VigiloConfigEntry, VigiloCoordinator
from .entity import VigiloChildEntity

PARALLEL_UPDATES = 0

DEADLINE_PREFIX = "Svarfrist: "
DEADLINE_LENGTH = timedelta(minutes=15)


async def async_setup_entry(
    hass: HomeAssistant, entry: VigiloConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add a calendar for each child, including children who appear later."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    def _add_new() -> None:
        new = [child_id for child_id in coordinator.data if child_id not in known]
        known.update(new)
        async_add_entities(VigiloCalendar(coordinator, child_id) for child_id in new)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


def _time(value: Any) -> datetime | None:
    """Parse an ISO-8601 UTC string into an aware datetime."""
    if not isinstance(value, str) or not value:
        return None
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.UTC)
    return parsed


def _join(*parts: Any) -> str | None:
    text = "\n\n".join(p.strip() for p in parts if isinstance(p, str) and p.strip())
    return text or None


def _deadline_event(uid: str, title: str, deadline: datetime, description: str | None) -> CalendarEvent:
    return CalendarEvent(
        start=deadline,
        end=deadline + DEADLINE_LENGTH,
        summary=f"{DEADLINE_PREFIX}{title}",
        description=description,
        uid=uid,
    )


def meeting_events(meeting: dict[str, Any]) -> list[CalendarEvent]:
    """The chosen (or only) slot of a meeting, else its reply deadline."""
    title = meeting.get("title") or "Møte"
    description = _join(meeting.get("description"), meeting.get("organizationalUnitName"))
    occurrences = [o for o in meeting.get("meetingOccurrences") or [] if isinstance(o, dict)]
    reply = meeting.get("reply") if isinstance(meeting.get("reply"), dict) else None

    chosen: dict[str, Any] | None = None
    if reply and reply.get("meetingOccurrenceId"):
        chosen = next((o for o in occurrences if o.get("meetingOccurrenceId") == reply["meetingOccurrenceId"]), None)
    elif len(occurrences) == 1:
        chosen = occurrences[0]

    if chosen is not None:
        start, end = _time(chosen.get("startTime")), _time(chosen.get("endTime"))
        if start is None:
            return []
        if end is None or end <= start:
            end = start + timedelta(hours=1)
        return [
            CalendarEvent(
                start=start,
                end=end,
                summary=title,
                description=description,
                location=meeting.get("location") or None,
                uid=chosen.get("meetingOccurrenceId") or f"{meeting.get('id')}-meeting",
            )
        ]

    if reply is None and (deadline := _time(meeting.get("registrationDeadline"))):
        return [_deadline_event(f"{meeting.get('id')}-deadline", title, deadline, description)]
    return []


def registration_events(registration: dict[str, Any]) -> list[CalendarEvent]:
    """The reply deadline of a registration form."""
    deadline = _time(registration.get("registrationDeadline"))
    if deadline is None or not registration.get("id"):
        return []
    title = registration.get("title") or "Påmelding"
    return [_deadline_event(registration["id"], title, deadline, _join(registration.get("description")))]


def child_events(data: dict[str, Any]) -> list[CalendarEvent]:
    """All events for one child, sorted by start."""
    events = [e for m in data.get("meetings", []) for e in meeting_events(m)]
    events += [e for r in data.get("registrations", []) for e in registration_events(r)]
    return sorted(events, key=lambda e: e.start_datetime_local)


class VigiloCalendar(VigiloChildEntity, CalendarEntity):
    """Meetings and deadlines for one child."""

    _attr_name = None

    def __init__(self, coordinator: VigiloCoordinator, child_id: str) -> None:
        super().__init__(coordinator, child_id, None)

    def _events(self) -> list[CalendarEvent]:
        return child_events(self.child_data) if self.child_data else []

    @property
    def event(self) -> CalendarEvent | None:
        """The ongoing or next upcoming event."""
        now = dt_util.now()
        return next((e for e in self._events() if e.end_datetime_local > now), None)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Events overlapping the window."""
        return [e for e in self._events() if e.start_datetime_local < end_date and e.end_datetime_local > start_date]
