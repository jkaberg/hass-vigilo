"""Unread counts and the latest message time, per child."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import normalize
from .coordinator import VigiloConfigEntry, VigiloCoordinator
from .entity import VigiloChildEntity

PARALLEL_UPDATES = 0


def _latest_message(data: dict[str, Any]) -> datetime | None:
    times = [normalize.parse_time((t.get("lastMessage") or {}).get("timeCreated")) for t in data.get("threads") or []]
    return max((t for t in times if t), default=None)


@dataclass(frozen=True, kw_only=True)
class VigiloSensorDescription(SensorEntityDescription):
    """A sensor reading one value from the child's data."""

    value_fn: Callable[[dict[str, Any]], Any]


SENSORS: tuple[VigiloSensorDescription, ...] = (
    VigiloSensorDescription(
        key="unread_messages",
        translation_key="unread_messages",
        value_fn=lambda d: d.get("unread_messages"),
    ),
    VigiloSensorDescription(
        key="unread_news",
        translation_key="unread_news",
        value_fn=lambda d: d.get("unread_news"),
    ),
    VigiloSensorDescription(
        key="unread_absence_messages",
        translation_key="unread_absence_messages",
        value_fn=lambda d: d.get("unread_absences"),
        entity_registry_enabled_default=False,
    ),
    VigiloSensorDescription(
        key="latest_message",
        translation_key="latest_message",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_latest_message,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: VigiloConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the sensors for each child, including children who appear later."""
    coordinator = entry.runtime_data
    known: set[str] = set()

    def _add_new() -> None:
        new = [child_id for child_id in coordinator.data if child_id not in known]
        known.update(new)
        async_add_entities(VigiloSensor(coordinator, child_id, d) for child_id in new for d in SENSORS)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


class VigiloSensor(VigiloChildEntity, SensorEntity):
    """One value for one child."""

    entity_description: VigiloSensorDescription

    def __init__(self, coordinator: VigiloCoordinator, child_id: str, description: VigiloSensorDescription) -> None:
        super().__init__(coordinator, child_id, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        """The value; None (unknown) until it could be fetched once."""
        return self.entity_description.value_fn(self.child_data)
