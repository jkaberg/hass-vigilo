"""Polls Vigilo for each child's forms, messages, news and unread counts, and the timetable."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import UTC, date, datetime, timedelta
import logging
import math
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import normalize
from .api import VigiloApi, VigiloApiError, VigiloAuthError
from .const import (
    CONF_TIMETABLE_INTERVAL,
    CONF_UPDATE_INTERVAL,
    DEFAULT_TIMETABLE_INTERVAL,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

type VigiloConfigEntry = ConfigEntry[VigiloCoordinator]
type VigiloData = dict[str, dict[str, Any]]

STORE_VERSION = 1
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# How much to look at per poll to spot new items. Older ones are reachable through the actions.
POLL_THREADS = 10
POLL_NEWS = 10
# After a failed timetable fetch.
TIMETABLE_RETRY = timedelta(hours=1)
# Child sections that fail on their own, keeping their last good value.
SECTIONS = ("meetings", "registrations", "threads", "news")
COUNTS = ("unread_messages", "unread_news", "unread_absences")


class VigiloCoordinator(DataUpdateCoordinator[VigiloData]):
    """Data per child id.

    {"child": {...}, "meetings": [...], "registrations": [...], "threads": [...], "news": [...],
     "unread_messages": int | None, "unread_news": int | None, "unread_absences": int | None,
     "new_messages": [...], "new_news": [...]}

    `new_messages`/`new_news` hold what arrived since the last update (normalized), for the
    event entities. "Arrived" is judged against a per-child marker saved to disk, so items
    that come in while Home Assistant is down still fire once it is back. The first update
    after setup only records the marker.
    """

    config_entry: VigiloConfigEntry

    def __init__(self, hass: HomeAssistant, entry: VigiloConfigEntry, api: VigiloApi) -> None:
        minutes = entry.options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=timedelta(minutes=minutes))
        self.api = api
        self._store: Store[dict[str, dict[str, str]]] = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}")
        self._markers: dict[str, dict[str, str]] = {}
        self._markers_changed = False
        self._failing: set[str] = set()
        # Bumped on every successful update; event entities fire each batch once.
        self.serial = 0
        # Set up next to this one in async_setup_entry.
        self.timetable: VigiloTimetableCoordinator | None = None

    async def _async_setup(self) -> None:
        self._markers = await self._store.async_load() or {}

    async def _section(self, name: str, coro: Awaitable[Any], fallback: Any) -> Any:
        """Run one fetch; on an API error keep the previous value and log once."""
        try:
            value = await coro
        except VigiloApiError as err:
            if name not in self._failing:
                _LOGGER.warning("Vigilo %s could not be fetched, keeping the last data: %s", name, err)
                self._failing.add(name)
            return fallback
        if name in self._failing:
            _LOGGER.info("Vigilo %s can be fetched again", name)
            self._failing.discard(name)
        return value

    async def _async_child(self, child_id: str, previous: dict[str, Any]) -> dict[str, Any]:
        tomorrow = (dt_util.now() + timedelta(days=1)).date()
        meetings, registrations, threads, news = await asyncio.gather(
            self._section("meetings", self.api.async_get_meetings(child_id), previous.get("meetings", [])),
            self._section(
                "registrations", self.api.async_get_registrations(child_id), previous.get("registrations", [])
            ),
            # None when the fetch failed: the entities keep the previous list, and no events
            # are worked out from it (a stale list would make nothing or everything look new).
            self._section("threads", self.api.async_get_threads(child_id, POLL_THREADS), None),
            self._section("news", self.api.async_get_news(child_id, tomorrow, POLL_NEWS), None),
        )
        return {"meetings": meetings, "registrations": registrations, "threads": threads, "news": news}

    async def _async_update_data(self) -> VigiloData:
        previous = self.data or {}
        try:
            children = await self.api.async_get_children()
            ids = [c["childId"] for c in children]
            per_child = await asyncio.gather(*(self._async_child(cid, previous.get(cid, {})) for cid in ids))
            counts = await asyncio.gather(
                self._section("unread message counts", self.api.async_get_unread_message_counts(ids), None),
                self._section("unread news counts", self.api.async_get_unread_news_counts(ids), None),
                self._section("unread absence counts", self.api.async_get_unread_absence_counts(ids), None),
            )
        except VigiloAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except VigiloApiError as err:
            raise UpdateFailed(str(err)) from err

        data: VigiloData = {}
        for child, sections in zip(children, per_child, strict=True):
            cid = child["childId"]
            entry = {"child": child, **sections}
            for key, values in zip(COUNTS, counts, strict=True):
                entry[key] = values.get(cid, 0) if values is not None else previous.get(cid, {}).get(key)
            entry["new_messages"] = self._new_messages(cid, sections["threads"])
            entry["new_news"] = self._new_news(cid, sections["news"])
            for key in ("threads", "news"):
                if entry[key] is None:
                    entry[key] = previous.get(cid, {}).get(key) or []
            data[cid] = entry
        if self._markers_changed:
            # Saved now, not delayed: a reload right after would otherwise fire the same items again.
            await self._store.async_save(self._markers)
            self._markers_changed = False
        self.serial += 1
        return data

    def _advance(self, child_id: str, stream: str, times: list[datetime]) -> datetime | None:
        """Return the stored marker (None on first sight) and move it to the newest time."""
        markers = self._markers.setdefault(child_id, {})
        stored = normalize.parse_time(markers.get(stream))
        newest = max(times, default=None)
        if stored is None:
            # An empty first list means nothing existed yet, so everything after it is new.
            # Not "now": that would drop items dated before this host's clock.
            markers[stream] = (newest or EPOCH).isoformat()
            self._markers_changed = True
            return None
        if newest is not None and newest > stored:
            markers[stream] = newest.isoformat()
            self._markers_changed = True
        return stored

    def _new_messages(self, child_id: str, threads: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        if threads is None:  # never fetched: nothing to compare
            return []
        summaries = [normalize.thread_summary(t) for t in threads]
        timed = [(normalize.parse_time(s["last_message_time"]), s) for s in summaries]
        timed = [(t, s) for t, s in timed if t is not None]
        marker = self._advance(child_id, "messages", [t for t, _ in timed])
        if marker is None:
            return []
        return [s for t, s in sorted(timed, key=lambda x: x[0]) if t > marker]

    def _new_news(self, child_id: str, items: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        if items is None:
            return []
        timed = [(normalize.parse_time(i.get("postedTime")), i) for i in items]
        timed = [(t, i) for t, i in timed if t is not None]
        marker = self._advance(child_id, "news", [t for t, _ in timed])
        if marker is None:
            return []
        return [normalize.news_item(i) for t, i in sorted(timed, key=lambda x: x[0]) if t > marker]


def school_units(child: dict[str, Any]) -> list[str]:
    """Ids of a child's school units, the only ones with a timetable."""
    units = child.get("organizationalUnits") or []
    return [u["id"] for u in units if isinstance(u, dict) and u.get("type") == "school" and u.get("id")]


