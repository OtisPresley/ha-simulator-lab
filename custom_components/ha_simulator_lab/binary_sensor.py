"""Binary sensor platform for HA Simulator Lab virtual sensors."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SimulatorVirtualEntity
from .virtual_devices import VirtualHomeManager

BIN_CLASS_MAP: dict[str, BinarySensorDeviceClass] = {
    "motion": BinarySensorDeviceClass.MOTION,
    "occupancy": BinarySensorDeviceClass.OCCUPANCY,
    "door": BinarySensorDeviceClass.DOOR,
    "window": BinarySensorDeviceClass.WINDOW,
    "moisture": BinarySensorDeviceClass.MOISTURE,
    "problem": BinarySensorDeviceClass.PROBLEM,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up virtual binary sensor entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [
            SimulatorVirtualBinarySensor(vmgr, rec["id"])
            for rec in vmgr.get_devices_for_platform("binary_sensor")
        ]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualBinarySensor(vmgr, rec["id"])])

    vmgr.register_platform_adder("binary_sensor", _add)


class SimulatorVirtualBinarySensor(SimulatorVirtualEntity, BinarySensorEntity):
    """Virtual motion, occupancy, door, window, leak, or problem binary sensor."""

    @property
    def device_class(self) -> BinarySensorDeviceClass | None:
        dc = self._record.get("device_class")
        return BIN_CLASS_MAP.get(str(dc)) if dc else None

    @property
    def is_on(self) -> bool:
        return bool(self._state_dict.get("is_on", False))
