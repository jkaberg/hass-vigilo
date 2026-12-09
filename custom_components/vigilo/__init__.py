"""The Vigilo integration: school and kindergarten meetings and deadlines as calendars."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from . import services
from .api import VigiloApi
from .const import CONF_REFRESH_TOKEN, CONF_USER_ID, DOMAIN
from .coordinator import STORE_VERSION, VigiloConfigEntry, VigiloCoordinator, VigiloTimetableCoordinator

PLATFORMS = [Platform.CALENDAR, Platform.EVENT, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions."""
    services.async_register(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: VigiloConfigEntry) -> bool:
    """Set up Vigilo from a config entry."""

    @callback
    def _store_refresh_token(token: str) -> None:
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_REFRESH_TOKEN: token})

    api = VigiloApi(
        async_get_clientsession(hass),
        refresh_token=entry.data[CONF_REFRESH_TOKEN],
        user_id=entry.data[CONF_USER_ID],
        on_token_update=_store_refresh_token,
    )
    coordinator = VigiloCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    # Not a first refresh: the timetable is an extra, a failed fetch must not stop setup.
    coordinator.timetable = VigiloTimetableCoordinator(hass, entry, coordinator)
    await coordinator.timetable.async_start()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VigiloConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: VigiloConfigEntry) -> None:
    """Forget the saved "last seen" markers and timetable."""
    await Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
    await Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}.timetable").async_remove()
