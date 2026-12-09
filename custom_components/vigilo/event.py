"""Event entities that fire when a message or news item arrives for a child.

The event carries a short summary (no message text). Fetch the full content, including
attachment links, with the `vigilo.get_messages` and `vigilo.get_news` actions.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import VigiloConfigEntry, VigiloCoordinator
from .entity import VigiloChildEntity
from .normalize import NEWS_TYPES

PARALLEL_UPDATES = 0

MESSAGE_EVENT = "new_message"
NEWS_EVENTS = [*NEWS_TYPES.values(), "other"]


async def async_setup_entry(
    hass: HomeAssistant, entry: VigiloConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the event entities for each child, including children who appear later."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    def _add_new() -> None:
        new = [child_id for child_id in coordinator.data if child_id not in known]
        known.update(new)
        async_add_entities(
            entity
            for child_id in new
            for entity in (MessageEvent(coordinator, child_id), NewsEvent(coordinator, child_id))
        )

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


class _VigiloEvent(VigiloChildEntity, EventEntity):
    """Fires once per item in each update's batch."""

    _batch_key: str

    def __init__(self, coordinator: VigiloCoordinator, child_id: str, key: str) -> None:
        super().__init__(coordinator, child_id, key)
        self._fired_serial: int | None = None

    async def async_added_to_hass(self) -> None:
        """Fire what the first update after a restart found."""
        await super().async_added_to_hass()
        self._fire_batch()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._fire_batch()
        super()._handle_coordinator_update()

    @callback
    def _fire_batch(self) -> None:
        if self._fired_serial == self.coordinator.serial:
            return
        self._fired_serial = self.coordinator.serial
        for item in self.child_data.get(self._batch_key) or []:
            event_type, attributes = self._event(item)
            self._trigger_event(event_type, attributes)
            self.async_write_ha_state()

    def _event(self, item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        raise NotImplementedError


class MessageEvent(_VigiloEvent):
    """A thread got a new message since the last poll: one event per thread, not per message."""

    _attr_translation_key = "message"
    _attr_event_types = [MESSAGE_EVENT]
    _batch_key = "new_messages"

    def __init__(self, coordinator: VigiloCoordinator, child_id: str) -> None:
        super().__init__(coordinator, child_id, "message")

    def _event(self, item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return MESSAGE_EVENT, {
            "child_id": self._child_id,
            "thread_uid": item["thread_uid"],
            "message_id": item["last_message_id"],
            "title": item["title"],
            "time": item["last_message_time"],
            "sender": item["last_message_sender"],
            "sender_type": item["last_message_sender_type"],
            "has_attachment": item["has_attachment"],
            "organizational_unit": item["organizational_unit"],
        }


class NewsEvent(_VigiloEvent):
    """A new post, plan, routine, check-in or check-out for the child."""

    _attr_translation_key = "news"
    _attr_event_types = NEWS_EVENTS
    _batch_key = "new_news"

    def __init__(self, coordinator: VigiloCoordinator, child_id: str) -> None:
        super().__init__(coordinator, child_id, "news")

    def _event(self, item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        attributes = {
            "child_id": self._child_id,
            "news_id": item["id"],
            "title": item["title"],
            "posted": item["posted"],
            "posted_by": item["posted_by"],
            "attachment_count": len(item["attachments"])
            + sum(len(p["attachments"]) for p in item.get("plan_parts") or []),
        }
        if item["type"] == "pedagogical_plan":
            attributes["start_date"] = item.get("start_date")
            attributes["end_date"] = item.get("end_date")
        return item["type"], attributes