def iso_week(day: date) -> str:
    """The week parameter the web portal takes: `2026-50`."""
    year, week, _ = day.isocalendar()
    return f"{year}-{week:02d}"


class VigiloTimetableCoordinator(DataUpdateCoordinator[dict[str, list[dict[str, Any]]]]):
    """Lessons per school child, fetched every few days: {child_id: [lesson + "date"]}.

    Each lesson is the web portal's item with `date` (yyyy-MM-dd) added. Fetches this week
    and enough weeks after it that the calendar still reaches a week ahead just before the
    next fetch. Children come from the main coordinator, so a child added to the account
    shows up at the next timetable fetch.

    The timetable and when it was fetched are saved to disk: a restart loads them and waits
    out the rest of the interval instead of fetching again.
    """

    config_entry: VigiloConfigEntry

    def __init__(self, hass: HomeAssistant, entry: VigiloConfigEntry, main: VigiloCoordinator) -> None:
        days = entry.options.get(CONF_TIMETABLE_INTERVAL, DEFAULT_TIMETABLE_INTERVAL)
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=f"{DOMAIN} timetable", update_interval=timedelta(days=days)
        )
        self._main = main
        self._interval = timedelta(days=days)
        self.weeks = 1 + math.ceil(days / 7) + 1
        self._failing: set[str] = set()
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}.timetable")
        self.fetched: datetime | None = None

    async def async_start(self) -> None:
        """Load the saved timetable; fetch only if the interval has run out since the last fetch."""
        saved = await self._store.async_load() or {}
        fetched = normalize.parse_time(saved.get("fetched"))
        data = saved.get("data")
        if fetched is None or not isinstance(data, dict) or dt_util.utcnow() >= fetched + self._interval:
            await self.async_refresh()
            return
        self.fetched = fetched
        # Wait out the rest of the interval; _async_update_data puts the full one back.
        self.update_interval = max(fetched + self._interval - dt_util.utcnow(), timedelta(seconds=1))
        self.async_set_updated_data(data)

    async def _async_child(self, child_id: str, units: list[str], weeks: list[date]) -> list[dict[str, Any]]:
        answers = await asyncio.gather(
            *(self._async_lessons(child_id, unit, monday) for monday in weeks for unit in units)
        )
        seen: set[tuple[str, Any]] = set()
        lessons = []
        for lesson in (lesson for answer in answers for lesson in answer):
            key = (lesson["date"], lesson.get("id"))
            if key not in seen:
                seen.add(key)
                lessons.append(lesson)
        return sorted(lessons, key=lambda lesson: (lesson["date"], str(lesson.get("startTime"))))

    async def _async_lessons(self, child_id: str, unit: str, monday: date) -> list[dict[str, Any]]:
        """One unit's lessons in the week starting `monday`, each with its date."""
        out = []
        for lesson in await self._main.api.async_get_lessons(child_id, unit, iso_week(monday)):
            day = lesson.get("dayOfWeek")
            if isinstance(day, int) and 1 <= day <= 7:
                out.append({**lesson, "date": (monday + timedelta(days=day - 1)).isoformat()})
        return out

    async def _async_update_data(self) -> dict[str, list[dict[str, Any]]]:
        previous = self.data or {}
        today = dt_util.now().date()
        monday = today - timedelta(days=today.weekday())
        weeks = [monday + timedelta(weeks=n) for n in range(self.weeks)]
        children = {
            cid: units
            for cid, data in (self._main.data or {}).items()
            if (units := school_units(data.get("child") or {}))
        }
        data: dict[str, list[dict[str, Any]]] = {}
        for cid, units in children.items():
            try:
                data[cid] = await self._async_child(cid, units, weeks)
            except VigiloAuthError as err:
                raise ConfigEntryAuthFailed(str(err)) from err
            except VigiloApiError as err:
                if cid not in self._failing:
                    _LOGGER.warning("Vigilo timetable could not be fetched, keeping the last one: %s", err)
                    self._failing.add(cid)
                data[cid] = previous.get(cid, [])
                continue
            if cid in self._failing:
                _LOGGER.info("Vigilo timetable can be fetched again")
                self._failing.discard(cid)
        if children and len(self._failing & children.keys()) == len(children):
            # Try again soon, not a full interval later. The fetch time stays as it was.
            self.update_interval = TIMETABLE_RETRY
            if not previous:
                raise UpdateFailed("no timetable could be fetched")
            return data
        self.update_interval = self._interval
        self.fetched = dt_util.utcnow()
        await self._store.async_save({"fetched": self.fetched.isoformat(), "data": data})
        return data
