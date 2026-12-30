"""Device tracker platform for HA Simulator Lab virtual GPS trackers."""

from __future__ import annotations

from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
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
    """Set up virtual GPS device tracker entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [
            SimulatorVirtualTracker(vmgr, rec["id"])
            for rec in vmgr.get_devices_for_platform("device_tracker")
        ]
    )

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
