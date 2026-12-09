"""Calendars per child: meetings and deadlines, and for school children the timetable."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .coordinator import VigiloConfigEntry, VigiloCoordinator, VigiloTimetableCoordinator
from .entity import VigiloChildEntity, child_device_info

PARALLEL_UPDATES = 0

DEADLINE_PREFIX = "Svarfrist: "
DEADLINE_LENGTH = timedelta(minutes=15)


async def async_setup_entry(
    hass: HomeAssistant, entry: VigiloConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add a calendar for each child and a timetable for each child with lessons, also later ones."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    def _add_new() -> None:
        new = [child_id for child_id in coordinator.data if child_id not in known]
        known.update(new)
        async_add_entities(VigiloCalendar(coordinator, child_id) for child_id in new)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))

    timetable = coordinator.timetable
    if timetable is None:
        return
    known_timetables: set[str] = set()

    def _add_new_timetables() -> None:
        # Only children with lessons: a kindergarten child can already have a school unit.
        new = [
            child_id
            for child_id, lessons in (timetable.data or {}).items()
            if lessons and child_id not in known_timetables and child_id in coordinator.data
        ]
        known_timetables.update(new)
        async_add_entities(VigiloTimetableCalendar(timetable, coordinator, child_id) for child_id in new)

    _add_new_timetables()
    # Also what keeps the timetable polling: a coordinator without listeners does not.
    entry.async_on_unload(timetable.async_add_listener(_add_new_timetables))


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


def lesson_event(lesson: dict[str, Any]) -> CalendarEvent | None:
    """One lesson. Its times are local school time, which is taken to be Home Assistant's."""
    try:
        day = date.fromisoformat(lesson["date"])
    except (KeyError, TypeError, ValueError):
        return None
    start_time = dt_util.parse_time(lesson.get("startTime") or "")
    end_time = dt_util.parse_time(lesson.get("endTime") or "")
    if start_time is None:
        return None
    tz = dt_util.get_default_time_zone()
    start = datetime.combine(day, start_time, tz)
    end = datetime.combine(day, end_time, tz) if end_time is not None else None
    if end is None or end <= start:
        minutes = lesson.get("duration")
        end = start + timedelta(minutes=minutes if isinstance(minutes, int) and minutes > 0 else 45)
    subject = lesson.get("subject") if isinstance(lesson.get("subject"), dict) else {}
    group = lesson.get("group") if isinstance(lesson.get("group"), dict) else {}
    return CalendarEvent(
        start=start,
        end=end,
        summary=subject.get("name") or subject.get("shortName") or "Undervisning",
        description=group.get("name") or None,
        uid=f"{lesson.get('id')}-{day.isoformat()}",
    )


def timetable_events(lessons: list[dict[str, Any]]) -> list[CalendarEvent]:
    """All lessons as events, sorted by start."""
    events = [e for lesson in lessons if (e := lesson_event(lesson)) is not None]
    return sorted(events, key=lambda e: e.start_datetime_local)


class _EventListCalendar(CalendarEntity):
    """A calendar over a precomputed, sorted event list."""

    def _events(self) -> list[CalendarEvent]:
        raise NotImplementedError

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


class VigiloCalendar(VigiloChildEntity, _EventListCalendar):
    """Meetings and deadlines for one child."""

    _attr_name = None

    def __init__(self, coordinator: VigiloCoordinator, child_id: str) -> None:
        super().__init__(coordinator, child_id, None)

    def _events(self) -> list[CalendarEvent]:
        return child_events(self.child_data) if self.child_data else []


class VigiloTimetableCalendar(CoordinatorEntity[VigiloTimetableCoordinator], _EventListCalendar):
    """A school child's lessons, as planned for each week."""

    _attr_has_entity_name = True
    _attr_translation_key = "timetable"

    def __init__(self, timetable: VigiloTimetableCoordinator, main: VigiloCoordinator, child_id: str) -> None:
        super().__init__(timetable)
        self._child_id = child_id
        self._attr_unique_id = f"{main.config_entry.unique_id}_{child_id}_timetable"
        self._attr_device_info = child_device_info(main, child_id)

    @property
    def available(self) -> bool:
        """Unavailable when the child no longer has a timetable."""
        return super().available and self._child_id in (self.coordinator.data or {})

    def _events(self) -> list[CalendarEvent]:
        return timetable_events((self.coordinator.data or {}).get(self._child_id, []))
