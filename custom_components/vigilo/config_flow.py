"""Config flow for Vigilo: log in through the browser and paste the authorization code."""

from __future__ import annotations

from collections.abc import Mapping
import logging
import secrets
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import NumberSelector, NumberSelectorConfig, NumberSelectorMode
import voluptuous as vol

from .api import VigiloApi, VigiloApiError, VigiloAuthError, extract_code
from .auth import async_reuse_login
from .const import (
    CONF_CODE,
    CONF_REFRESH_TOKEN,
    CONF_TIMETABLE_INTERVAL,
    CONF_UPDATE_INTERVAL,
    CONF_USER_ID,
    DEFAULT_TIMETABLE_INTERVAL,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    MAX_TIMETABLE_INTERVAL,
    MAX_UPDATE_INTERVAL,
    MIN_TIMETABLE_INTERVAL,
    MIN_UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)


class VigiloConfigFlow(ConfigFlow, domain=DOMAIN):
    """Log in to Vigilo with a code copied from the browser."""

    VERSION = 1

    def __init__(self) -> None:
        self._api: VigiloApi | None = None
        self._authorize_url = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> VigiloOptionsFlow:
        """Options: how often to poll."""
        return VigiloOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Start with the login link."""
        return await self.async_step_code()

    async def async_step_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the login link and take the code from the form_post page."""
        errors: dict[str, str] = {}
        if self._api is None:
            self._new_login()
        assert self._api is not None

        if user_input is not None:
            try:
                sub = await self._api.async_exchange_code(extract_code(user_input[CONF_CODE]))
            except VigiloAuthError:
                errors["base"] = "invalid_auth"
            except VigiloApiError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error during the Vigilo code exchange")
                errors["base"] = "unknown"
            else:
                return await self._async_finish(sub)
            # A code works once, so a failure needs a fresh login link.
            self._new_login()

        return self.async_show_form(
            step_id="code",
            data_schema=vol.Schema({vol.Required(CONF_CODE): str}),
            description_placeholders={"authorize_url": self._authorize_url},
            errors=errors,
        )

    def _new_login(self) -> None:
        self._api = VigiloApi(async_get_clientsession(self.hass))
        self._authorize_url = self._api.build_authorize_url(secrets.token_urlsafe(16), secrets.token_urlsafe(16))

    async def _async_finish(self, sub: str) -> ConfigFlowResult:
        assert self._api is not None
        data = {CONF_REFRESH_TOKEN: self._api.refresh_token, CONF_USER_ID: sub}
        await self.async_set_unique_id(sub)
        if self.source == "reauth":
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data=data)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title="Vigilo", data=data)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The refresh token stopped working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Try the saved login first; ask for a new one only if Vigilo rejects it."""
        errors: dict[str, str] = {}
        if user_input is not None:
            entry = self._get_reauth_entry()
            try:
                reused = await async_reuse_login(self.hass, entry)
            except VigiloApiError:
                errors["base"] = "cannot_connect"
            else:
                if reused:
                    return self.async_update_reload_and_abort(entry, reason="reauth_reused")
                return await self.async_step_code()
        return self.async_show_form(step_id="reauth_confirm", errors=errors)


class VigiloOptionsFlow(OptionsFlowWithReload):
    """Set the poll intervals; the entry reloads when they change."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the interval form."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_UPDATE_INTERVAL: int(user_input[CONF_UPDATE_INTERVAL]),
                    CONF_TIMETABLE_INTERVAL: int(user_input[CONF_TIMETABLE_INTERVAL]),
                }
            )
        options = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_UPDATE_INTERVAL, default=options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL)
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_UPDATE_INTERVAL,
                            max=MAX_UPDATE_INTERVAL,
                            step=15,
                            unit_of_measurement="min",
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_TIMETABLE_INTERVAL,
                        default=options.get(CONF_TIMETABLE_INTERVAL, DEFAULT_TIMETABLE_INTERVAL),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_TIMETABLE_INTERVAL,
                            max=MAX_TIMETABLE_INTERVAL,
                            step=1,
                            unit_of_measurement="d",
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
        )
