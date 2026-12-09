"""Sensors and event entities: defaults, values, and events that fire once per new item."""

from __future__ import annotations

from collections.abc import Callable
import copy
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import CHILD_A, load

MESSAGE = "event.vigilo_testbarn_message"
NEWS = "event.vigilo_testbarn_news"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


def _newer_threads() -> dict[str, Any]:
    """The fixture threads plus a reply in the read thread, after everything else."""
    threads = copy.deepcopy(load("threads"))
    second = threads["messageThreads"][1]
    second["lastMessage"] = {**second["lastMessage"], "id": "55555555-0000-4000-8000-0000000000ff"}
    second["lastMessage"]["timeCreated"] = "2026-12-09T08:00:00Z"
    second["isSeen"] = False
    return threads


def _newer_news() -> list[dict[str, Any]]:
    news = copy.deepcopy(load("news"))
    news.insert(0, {**news[0], "id": "77777777-0000-4000-8000-0000000000ff", "postedTime": "2026-12-09T09:00:00Z"})
    return news


async def test_sensor_defaults_and_values(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """Unread counts are on by default; absences and latest-message time are opt-in."""
    await _setup(hass, config_entry)
    assert hass.states.get("sensor.vigilo_testbarn_unread_messages").state == "1"
    assert hass.states.get("sensor.vigilo_testbarn_unread_news").state == "3"
    assert hass.states.get("sensor.vigilo_provebarn_unread_messages").state == "0"
    for object_id in ("unread_absence_messages", "latest_message"):
        entity = entity_registry.async_get(f"sensor.vigilo_testbarn_{object_id}")
        assert entity is not None
        assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(f"sensor.vigilo_testbarn_{object_id}") is None


async def test_events_baseline_then_new_items(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """The first poll only sets the baseline; later polls fire once per new item, without bodies."""
    await _setup(hass, config_entry)
    assert hass.states.get(MESSAGE).state == "unknown"
    assert hass.states.get(NEWS).state == "unknown"

    mock_vigilo(threads=_newer_threads(), news=_newer_news())
    await _refresh(hass, config_entry)
    message = hass.states.get(MESSAGE)
    assert message.state != "unknown"
    assert message.attributes["event_type"] == "new_message"
    assert message.attributes["title"] == "Glemt lue"
    assert message.attributes["child_id"] == CHILD_A
    assert "body" not in message.attributes
    news = hass.states.get(NEWS)
    assert news.attributes["event_type"] == "post"
    assert news.attributes["attachment_count"] == 2
    fired = message.state

    # Same data again: nothing new, nothing fires.
    await _refresh(hass, config_entry)
    assert hass.states.get(MESSAGE).state == fired


async def test_events_survive_restart(
    hass: HomeAssistant, hass_storage: dict[str, Any], config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """Items that arrived while Home Assistant was down fire after the restart."""
    hass_storage[f"vigilo.{config_entry.entry_id}"] = {
        "version": 1,
        "key": f"vigilo.{config_entry.entry_id}",
        "data": {CHILD_A: {"messages": "2026-12-08T12:30:00+00:00", "news": "2026-12-08T12:30:00+00:00"}},
    }
    await _setup(hass, config_entry)
    message = hass.states.get(MESSAGE)
    assert message.attributes["event_type"] == "new_message"
    assert message.attributes["title"] == "Ukeplan uke 51"
    # News fixture items are older than the stored marker.
    assert hass.states.get(NEWS).state == "unknown"


async def test_failed_section_keeps_data_and_fires_nothing(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """One broken endpoint keeps the previous data; the rest of the poll still works."""
    await _setup(hass, config_entry)
    mock_vigilo(threads_status=500, news=_newer_news())
    await _refresh(hass, config_entry)
    assert config_entry.runtime_data.last_update_success
    assert len(config_entry.runtime_data.data[CHILD_A]["threads"]) == 2
    assert hass.states.get(MESSAGE).state == "unknown"
    assert hass.states.get(NEWS).attributes["event_type"] == "post"


async def test_markers_saved_before_reload(
    hass: HomeAssistant, hass_storage: dict[str, Any], config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """A reload right after an event does not fire the same item again."""
    await _setup(hass, config_entry)
    mock_vigilo(threads=_newer_threads())
    await _refresh(hass, config_entry)
    fired = hass.states.get(MESSAGE).state
    assert hass_storage[f"vigilo.{config_entry.entry_id}"]["data"][CHILD_A]["messages"].startswith("2026-12-09")
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(MESSAGE).state == fired


async def test_first_message_on_empty_account_fires(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """No threads at setup: the first thread that shows up later is new and fires."""
    mock_vigilo(threads={"pageId": 1, "messageThreads": []})
    await _setup(hass, config_entry)
    assert hass.states.get(MESSAGE).state == "unknown"
    mock_vigilo()
    await _refresh(hass, config_entry)
    assert hass.states.get(MESSAGE).attributes["event_type"] == "new_message"


async def test_failed_first_fetch_does_not_flood(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """Threads failing at setup, then working: the first good list is the baseline, nothing fires."""
    mock_vigilo(threads_status=500)
    await _setup(hass, config_entry)
    await _refresh(hass, config_entry)
    mock_vigilo()
    await _refresh(hass, config_entry)
    assert hass.states.get(MESSAGE).state == "unknown"
