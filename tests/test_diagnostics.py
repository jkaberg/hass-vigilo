"""Diagnostics carry counts, never tokens, ids or names."""

from __future__ import annotations

from collections.abc import Callable
import json

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vigilo.diagnostics import async_get_config_entry_diagnostics

from .conftest import CHILD_A, USER_ID


async def test_diagnostics(hass: HomeAssistant, config_entry: MockConfigEntry, mock_vigilo: Callable) -> None:
    """Counts per numbered child; nothing personal."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    text = json.dumps(diag)
    for secret in ("refresh-1", USER_ID, CHILD_A, "Testbarn", "Fiktiv"):
        assert secret not in text
    first = diag["children"][0]
    assert first["threads"] == 2
    assert first["unread_messages"] == 1
    assert diag["coordinator"]["last_update_success"]
