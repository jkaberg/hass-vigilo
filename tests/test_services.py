"""The get_messages and get_news actions: content with live attachment links."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vigilo.const import DOMAIN

from .conftest import CHILD_A, CHILD_B, THREAD_1, THREAD_2, USER_ID


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _call(hass: HomeAssistant, service: str, **data: Any) -> dict[str, Any]:
    return await hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=True)


def _child(result: dict[str, Any], child_id: str) -> dict[str, Any]:
    return next(c for c in result["children"] if c["child_id"] == child_id)


def _query(aioclient_mock: Any, path: str) -> list[tuple[str, str]]:
    """Query items of the last call to an API path."""
    urls = [url for _method, url, *_ in aioclient_mock.mock_calls if url.path.endswith(path)]
    return list(urls[-1].query.items())


async def test_get_messages_with_attachment_links(
    hass: HomeAssistant, aioclient_mock: Any, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """One upstream page; each thread opened, messages oldest first, live attachment links."""
    await _setup(hass, config_entry)
    device = next(
        d
        for d in dr.async_entries_for_config_entry(dr.async_get(hass), config_entry.entry_id)
        if (DOMAIN, f"{USER_ID}_{CHILD_A}") in d.identifiers
    )
    result = await _call(hass, "get_messages", device_id=[device.id])
    [child] = result["children"]
    assert child["child_id"] == CHILD_A
    assert child["child_name"] == "Testbarn"
    assert child["page_id"] == 1
    assert [t["thread_uid"] for t in child["threads"]] == [THREAD_1, THREAD_2]
    first = child["threads"][0]
    assert first["messages"][-1]["body"] == "Her er ukeplanen. Lekser: les side 12-14."
    attachment = first["messages"][-1]["attachments"][0]
    assert attachment["name"] == "ukeplan-51.pdf"
    assert attachment["mime_type"] == "application/pdf"
    assert attachment["url"].startswith("https://")
    assert attachment["url_expires"] == "2026-12-09T18:00:00+00:00"


async def test_get_messages_passes_upstream_parameters(
    hass: HomeAssistant, aioclient_mock: Any, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """Every action field maps to the upstream query parameter of the same meaning."""
    await _setup(hass, config_entry)
    aioclient_mock.mock_calls.clear()
    await _call(
        hass,
        "get_messages",
        from_date="2026-11-01",
        to_date="2026-12-01",
        page_size=25,
        page_id=2,
        include_after_school_messages=False,
        messages_page_size=7,
    )
    # Vigilo takes one child per call: one call each.
    calls = [url for _m, url, *_ in aioclient_mock.mock_calls if url.path.endswith("api/message-threads")]
    assert sorted(dict(u.query)["childIds"] for u in calls) == sorted([CHILD_A, CHILD_B])
    assert all(len(u.query.getall("childIds")) == 1 for u in calls)
    query = _query(aioclient_mock, "api/message-threads")
    for item in (
        ("fromDate", "2026-11-01"),
        ("toDate", "2026-12-01"),
        ("pageSize", "25"),
        ("pageId", "2"),
        ("includeAfterSchoolMessages", "false"),
    ):
        assert item in query
    assert ("pageSize", "7") in _query(aioclient_mock, f"api/messages/threads/{THREAD_1}")


async def test_get_messages_detail_error_is_per_thread(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """A thread that fails to open still shows up, with the error and without messages."""
    await _setup(hass, config_entry)
    mock_vigilo(thread_status=500)
    result = await _call(hass, "get_messages")
    thread = _child(result, CHILD_A)["threads"][0]
    assert "error" in thread
    assert thread["title"] == "Ukeplan uke 51"


async def test_get_news(
    hass: HomeAssistant, aioclient_mock: Any, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """News items carry plain text, ordered attachments and plan parts; lastDate and minPageSize pass through."""
    await _setup(hass, config_entry)
    aioclient_mock.mock_calls.clear()
    result = await _call(hass, "get_news", last_date="2026-12-05", min_page_size=30)
    query = _query(aioclient_mock, "api/news-feed")
    assert ("lastDate", "2026-12-05") in query
    assert ("minPageSize", "30") in query
    items = _child(result, CHILD_A)["items"]
    post = next(i for i in items if i["type"] == "post")
    assert "juleverksted" in post["text_plain"]
    assert "<" not in post["text_plain"]
    assert [a["name"] for a in post["attachments"]] == ["bilde1.jpg", "bilde2.jpg"]
    plan = next(i for i in items if i["type"] == "pedagogical_plan")
    assert plan["start_date"] == "2026-12-01"
    assert plan["plan_parts"]


async def test_dead_login_raises_and_opens_repair(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """An action that hits a dead login fails clearly and leaves a Repairs issue."""
    await _setup(hass, config_entry)
    mock_vigilo(refresh_rejected=True)
    config_entry.runtime_data.api._expires_at = 0
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "get_news")
    assert err.value.translation_key == "auth_failed"
    await hass.async_block_till_done()
    issue_id = f"config_entry_reauth_{DOMAIN}_{config_entry.entry_id}"
    assert ir.async_get(hass).async_get_issue("homeassistant", issue_id)


async def test_route_401_is_not_a_dead_login(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable
) -> None:
    """One route refusing a fresh token is a per-thread error, not a reason to log in again."""
    await _setup(hass, config_entry)
    mock_vigilo(thread_status=401)
    result = await _call(hass, "get_messages")
    assert "error" in _child(result, CHILD_A)["threads"][0]
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_unknown_device(hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable) -> None:
    """A device from another integration is rejected."""
    await _setup(hass, config_entry)
    with pytest.raises(ServiceValidationError):
        await _call(hass, "get_messages", device_id=["not-a-device"])
