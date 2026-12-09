"""Setup, unload and reauth on a dead refresh token."""

from __future__ import annotations

from collections.abc import Callable
from http import HTTPStatus

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vigilo.const import CONF_REFRESH_TOKEN, DOMAIN

from .conftest import token_response


async def test_setup_and_unload(hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable) -> None:
    """The entry loads, persists the rotated token and unloads."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.data[CONF_REFRESH_TOKEN] == "refresh-1"
    # One per child, plus the timetable of the school child.
    assert len(hass.states.async_entity_ids("calendar")) == 3

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_invalid_grant_on_setup_starts_reauth(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """A dead refresh token at startup asks the user to log in again."""
    mock_vigilo(token_status=HTTPStatus.BAD_REQUEST, token_json={"error": "invalid_grant"})
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


async def test_invalid_grant_during_update_starts_reauth(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """A refresh token that dies later also starts reauth."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    mock_vigilo(token_status=HTTPStatus.BAD_REQUEST, token_json={"error": "invalid_grant"})
    coordinator = config_entry.runtime_data
    coordinator.api._access_token = None  # expire the cached access token
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert not coordinator.last_update_success
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == [SOURCE_REAUTH]


async def test_api_failure_retries_setup(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable, aioclient_mock
) -> None:
    """A Vigilo outage at startup is retried, not a reauth."""
    aioclient_mock.clear_requests()
    from .conftest import API, TOKEN_URL

    aioclient_mock.post(TOKEN_URL, json=token_response())
    aioclient_mock.get(f"{API}api/children", status=HTTPStatus.SERVICE_UNAVAILABLE)
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
