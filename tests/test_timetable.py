"""The timetable: fetched every few days from the web portal, one calendar per school child."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from http import HTTPStatus

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.calendar import DOMAIN as CALENDAR_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.vigilo.calendar import lesson_event
from custom_components.vigilo.coordinator import iso_week

from .conftest import CHILD_A, USER_ID

TIMETABLE_A = "calendar.vigilo_testbarn_timetable"


def _lesson_calls(aioclient_mock: AiohttpClientMocker) -> list[str]:
    return [str(call[1]) for call in aioclient_mock.mock_calls if "/lessons" in str(call[1])]


async def _setup(hass: HomeAssistant, freezer: FrozenDateTimeFactory, config_entry: MockConfigEntry) -> None:
    """Set up on Wednesday 2026-12-09 at 13:00 in Oslo (ISO week 50)."""
    freezer.move_to("2026-12-09T12:00:00Z")
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def _events(hass: HomeAssistant, start: str, end: str) -> list[dict]:
    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        "get_events",
        {"entity_id": TIMETABLE_A, "start_date_time": start, "end_date_time": end},
        blocking=True,
        return_response=True,
    )
    return response[TIMETABLE_A]["events"]


async def test_school_child_gets_a_timetable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    mock_vigilo: Callable,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Child A (school) gets one, child B (kindergarten) does not; three weeks are fetched."""
    await _setup(hass, freezer, config_entry)
    ent_reg = er.async_get(hass)
    assert ent_reg.async_get(TIMETABLE_A).unique_id == f"{USER_ID}_{CHILD_A}_timetable"
    assert hass.states.get("calendar.vigilo_provebarn_timetable") is None

    calls = _lesson_calls(aioclient_mock)
    assert sorted(c.split("week=")[1] for c in calls) == ["2026-50", "2026-51", "2026-52"]
    # The web portal gets the bearer token only, not the app's query parameters or User-Agent.
    call = next(c for c in aioclient_mock.mock_calls if "/lessons" in str(c[1]))
    assert "userId" not in str(call[1])
    assert "appVersion" not in str(call[1])
    assert call[3]["Authorization"].startswith("Bearer ")
    assert "okhttp" not in str(call[3].get("User-Agent", ""))


