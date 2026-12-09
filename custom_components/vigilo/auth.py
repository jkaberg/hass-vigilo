"""Login recovery for the reauth flow: try the saved login before asking for a new one."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import VigiloApi, VigiloApiError, VigiloAuthError
from .const import CONF_REFRESH_TOKEN, CONF_USER_ID


async def async_reuse_login(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Try the saved refresh token once more. True if Vigilo still accepts it.

    A rejection can be a passing hiccup on Vigilo's side, so this is worth one
    token request before sending the user through ID-porten again. The token
    rotates on success; the new one is saved before this returns.
    VigiloApiError (Vigilo unreachable) propagates: that says nothing about the login.
    """
    if entry.state is ConfigEntryState.LOADED:
        # The running client owns the token; a second client would spend it behind its back.
        api: VigiloApi = entry.runtime_data.api
    elif entry.state not in (ConfigEntryState.SETUP_ERROR, ConfigEntryState.NOT_LOADED):
        # Setting up or about to retry: that client may be using the token right now.
        raise VigiloApiError(f"entry is busy ({entry.state.value})")
    else:

        @callback
        def _store(token: str) -> None:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_REFRESH_TOKEN: token})

        api = VigiloApi(
            async_get_clientsession(hass),
            refresh_token=entry.data[CONF_REFRESH_TOKEN],
            user_id=entry.data[CONF_USER_ID],
            on_token_update=_store,
        )
    try:
        await api.async_refresh()
    except VigiloAuthError:
        return False
    return True
