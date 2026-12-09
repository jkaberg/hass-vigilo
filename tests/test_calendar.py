"""Calendar entities and the event rules."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.calendar import DOMAIN as CALENDAR_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import CHILD_A, CHILD_B, USER_ID

ENTITY_A = "calendar.vigilo_testbarn"
ENTITY_B = "calendar.vigilo_provebarn"


@pytest.fixture(autouse=True)
async def loaded(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """Set up the entry on 2026-12-09 at noon UTC."""
    freezer.move_to("2026-12-09T12:00:00Z")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def _events(hass: HomeAssistant, entity_id: str, start: str, end: str) -> list[dict]:
    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        "get_events",
        {"entity_id": entity_id, "start_date_time": start, "end_date_time": end},
        blocking=True,
        return_response=True,
    )
    return response[entity_id]["events"]


def _oslo(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=dt_util.get_time_zone("Europe/Oslo"))


async def test_one_entity_and_device_per_child(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Each child gets its own calendar and device."""
    ent_reg = er.async_get(hass)
    assert ent_reg.async_get(ENTITY_A).unique_id == f"{USER_ID}_{CHILD_A}"
    assert ent_reg.async_get(ENTITY_B).unique_id == f"{USER_ID}_{CHILD_B}"
    device = next(
        d
        for d in dr.async_entries_for_config_entry(dr.async_get(hass), config_entry.entry_id)
        if ("vigilo", f"{USER_ID}_{CHILD_A}") in d.identifiers
    )
    assert device.name == "Vigilo Testbarn"
    assert hass.states.get(ENTITY_B).state == "off"


async def test_next_event_state(hass: HomeAssistant) -> None:
    """The state shows the next event: the earliest deadline, in Oslo time."""
    state = hass.states.get(ENTITY_A)
    assert state.state == "off"
    assert state.attributes["message"] == "Svarfrist: Samtale med helsesykepleier"
    assert state.attributes["start_time"] == "2026-12-12 23:59:00"
    assert "createdByPerson" not in str(state.attributes)


async def test_event_rules(hass: HomeAssistant) -> None:
    """Chosen slot, single slot, unanswered multi-slot deadline and registration deadlines."""
    events = await _events(hass, ENTITY_A, "2026-12-01T00:00:00+01:00", "2027-02-01T00:00:00+01:00")
    by_summary = {e["summary"]: e for e in events}
    assert list(by_summary) == [
        "Svarfrist: Samtale med helsesykepleier",
        "Svarfrist: Juleavslutning",
        "Utviklingssamtale",
        "Foreldremøte",
        "Svarfrist: Skidag",
    ]

    # Answered meeting: only the chosen slot (08:00Z = 09:00 in Oslo), not the other two.
    chosen = by_summary["Utviklingssamtale"]
    assert _oslo("2026-12-15T09:00:00") == datetime.fromisoformat(chosen["start"])
    assert _oslo("2026-12-15T09:30:00") == datetime.fromisoformat(chosen["end"])
    assert chosen["location"] == "Klasserom 3A"
    assert chosen["description"] == "Samtale om trivsel og læring.\n\nFiktiv skole"

    # A single slot and no reply: that slot.
    single = by_summary["Foreldremøte"]
    assert _oslo("2026-12-16T18:00:00") == datetime.fromisoformat(single["start"])
    assert _oslo("2026-12-16T19:30:00") == datetime.fromisoformat(single["end"])

    # Several slots and no reply: the deadline instead of the slots.
    deadline = by_summary["Svarfrist: Samtale med helsesykepleier"]
    assert _oslo("2026-12-12T23:59:00") == datetime.fromisoformat(deadline["start"])
    assert not any(e["summary"] == "Samtale med helsesykepleier" for e in events)

    # Registration: deadline plus 15 minutes; 23:00Z is midnight in Oslo.
    reg = by_summary["Svarfrist: Juleavslutning"]
    assert _oslo("2026-12-15T00:00:00") == datetime.fromisoformat(reg["start"])
    assert _oslo("2026-12-15T00:15:00") == datetime.fromisoformat(reg["end"])
    assert reg["description"] == "Kommer dere på juleavslutningen?"

    # Registration without a deadline: skipped.
    assert not any("Uten frist" in e["summary"] for e in events)


async def test_uids(hass: HomeAssistant) -> None:
    """UIDs are stable ids from Vigilo, for de-duplication downstream."""
    entity = hass.data["entity_components"][CALENDAR_DOMAIN].get_entity(ENTITY_A)
    events = await entity.async_get_events(hass, _oslo("2026-12-01T00:00:00"), _oslo("2027-02-01T00:00:00"))
    assert [e.uid for e in events] == [
        "bbbbbbbb-0000-4000-8000-000000000003-deadline",
        "eeeeeeee-0000-4000-8000-000000000001",
        "cccccccc-0000-4000-8000-000000000002",
        "cccccccc-0000-4000-8000-000000000004",
        "eeeeeeee-0000-4000-8000-000000000002",
    ]


async def test_window_filtering(hass: HomeAssistant) -> None:
    """Only events overlapping the window come back."""
    events = await _events(hass, ENTITY_A, "2026-12-15T00:10:00+01:00", "2026-12-16T00:00:00+01:00")
    assert [e["summary"] for e in events] == ["Svarfrist: Juleavslutning", "Utviklingssamtale"]
    assert await _events(hass, ENTITY_A, "2026-11-01T00:00:00+01:00", "2026-11-30T00:00:00+01:00") == []
    assert await _events(hass, ENTITY_B, "2026-12-01T00:00:00+01:00", "2027-02-01T00:00:00+01:00") == []


async def test_ongoing_event_turns_on(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """During a meeting the calendar is on."""
    freezer.move_to("2026-12-15T08:10:00Z")
    entry = hass.config_entries.async_entries("vigilo")[0]
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_A)
    assert state.state == "on"
    assert state.attributes["message"] == "Utviklingssamtale"
