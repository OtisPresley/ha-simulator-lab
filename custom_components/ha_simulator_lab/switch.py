"""Switch platform for HA Simulator Lab virtual switches."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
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
    """Set up virtual switch entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [SimulatorVirtualSwitch(vmgr, rec["id"]) for rec in vmgr.get_devices_for_platform("switch")]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualSwitch(vmgr, rec["id"])])

    vmgr.register_platform_adder("switch", _add)


class SimulatorVirtualSwitch(SimulatorVirtualEntity, SwitchEntity):
    """Virtual smart outlet or wall switch."""

    @property
    def is_on(self) -> bool:
        return bool(self._state_dict.get("is_on", False))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"is_on": True}})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"is_on": False}})
