"""Lock platform for HA Simulator Lab virtual locks."""

from __future__ import annotations

from typing import Any

from homeassistant.components.lock import LockEntity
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
    """Set up virtual lock entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [SimulatorVirtualLock(vmgr, rec["id"]) for rec in vmgr.get_devices_for_platform("lock")]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualLock(vmgr, rec["id"])])

    vmgr.register_platform_adder("lock", _add)


class SimulatorVirtualLock(SimulatorVirtualEntity, LockEntity):
    """Virtual smart deadbolt lock."""

    @property
    def is_locked(self) -> bool:
        return bool(self._state_dict.get("is_locked", True))

    async def async_lock(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"is_locked": True}})

    async def async_unlock(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"is_locked": False}})
