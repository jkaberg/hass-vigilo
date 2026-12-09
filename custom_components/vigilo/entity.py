"""Base for entities that belong to one child."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import VigiloCoordinator


def child_device_identifier(user_id: str | None, child_id: str) -> tuple[str, str]:
    """Device registry identifier of a child."""
    return (DOMAIN, f"{user_id}_{child_id}")


def child_device_info(coordinator: VigiloCoordinator, child_id: str) -> DeviceInfo:
    """The device of a child, shared by all of its entities."""
    user_id = coordinator.config_entry.unique_id
    child = coordinator.data[child_id]["child"]
    return DeviceInfo(
        identifiers={child_device_identifier(user_id, child_id)},
        name=f"Vigilo {child.get('firstName') or child_id[:8]}",
        manufacturer="Vigilo",
        entry_type=DeviceEntryType.SERVICE,
    )


class VigiloChildEntity(CoordinatorEntity[VigiloCoordinator]):
    """An entity on a child's device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: VigiloCoordinator, child_id: str, key: str | None) -> None:
        super().__init__(coordinator)
        self._child_id = child_id
        user_id = coordinator.config_entry.unique_id
        self._attr_unique_id = f"{user_id}_{child_id}" + (f"_{key}" if key else "")
        self._attr_device_info = child_device_info(coordinator, child_id)

    @property
    def available(self) -> bool:
        """Unavailable when the child is no longer on the account."""
        return super().available and self._child_id in self.coordinator.data

    @property
    def child_data(self) -> dict[str, Any]:
        """This child's slice of the coordinator data."""
        return self.coordinator.data.get(self._child_id, {})
