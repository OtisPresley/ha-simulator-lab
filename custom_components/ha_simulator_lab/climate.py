"""Climate platform for HA Simulator Lab virtual thermostats."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_TEMPERATURE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SimulatorVirtualEntity
from .virtual_devices import VirtualHomeManager

_MODE_MAP: dict[str, HVACMode] = {
    "off": HVACMode.OFF,
    "heat": HVACMode.HEAT,
    "cool": HVACMode.COOL,
    "heat_cool": HVACMode.HEAT_COOL,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up virtual climate entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [SimulatorVirtualClimate(vmgr, rec["id"]) for rec in vmgr.get_devices_for_platform("climate")]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualClimate(vmgr, rec["id"])])

    vmgr.register_platform_adder("climate", _add)


class SimulatorVirtualClimate(SimulatorVirtualEntity, ClimateEntity):
    """Virtual smart thermostat."""

    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL]
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_min_temp = 50.0
    _attr_max_temp = 90.0

    @property
    def hvac_mode(self) -> HVACMode:
        raw = str(self._state_dict.get("hvac_mode", "heat_cool")).lower()
        return _MODE_MAP.get(raw, HVACMode.HEAT_COOL)

    @property
    def native_target_temperature(self) -> float:
        return float(self._state_dict.get("target_temperature", 71.0))

    @property
    def native_current_temperature(self) -> float:
        return float(self._state_dict.get("current_temperature", 70.5))

    @property
    def hvac_action(self) -> HVACAction:
        mode = self.hvac_mode
        if mode == HVACMode.OFF:
            return HVACAction.OFF
        cur = self.native_current_temperature
        tgt = self.native_target_temperature
        if mode in (HVACMode.HEAT, HVACMode.HEAT_COOL) and cur < tgt - 0.5:
            return HVACAction.HEATING
        if mode in (HVACMode.COOL, HVACMode.HEAT_COOL) and cur > tgt + 0.5:
            return HVACAction.COOLING
        return HVACAction.IDLE

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._manager.async_update_device(
            self._device_id, {"state": {"hvac_mode": str(hvac_mode)}}
        )

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if ATTR_TEMPERATURE in kwargs:
            temp = max(self._attr_min_temp, min(self._attr_max_temp, float(kwargs[ATTR_TEMPERATURE])))
            await self._manager.async_update_device(
                self._device_id, {"state": {"target_temperature": round(temp, 1)}}
            )
