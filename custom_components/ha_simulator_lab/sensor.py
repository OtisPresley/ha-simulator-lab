"""Sensor platform for HA Simulator Lab virtual numeric sensors."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SimulatorVirtualEntity
from .virtual_devices import VirtualHomeManager

SENSOR_CLASS_MAP: dict[str, SensorDeviceClass] = {
    "temperature": SensorDeviceClass.TEMPERATURE,
    "humidity": SensorDeviceClass.HUMIDITY,
    "power": SensorDeviceClass.POWER,
    "battery": SensorDeviceClass.BATTERY,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up virtual sensor entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [SimulatorVirtualSensor(vmgr, rec["id"]) for rec in vmgr.get_devices_for_platform("sensor")]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualSensor(vmgr, rec["id"])])

    vmgr.register_platform_adder("sensor", _add)


class SimulatorVirtualSensor(SimulatorVirtualEntity, SensorEntity):
    """Virtual temperature, humidity, power, or battery sensor."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def device_class(self) -> SensorDeviceClass | None:
        dc = self._record.get("device_class")
        return SENSOR_CLASS_MAP.get(str(dc)) if dc else None

    @property
    def native_unit_of_measurement(self) -> str | None:
        unit = self._record.get("unit")
        return str(unit) if unit else None

    @property
    def native_value(self) -> float | int | None:
        val = self._state_dict.get("value")
        return val if isinstance(val, (int, float)) else None
