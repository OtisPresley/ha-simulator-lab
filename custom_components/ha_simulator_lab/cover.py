"""Cover platform for HA Simulator Lab virtual shades and garage doors."""

from __future__ import annotations

from typing import Any

from homeassistant.components.cover import (
    ATTR_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SimulatorVirtualEntity
from .virtual_devices import VirtualHomeManager


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up virtual cover entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [SimulatorVirtualCover(vmgr, rec["id"]) for rec in vmgr.get_devices_for_platform("cover")]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualCover(vmgr, rec["id"])])

    vmgr.register_platform_adder("cover", _add)


class SimulatorVirtualCover(SimulatorVirtualEntity, CoverEntity):
    """Virtual motorized shade or garage door cover."""

    _attr_device_class = CoverDeviceClass.BLIND
    _attr_supported_features = (
        CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.SET_POSITION
    )

    @property
    def current_cover_position(self) -> int:
        return max(0, min(100, int(self._state_dict.get("position", 100))))

    @property
    def is_closed(self) -> bool:
        return bool(self._state_dict.get("is_closed", False)) or self.current_cover_position == 0

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(
            self._device_id, {"state": {"is_closed": False, "position": 100}}
        )

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(
            self._device_id, {"state": {"is_closed": True, "position": 0}}
        )

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        pos = max(0, min(100, int(kwargs.get(ATTR_POSITION, 100))))
        await self._manager.async_update_device(
            self._device_id, {"state": {"position": pos, "is_closed": pos == 0}}
        )
