"""Polls Vigilo for each child's forms, messages, news and unread counts."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import normalize
from .api import VigiloApi, VigiloApiError, VigiloAuthError
from .const import CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL, DOMAIN

_LOGGER = logging.getLogger(__name__)

type VigiloConfigEntry = ConfigEntry[VigiloCoordinator]
type VigiloData = dict[str, dict[str, Any]]

STORE_VERSION = 1
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# How much to look at per poll to spot new items. Older ones are reachable through the actions.
POLL_THREADS = 10
POLL_NEWS = 10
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
