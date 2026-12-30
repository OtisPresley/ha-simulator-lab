"""Fan platform for HA Simulator Lab virtual fans."""

from __future__ import annotations

from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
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
    """Set up virtual fan entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [SimulatorVirtualFan(vmgr, rec["id"]) for rec in vmgr.get_devices_for_platform("fan")]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualFan(vmgr, rec["id"])])

    vmgr.register_platform_adder("fan", _add)


class SimulatorVirtualFan(SimulatorVirtualEntity, FanEntity):
    """Virtual multi-speed ceiling fan."""

    _attr_supported_features = (
        FanEntityFeature.SET_SPEED | FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
    )

    @property
    def is_on(self) -> bool:
        return bool(self._state_dict.get("is_on", False))

    @property
    def percentage(self) -> int:
        return max(0, min(100, int(self._state_dict.get("percentage", 50)))) if self.is_on else 0

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        pct = self._state_dict.get("percentage", 50) if percentage is None else percentage
        pct_i = max(1, min(100, int(pct)))
        await self._manager.async_update_device(
            self._device_id, {"state": {"is_on": True, "percentage": pct_i}}
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"is_on": False}})

    async def async_set_percentage(self, percentage: int) -> None:
        pct_i = max(0, min(100, int(percentage)))
        await self._manager.async_update_device(
            self._device_id, {"state": {"is_on": pct_i > 0, "percentage": pct_i}}
        )
