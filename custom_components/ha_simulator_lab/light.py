"""Light platform for HA Simulator Lab virtual lights."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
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
    """Set up virtual light entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [SimulatorVirtualLight(vmgr, rec["id"]) for rec in vmgr.get_devices_for_platform("light")]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualLight(vmgr, rec["id"])])

    vmgr.register_platform_adder("light", _add)


class SimulatorVirtualLight(SimulatorVirtualEntity, LightEntity):
    """Dimmable virtual light entity."""

    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS

    @property
    def is_on(self) -> bool:
        return bool(self._state_dict.get("is_on", False))

    @property
    def brightness(self) -> int:
        return max(0, min(255, int(self._state_dict.get("brightness", 200))))

    async def async_turn_on(self, **kwargs: Any) -> None:
        patch: dict[str, Any] = {"is_on": True}
        if ATTR_BRIGHTNESS in kwargs:
            patch["brightness"] = max(1, min(255, int(kwargs[ATTR_BRIGHTNESS])))
        await self._manager.async_update_device(self._device_id, {"state": patch})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"is_on": False}})
