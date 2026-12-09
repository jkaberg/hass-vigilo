"""Actions that return messages and news, with live attachment links.

Nothing here changes data in Vigilo: no read status is set, nothing is sent.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
import voluptuous as vol

from . import normalize
from .api import VigiloApiError, VigiloAuthError
from .const import DOMAIN
from .coordinator import VigiloConfigEntry
from .entity import child_device_identifier

SERVICE_GET_MESSAGES = "get_messages"
SERVICE_GET_NEWS = "get_news"

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_DEVICE_ID = "device_id"
# Named after the upstream query parameters they are passed to.
ATTR_FROM_DATE = "from_date"  # api/message-threads fromDate
ATTR_TO_DATE = "to_date"  # api/message-threads toDate
ATTR_PAGE_SIZE = "page_size"  # api/message-threads pageSize
ATTR_PAGE_ID = "page_id"  # api/message-threads pageId
ATTR_INCLUDE_AFTER_SCHOOL = "include_after_school_messages"  # api/message-threads includeAfterSchoolMessages
ATTR_MESSAGES_PAGE_SIZE = "messages_page_size"  # api/messages/threads/{uid} pageSize
ATTR_LAST_DATE = "last_date"  # api/news-feed lastDate
ATTR_MIN_PAGE_SIZE = "min_page_size"  # api/news-feed minPageSize

# Thread details are fetched a few at a time, to be gentle with Vigilo.
DETAIL_CONCURRENCY = 4

_BASE = {
    vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    vol.Optional(ATTR_DEVICE_ID): vol.All(cv.ensure_list, [cv.string]),
}
MESSAGES_SCHEMA = vol.Schema(
    {
        **_BASE,
        vol.Optional(ATTR_FROM_DATE): cv.date,
        vol.Optional(ATTR_TO_DATE): cv.date,
        vol.Optional(ATTR_PAGE_SIZE, default=10): vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
        vol.Optional(ATTR_PAGE_ID): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Optional(ATTR_INCLUDE_AFTER_SCHOOL, default=True): cv.boolean,
        vol.Optional(ATTR_MESSAGES_PAGE_SIZE, default=20): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
    }
)
NEWS_SCHEMA = vol.Schema(
    {
        **_BASE,
        vol.Optional(ATTR_LAST_DATE): cv.date,
        vol.Optional(ATTR_MIN_PAGE_SIZE, default=10): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
    }
)


def _entry(hass: HomeAssistant, call: ServiceCall) -> VigiloConfigEntry:
    """The entry asked for, else the one the chosen children belong to, else the only one."""
    entries: list[VigiloConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    if entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID):
        entries = [e for e in entries if e.entry_id == entry_id]
    elif device_ids := call.data.get(ATTR_DEVICE_ID):
        registry = dr.async_get(hass)
        owners = {device.config_entry_id for d in device_ids if (device := registry.async_get(d))}
        if any(e.entry_id in owners for e in entries):
            entries = [e for e in entries if e.entry_id in owners]
    if not entries:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_entry")
    return entries[0]


def _children(hass: HomeAssistant, entry: VigiloConfigEntry, call: ServiceCall) -> list[dict[str, Any]]:
    """The children asked for (by device), or all of them."""
    children = [d["child"] for d in entry.runtime_data.data.values()]
    device_ids = call.data.get(ATTR_DEVICE_ID)
    if not device_ids:
        return children
    registry = dr.async_get(hass)
    wanted: set[tuple[str, str]] = set()
    for device_id in device_ids:
        device = registry.async_get(device_id)
        if device is None:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unknown_device")
        wanted |= device.identifiers
    picked = [c for c in children if child_device_identifier(entry.unique_id, c["childId"]) in wanted]
    if not picked:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unknown_device")
    return picked


def _child_info(child: dict[str, Any]) -> dict[str, Any]:
    return {"child_id": child["childId"], "child_name": child.get("firstName")}


async def _guard(hass: HomeAssistant, entry: VigiloConfigEntry, coro: Any) -> Any:
    """Turn API errors into action errors; a dead login also asks the user to log in again."""
    try:
        return await coro
    except VigiloAuthError as err:
        entry.async_start_reauth(hass)  # Home Assistant also lists it under Repairs
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="auth_failed") from err
    except VigiloApiError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="api_error", translation_placeholders={"error": str(err)}
        ) from err


async def _async_get_messages(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    """One page of api/message-threads per chosen child (upstream takes one child per call), threads opened."""
    entry = _entry(hass, call)
    api = entry.runtime_data.api
    semaphore = asyncio.Semaphore(DETAIL_CONCURRENCY)

    async def _detail(thread: dict[str, Any], child_id: str) -> dict[str, Any]:
        async with semaphore:
            try:
                detail = await api.async_get_thread(thread["threadUid"], child_id, call.data[ATTR_MESSAGES_PAGE_SIZE])
            except VigiloAuthError:
                raise
            except VigiloApiError as err:
                out = normalize.thread(thread, None)
                out["error"] = str(err)
                return out
        return normalize.thread(thread, detail)

    async def _child(child: dict[str, Any]) -> dict[str, Any]:
        page = await api.async_get_thread_page(
            child["childId"],
            page_size=call.data[ATTR_PAGE_SIZE],
            page_id=call.data.get(ATTR_PAGE_ID),
            from_date=call.data.get(ATTR_FROM_DATE),
            to_date=call.data.get(ATTR_TO_DATE),
            include_after_school_messages=call.data[ATTR_INCLUDE_AFTER_SCHOOL],
        )
        threads = await asyncio.gather(*(_detail(t, child["childId"]) for t in page["messageThreads"]))
        return {**_child_info(child), "page_id": page.get("pageId"), "threads": list(threads)}

    children = _children(hass, entry, call)
    return {"children": await _guard(hass, entry, asyncio.gather(*(_child(c) for c in children)))}


async def _async_get_news(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    """api/news-feed per chosen child (upstream takes one childId per call)."""
    entry = _entry(hass, call)
    api = entry.runtime_data.api
    # lastDate is required upstream; default to tomorrow so today's items are included.
    last_date = call.data.get(ATTR_LAST_DATE) or (dt_util.now() + timedelta(days=1)).date()
    min_page_size = call.data[ATTR_MIN_PAGE_SIZE]

    async def _child(child: dict[str, Any]) -> dict[str, Any]:
        items = await api.async_get_news(child["childId"], last_date, min_page_size)
        return {**_child_info(child), "items": [normalize.news_item(i) for i in items]}

    children = _children(hass, entry, call)
    return {"children": await _guard(hass, entry, asyncio.gather(*(_child(c) for c in children)))}


def async_register(hass: HomeAssistant) -> None:
    """Register the actions."""

    async def _messages(call: ServiceCall) -> ServiceResponse:
        return await _async_get_messages(hass, call)

    async def _news(call: ServiceCall) -> ServiceResponse:
        return await _async_get_news(hass, call)

    hass.services.async_register(
        DOMAIN, SERVICE_GET_MESSAGES, _messages, schema=MESSAGES_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    hass.services.async_register(
        DOMAIN, SERVICE_GET_NEWS, _news, schema=NEWS_SCHEMA, supports_response=SupportsResponse.ONLY
    )
