"""Config, reauth and options flows."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from http import HTTPStatus
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from yarl import URL

from custom_components.vigilo.const import CONF_REFRESH_TOKEN, CONF_USER_ID, DOMAIN

from .conftest import CLIENT_ID, TOKEN_URL, USER_ID, token_response


async def _to_code_step(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "code"
    return result


def _no_setup():
    return patch("custom_components.vigilo.async_setup_entry", return_value=True)


async def test_happy_path(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A good code creates the entry with the refresh token and `sub` as unique id."""
    aioclient_mock.post(TOKEN_URL, json=token_response(refresh="refresh-first"))
    result = await _to_code_step(hass)

    url = URL(result["description_placeholders"]["authorize_url"])
    assert url.path == "/connect/authorize"
    assert url.query["client_id"] == CLIENT_ID

    with _no_setup():
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"code": '<input type="hidden" name="code" value="good-code" />'}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Vigilo"
    assert result["result"].unique_id == USER_ID
    assert result["data"][CONF_REFRESH_TOKEN] == "refresh-first"
    assert result["data"][CONF_USER_ID] == USER_ID
    assert set(result["data"]) == {CONF_REFRESH_TOKEN, CONF_USER_ID}
    assert aioclient_mock.mock_calls[0][2]["code"] == "good-code"


async def test_invalid_code(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A rejected code shows invalid_auth and a fresh login link."""
    aioclient_mock.post(TOKEN_URL, status=HTTPStatus.BAD_REQUEST, json={"error": "invalid_grant"})
    result = await _to_code_step(hass)
    first_link = result["description_placeholders"]["authorize_url"]

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "bad"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert result["description_placeholders"]["authorize_url"] != first_link


async def test_cannot_connect(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A network failure shows cannot_connect."""
    aioclient_mock.post(TOKEN_URL, exc=TimeoutError())
    result = await _to_code_step(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "c"})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_unknown_error(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Anything else shows unknown."""
    aioclient_mock.post(TOKEN_URL, json=token_response())
    result = await _to_code_step(hass)
    with patch("custom_components.vigilo.config_flow.VigiloApi.async_exchange_code", side_effect=RuntimeError):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "c"})
    assert result["errors"] == {"base": "unknown"}


async def test_already_configured(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """The same Vigilo user cannot be added twice."""
    config_entry.add_to_hass(hass)
    aioclient_mock.post(TOKEN_URL, json=token_response())
    result = await _to_code_step(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "c"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    config_entry: MockConfigEntry,
    mock_vigilo: Callable[..., None],
) -> None:
    """The saved login is dead: reauth logs in again, stores the new refresh token and reloads."""
    config_entry.add_to_hass(hass)
    mock_vigilo(token_json=token_response(refresh="refresh-reauth"), refresh_rejected=True)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "code"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "c"})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    # The reload refreshes again; the mock hands back the same token, so it stays put.
    assert config_entry.data[CONF_REFRESH_TOKEN] == "refresh-reauth"


async def test_reauth_reuses_saved_login(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable[..., None]
) -> None:
    """If Vigilo takes the saved login again, no new ID-porten login is needed."""
    config_entry.add_to_hass(hass)
    mock_vigilo(token_json=token_response(refresh="refresh-rotated"))
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_reused"
    # The refresh rotated the token; the new one is saved.
    assert config_entry.data[CONF_REFRESH_TOKEN] == "refresh-rotated"


async def test_reauth_offline(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """Vigilo unreachable says nothing about the login: stay on the confirm step."""
    config_entry.add_to_hass(hass)
    aioclient_mock.post(TOKEN_URL, status=503)
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reauth_wrong_account(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable[..., None]
) -> None:
    """Logging in as someone else aborts and keeps the old data."""
    config_entry.add_to_hass(hass)
    mock_vigilo(token_json=token_response(sub="someone-else", refresh="other"), refresh_rejected=True)
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "c"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert config_entry.data[CONF_REFRESH_TOKEN] == "refresh-0"


async def test_options_poll_interval(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable[..., None]
) -> None:
    """The poll intervals default to 6 hours and 7 days and can be changed; the entry reloads with them."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.runtime_data.update_interval == timedelta(hours=6)
    assert config_entry.runtime_data.timetable.update_interval == timedelta(days=7)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"update_interval": 60, "timetable_interval": 14}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {"update_interval": 60, "timetable_interval": 14}
    assert config_entry.runtime_data.update_interval == timedelta(hours=1)
    # Not fetched again on the reload: the next fetch is 14 days after the last one.
    assert timedelta(days=13) < config_entry.runtime_data.timetable.update_interval <= timedelta(days=14)
    # 14 days between fetches: this week and three more, so a week ahead is always there.
    assert config_entry.runtime_data.timetable.weeks == 4
    assert config_entry.data[CONF_USER_ID] == USER_ID
