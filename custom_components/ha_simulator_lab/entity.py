"""Shared base entity for HA Simulator Lab virtual devices."""

from __future__ import annotations

from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .virtual_devices import VirtualHomeManager


class SimulatorVirtualEntity(Entity):
    """Base class for dynamically managed virtual smart-home entities."""

    _attr_has_entity_name = False
    _attr_should_poll = False

    def __init__(self, manager: VirtualHomeManager, device_id: str) -> None:
        self._manager = manager
        self._device_id = device_id
        self._attr_unique_id = f"{DOMAIN}_{device_id}"

    @property
    def _record(self) -> dict[str, Any]:
        return self._manager.get_device(self._device_id) or {}

    @property
    def _state_dict(self) -> dict[str, Any]:
        return self._record.get("state", {})

    @property
    def name(self) -> str:
        return str(self._record.get("name", self._device_id))

    @property
    def available(self) -> bool:
        return self._manager.get_device(self._device_id) is not None

    @property
    def device_info(self) -> DeviceInfo:
        rec = self._record
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=str(rec.get("name", self._device_id)),
            manufacturer="HA Simulator Lab",
            model=f"Virtual {rec.get('template_id', 'device')}",
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._manager.register_entity_listener(
                self._device_id, self._handle_manager_update
            )
        )
        self._manager.apply_device_area(self._device_id)

    @callback
    def _handle_manager_update(self) -> None:
        self.async_write_ha_state()
