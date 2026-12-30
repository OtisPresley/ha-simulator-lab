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
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .device_presence_sim import DevicePresenceSimulator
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
    runtime = hass.data[DOMAIN][entry.entry_id]
    vmgr: VirtualHomeManager = runtime["virtual_manager"]
    entities: list[SensorEntity] = [
        SimulatorVirtualSensor(vmgr, rec["id"]) for rec in vmgr.get_devices_for_platform("sensor")
    ]
    presence_sim: DevicePresenceSimulator | None = runtime.get("presence_sim")
    if presence_sim is not None:
        for mac in presence_sim.battery_devices:
            entities.append(SimulatorBatteryPresenceSensor(presence_sim, mac))
        for mac in presence_sim.mobile_devices:
            entities.append(SimulatorMobilePresenceSensor(presence_sim, mac, "battery_level"))
            entities.append(SimulatorMobilePresenceSensor(presence_sim, mac, "wi_fi_connection"))
            entities.append(SimulatorMobilePresenceSensor(presence_sim, mac, "network_type"))
    async_add_entities(entities)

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


class SimulatorBatteryPresenceSensor(SensorEntity):
    """Battery level sensor for a simulated battery-powered client (asleep/awake)."""

    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = "%"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, presence_sim: DevicePresenceSimulator, mac: str) -> None:
        self._sim = presence_sim
        self._mac = mac.lower()
        rec = presence_sim.battery_devices[self._mac]
        self._attr_name = f"{rec['name']} Battery"
        self._attr_unique_id = f"{DOMAIN}_sim_battery_{rec['slug']}"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._sim.add_listener(self._handle_update))

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def _record(self) -> dict[str, Any]:
        return self._sim.battery_devices[self._mac]

    @property
    def device_info(self) -> DeviceInfo:
        rec = self._record
        return DeviceInfo(
            connections={(dr.CONNECTION_NETWORK_MAC, self._mac)},
            identifiers={(DOMAIN, f"sim_battery_{rec['slug']}")},
            name=rec["name"],
            manufacturer=rec["manufacturer"],
            model=rec["model"],
        )

    @property
    def native_value(self) -> int:
        return int(self._record.get("battery_pct", 90))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rec = self._record
        return {
            "mac": self._mac,
            "ip": rec["ip"],
            "power_state": "asleep" if rec.get("asleep") else "awake",
        }


class SimulatorMobilePresenceSensor(SensorEntity):
    """Companion-style mobile sensor (battery_level, wi_fi_connection, network_type)."""

    _attr_should_poll = False

    def __init__(self, presence_sim: DevicePresenceSimulator, mac: str, kind: str) -> None:
        self._sim = presence_sim
        self._mac = mac.lower()
        self._kind = kind
        rec = presence_sim.mobile_devices[self._mac]
        label = {
            "battery_level": "Battery Level",
            "wi_fi_connection": "Wi-Fi Connection",
            "network_type": "Network Type",
        }[kind]
        self._attr_name = f"{rec['name']} {label}"
        self._attr_unique_id = f"{DOMAIN}_sim_mobile_{rec['slug']}_{kind}"
        if kind == "battery_level":
            self._attr_device_class = SensorDeviceClass.BATTERY
            self._attr_native_unit_of_measurement = "%"
            self._attr_state_class = SensorStateClass.MEASUREMENT

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._sim.add_listener(self._handle_update))

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def _record(self) -> dict[str, Any]:
        return self._sim.mobile_devices[self._mac]

    @property
    def device_info(self) -> DeviceInfo:
        rec = self._record
        return DeviceInfo(
            connections={(dr.CONNECTION_NETWORK_MAC, self._mac)},
            identifiers={(DOMAIN, f"sim_mobile_{rec['slug']}")},
            name=rec["name"],
            manufacturer=rec["manufacturer"],
            model=rec["model"],
        )

    @property
    def native_value(self) -> int | str:
        rec = self._record
        if self._kind == "battery_level":
            return int(rec.get("battery_pct", 80))
        if self._kind == "wi_fi_connection":
            if rec.get("away"):
                return "<not connected>"
            return self._sim._vmgr.default_ssid
        return str(rec.get("network_type", "wifi"))