async def test_lessons_as_events(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """Each lesson lands on its weekday in local time; the ongoing one turns the calendar on."""
    await _setup(hass, freezer, config_entry)
    events = await _events(hass, "2026-12-07T00:00:00+01:00", "2026-12-14T00:00:00+01:00")
    assert [(e["start"], e["end"], e["summary"]) for e in events] == [
        ("2026-12-07T08:30:00+01:00", "2026-12-07T09:15:00+01:00", "Norsk"),
        ("2026-12-07T09:15:00+01:00", "2026-12-07T10:00:00+01:00", "Matematikk"),
        ("2026-12-09T12:00:00+01:00", "2026-12-09T13:30:00+01:00", "Kroppsøving"),
    ]
    assert events[0]["description"] == "3A"
    # Three weeks, three lessons each.
    assert len(await _events(hass, "2026-12-07T00:00:00+01:00", "2026-12-28T00:00:00+01:00")) == 9
    state = hass.states.get(TIMETABLE_A)
    assert state.state == "on"
    assert state.attributes["message"] == "Kroppsøving"


async def test_fetched_on_its_own_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    mock_vigilo: Callable,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The main polls don't fetch the timetable; a week later it is fetched again."""
    await _setup(hass, freezer, config_entry)
    assert len(_lesson_calls(aioclient_mock)) == 3

    for _ in range(4):  # a day of 6-hour polls
        freezer.tick(timedelta(hours=6))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(_lesson_calls(aioclient_mock)) == 3

    freezer.tick(timedelta(days=6, minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    calls = _lesson_calls(aioclient_mock)[3:]
    assert sorted(c.split("week=")[1] for c in calls) == ["2026-51", "2026-52", "2026-53"]


async def test_failure_keeps_the_last_timetable(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """A failed fetch later on keeps what was there."""
    await _setup(hass, freezer, config_entry)
    mock_vigilo(lessons_status=HTTPStatus.BAD_GATEWAY)
    await config_entry.runtime_data.timetable.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(TIMETABLE_A).state == "on"
    assert len(await _events(hass, "2026-12-07T00:00:00+01:00", "2026-12-14T00:00:00+01:00")) == 3


async def test_failure_at_setup_does_not_block(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """No timetable at startup: the rest of the integration loads, without a timetable calendar."""
    mock_vigilo(lessons_status=HTTPStatus.BAD_GATEWAY)
    await _setup(hass, freezer, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(TIMETABLE_A) is None
    assert len(hass.states.async_entity_ids("calendar")) == 2

    mock_vigilo()
    await config_entry.runtime_data.timetable.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(TIMETABLE_A) is not None


@pytest.mark.usefixtures("hass")
def test_lesson_event_edges() -> None:
    """A missing end falls back to the duration; no start or no date means no event."""
    base = {"id": 5, "date": "2026-12-08", "startTime": "10:00:00", "subject": {"shortName": "ENG"}}
    event = lesson_event({**base, "duration": 30})
    assert event is not None
    assert (event.end - event.start) == timedelta(minutes=30)
    assert event.summary == "ENG"
    assert event.uid == "5-2026-12-08"
    assert lesson_event({**base, "startTime": None}) is None
    assert lesson_event({**base, "date": "not a date"}) is None
    assert lesson_event({"id": 6, "date": "2026-12-08", "startTime": "10:00:00"}).summary == "Undervisning"


def test_iso_week_crosses_the_year() -> None:
    """ISO weeks: 2027-01-01 is in week 53 of 2026."""
    from datetime import date

    assert iso_week(date(2027, 1, 1)) == "2026-53"
    assert iso_week(date(2026, 12, 9)) == "2026-50"


async def test_restart_does_not_fetch_before_due(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    mock_vigilo: Callable,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A restart two days after a fetch uses the saved timetable and fetches 7 days after the last."""
    await _setup(hass, freezer, config_entry)
    assert len(_lesson_calls(aioclient_mock)) == 3
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(timedelta(days=2))
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert len(_lesson_calls(aioclient_mock)) == 3
    assert len(await _events(hass, "2026-12-07T00:00:00+01:00", "2026-12-14T00:00:00+01:00")) == 3

    freezer.tick(timedelta(days=4, hours=23))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(_lesson_calls(aioclient_mock)) == 3

    freezer.tick(timedelta(hours=1, minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(_lesson_calls(aioclient_mock)) == 6


async def test_restart_fetches_when_due(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    mock_vigilo: Callable,
    aioclient_mock: AiohttpClientMocker,
    hass_storage: dict,
) -> None:
    """A saved timetable older than the interval is fetched again at startup."""
    hass_storage[f"vigilo.{config_entry.entry_id}.timetable"] = {
        "version": 1,
        "key": f"vigilo.{config_entry.entry_id}.timetable",
        "data": {"fetched": "2026-12-01T12:00:00+00:00", "data": {CHILD_A: []}},
    }
    await _setup(hass, freezer, config_entry)
    assert len(_lesson_calls(aioclient_mock)) == 3
    assert len(await _events(hass, "2026-12-07T00:00:00+01:00", "2026-12-14T00:00:00+01:00")) == 3


async def test_failed_fetch_retries_within_the_hour(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    mock_vigilo: Callable,
) -> None:
    """A failed fetch is retried an hour later, not a full interval later."""
    mock_vigilo(lessons_status=HTTPStatus.BAD_GATEWAY)
    await _setup(hass, freezer, config_entry)
    assert hass.states.get(TIMETABLE_A) is None

    mock_vigilo()
    freezer.tick(timedelta(hours=1, minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(TIMETABLE_A) is not None
    assert config_entry.runtime_data.timetable.update_interval == timedelta(days=7)


async def test_no_lessons_yet_means_no_calendar(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    mock_vigilo: Callable,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A school unit that answers 404 (a coming school) is no lessons, not an error.

    The calendar shows up once there are lessons.
    """
    mock_vigilo(lessons_status=HTTPStatus.NOT_FOUND, lessons={"message": "Not found"})
    await _setup(hass, freezer, config_entry)
    assert hass.states.get(TIMETABLE_A) is None
    assert config_entry.runtime_data.timetable.data == {CHILD_A: []}
    assert "timetable could not be fetched" not in caplog.text

    mock_vigilo()
    await config_entry.runtime_data.timetable.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(TIMETABLE_A) is not None
