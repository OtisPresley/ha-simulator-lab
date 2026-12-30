"""Vacuum platform for HA Simulator Lab virtual robot vacuums."""

from __future__ import annotations

from typing import Any

from homeassistant.components.vacuum import (
    StateVacuumEntity,
    VacuumActivity,
    VacuumEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SimulatorVirtualEntity
from .virtual_devices import VirtualHomeManager

_ACTIVITY_MAP: dict[str, VacuumActivity] = {
    "cleaning": VacuumActivity.CLEANING,
    "docked": VacuumActivity.DOCKED,
    "paused": VacuumActivity.PAUSED,
    "idle": VacuumActivity.IDLE,
    "returning": VacuumActivity.RETURNING,
    "error": VacuumActivity.ERROR,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up virtual vacuum entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [SimulatorVirtualVacuum(vmgr, rec["id"]) for rec in vmgr.get_devices_for_platform("vacuum")]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualVacuum(vmgr, rec["id"])])

    vmgr.register_platform_adder("vacuum", _add)


class SimulatorVirtualVacuum(SimulatorVirtualEntity, StateVacuumEntity):
    """Virtual robot vacuum entity (avoids deprecated battery_level override)."""

    _attr_supported_features = (
        VacuumEntityFeature.START
        | VacuumEntityFeature.PAUSE
        | VacuumEntityFeature.STOP
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.LOCATE
    )

    @property
    def activity(self) -> VacuumActivity:
        raw = str(self._state_dict.get("activity", "docked")).lower()
        return _ACTIVITY_MAP.get(raw, VacuumActivity.DOCKED)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"battery_pct": int(self._state_dict.get("battery_pct", 100))}

    async def async_start(self) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"activity": "cleaning"}})

    async def async_pause(self) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"activity": "paused"}})

    async def async_stop(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"activity": "idle"}})

    async def async_return_to_base(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"activity": "docked"}})

    async def async_locate(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(
            self._device_id, {"state": {"activity": str(self._state_dict.get("activity", "docked"))}}
        )
