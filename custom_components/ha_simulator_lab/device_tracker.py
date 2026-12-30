"""Device tracker platform for HA Simulator Lab virtual GPS trackers."""

from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .device_presence_sim import DevicePresenceSimulator
from .entity import SimulatorVirtualEntity
from .virtual_devices import VirtualHomeManager


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up virtual GPS device tracker entities."""
    runtime = hass.data[DOMAIN][entry.entry_id]
    vmgr: VirtualHomeManager = runtime["virtual_manager"]
    entities: list[TrackerEntity] = [
        SimulatorVirtualTracker(vmgr, rec["id"])
        for rec in vmgr.get_devices_for_platform("device_tracker")
    ]
    presence_sim: DevicePresenceSimulator | None = runtime.get("presence_sim")
    if presence_sim is not None:
        for mac in presence_sim.mobile_devices:
            entities.append(SimulatorMobilePresenceTracker(presence_sim, mac))
    async_add_entities(entities)

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualTracker(vmgr, rec["id"])])

    vmgr.register_platform_adder("device_tracker", _add)


class SimulatorVirtualTracker(SimulatorVirtualEntity, TrackerEntity):
    """Virtual GPS tracker using coordinates (no deprecated location_name/battery_level overrides)."""

    @property
    def _home_coords(self) -> tuple[float, float]:
        cfg = getattr(getattr(self, "hass", None), "config", None)
        lat = getattr(cfg, "latitude", None)
        lon = getattr(cfg, "longitude", None)
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            return float(lat), float(lon)
        return 37.7749, -122.4194

    @property
    def source_type(self) -> SourceType:
        return SourceType.GPS

    @property
    def latitude(self) -> float:
        lat, _ = self._home_coords
        return round(lat + 0.065, 6) if self._state_dict.get("away") else round(lat, 6)

    @property
    def longitude(self) -> float:
        _, lon = self._home_coords
        return round(lon - 0.055, 6) if self._state_dict.get("away") else round(lon, 6)

    @property
    def location_accuracy(self) -> int:
        return 15

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        away = bool(self._state_dict.get("away", False))
        return {
            "simulated_away": away,
            "wifi_ssid": "<not connected>" if away else self._manager.default_ssid,
            "battery_pct": int(self._state_dict.get("battery_pct", 86)),
        }


class SimulatorMobilePresenceTracker(TrackerEntity):
    """GPS TrackerEntity bound to a simulated mobile client's MAC address."""

    _attr_should_poll = False

    def __init__(self, presence_sim: DevicePresenceSimulator, mac: str) -> None:
        self._sim = presence_sim
        self._mac = mac.lower()
        rec = presence_sim.mobile_devices[self._mac]
        self._attr_name = rec["name"]
        self._attr_unique_id = f"{DOMAIN}_mobile_gps_{rec['slug']}"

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
    def source_type(self) -> SourceType:
        return SourceType.GPS

    @property
    def latitude(self) -> float:
        return self._sim.get_mobile_coordinates(self._mac)[0]

    @property
    def longitude(self) -> float:
        return self._sim.get_mobile_coordinates(self._mac)[1]

    @property
    def location_accuracy(self) -> int:
        return 15

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rec = self._record
        away = bool(rec.get("away"))
        return {
            "mac": self._mac,
            "ip": rec["ip"],
            "wifi_connection": "<not connected>" if away else self._sim._vmgr.default_ssid,
            "network_type": rec["network_type"],
            "simulated_away": away,
        }
