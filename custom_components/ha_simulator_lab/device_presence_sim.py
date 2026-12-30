"""Generic coordinated Battery Sleep & Mobile Away/Home presence simulator."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

if TYPE_CHECKING:
    from .virtual_devices import VirtualHomeManager

_LOGGER = logging.getLogger(__name__)

# Generic synthetic battery-powered stationary clients matching unifi_pack.py defaults
SIMULATED_BATTERY_DEVICES: list[dict[str, Any]] = [
    {
        "mac": "02:00:00:00:02:04",
        "ip": "10.250.2.53",
        "name": "Lab Door Lock",
        "slug": "lab_door_lock",
        "manufacturer": "HA Simulator Lab",
        "model": "Simulated Wi-Fi Deadbolt",
        "initial_battery": 92,
    },
    {
        "mac": "02:00:00:00:02:05",
        "ip": "10.250.2.54",
        "name": "Lab Vacuum",
        "slug": "lab_vacuum",
        "manufacturer": "HA Simulator Lab",
        "model": "Simulated Robot Vacuum",
        "initial_battery": 97,
    },
]

# Generic synthetic mobile clients matching unifi_pack.py defaults
SIMULATED_MOBILE_DEVICES: list[dict[str, Any]] = [
    {
        "mac": "02:00:00:00:02:02",
        "ip": "10.250.1.51",
        "name": "Lab Phone",
        "slug": "lab_phone",
        "manufacturer": "HA Simulator Lab",
        "model": "Simulated Smartphone",
        "initial_battery": 86,
    },
    {
        "mac": "02:00:00:00:02:03",
        "ip": "10.250.1.52",
        "name": "Lab Tablet",
        "slug": "lab_tablet",
        "manufacturer": "HA Simulator Lab",
        "model": "Simulated Tablet",
        "initial_battery": 79,
    },
]


class DevicePresenceSimulator:
    """Coordinates HA battery/Wi-Fi/GPS entities with optional UniFi/SNMP/ICMP orchestrator."""

    def __init__(
        self,
        hass: HomeAssistant,
        virtual_manager: VirtualHomeManager,
        sync_client_online: Callable[[str, str, bool], Awaitable[None]] | None = None,
    ) -> None:
        self.hass = hass
        self._vmgr = virtual_manager
        self._sync_client_online = sync_client_online

        # Battery Sleep scheduler state (disabled by default)
        self.battery_enabled: bool = False
        self.battery_interval_seconds: int = 120
        self.battery_sleep_count: int = 1
        self.battery_cycle_count: int = 0
        self.battery_last_action: str | None = None
        self._battery_unsub: CALLBACK_TYPE | None = None

        self.battery_devices: dict[str, dict[str, Any]] = {
            d["mac"]: {
                **d,
                "asleep": False,
                "battery_pct": int(d["initial_battery"]),
                "last_changed": 0,
            }
            for d in SIMULATED_BATTERY_DEVICES
        }

        # Mobile Away/Home scheduler state (disabled by default)
        self.mobile_enabled: bool = False
        self.mobile_interval_seconds: int = 180
        self.mobile_cycle_count: int = 0
        self.mobile_last_action: str | None = None
        self._mobile_unsub: CALLBACK_TYPE | None = None

        self.mobile_devices: dict[str, dict[str, Any]] = {
            d["mac"]: {
                **d,
                "away": False,
                "battery_pct": int(d["initial_battery"]),
                "wifi_connection": self._vmgr.default_ssid,
                "network_type": "wifi",
                "last_changed": 0,
            }
            for d in SIMULATED_MOBILE_DEVICES
        }

        self._listeners: list[CALLBACK_TYPE] = []

    def add_listener(self, cb: CALLBACK_TYPE) -> CALLBACK_TYPE:
        self._listeners.append(cb)

        @callback
        def _unsub() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return _unsub

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                pass

    def get_home_coordinates(self) -> tuple[float, float]:
        cfg = getattr(self.hass, "config", None)
        lat = getattr(cfg, "latitude", None)
        lon = getattr(cfg, "longitude", None)
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            return float(lat), float(lon)
        return 37.7749, -122.4194

    def get_mobile_coordinates(self, mac: str) -> tuple[float, float]:
        home_lat, home_lon = self.get_home_coordinates()
        rec = self.mobile_devices.get(mac.lower())
        if rec and rec.get("away"):
            return round(home_lat + 0.065, 6), round(home_lon - 0.055, 6)
        return round(home_lat, 6), round(home_lon, 6)

    def get_battery_status(self) -> dict[str, Any]:
        return {
            "enabled": self.battery_enabled,
            "interval_seconds": self.battery_interval_seconds,
            "sleep_count": self.battery_sleep_count,
            "cycle_count": self.battery_cycle_count,
            "last_action": self.battery_last_action,
            "sleeping_count": sum(1 for d in self.battery_devices.values() if d["asleep"]),
            "devices": [
                {
                    "mac": d["mac"],
                    "ip": d["ip"],
                    "name": d["name"],
                    "model": d["model"],
                    "asleep": d["asleep"],
                    "battery_pct": d["battery_pct"],
                    "last_changed": d["last_changed"],
                }
                for d in self.battery_devices.values()
            ],
        }

    def get_mobile_status(self) -> dict[str, Any]:
        return {
            "enabled": self.mobile_enabled,
            "interval_seconds": self.mobile_interval_seconds,
            "cycle_count": self.mobile_cycle_count,
            "last_action": self.mobile_last_action,
            "away_count": sum(1 for d in self.mobile_devices.values() if d["away"]),
            "devices": [
                {
                    "mac": d["mac"],
                    "ip": d["ip"],
                    "name": d["name"],
                    "model": d["model"],
                    "away": d["away"],
                    "battery_pct": d["battery_pct"],
                    "wifi_connection": "<not connected>" if d["away"] else self._vmgr.default_ssid,
                    "network_type": d["network_type"],
                    "last_changed": d["last_changed"],
                }
                for d in self.mobile_devices.values()
            ],
        }

    async def _sync_orchestrator(self, mac: str, ip: str, online: bool) -> None:
        if self._sync_client_online is None:
            return
        try:
            await self._sync_client_online(mac, ip, online)
        except Exception as err:
            _LOGGER.debug("Presence orchestrator sync skipped for %s: %s", mac, err)

    # ------------------------------------------------------------------
    # Battery Sleep Controls
    # ------------------------------------------------------------------

    async def async_set_battery_sleep(self, mac: str, asleep: bool) -> dict[str, Any]:
        key = str(mac or "").strip().lower()
        rec = self.battery_devices.get(key)
        if not rec:
            raise ValueError(f"Unknown simulated battery device MAC: {mac}")

        rec["asleep"] = bool(asleep)
        rec["last_changed"] = int(time.time())
        if asleep:
            rec["battery_pct"] = max(15, int(rec["battery_pct"]) - random.randint(0, 1))
        else:
            rec["battery_pct"] = min(100, max(20, int(rec["battery_pct"])))

        await self._sync_orchestrator(key, str(rec["ip"]), not rec["asleep"])
        state_word = "Asleep (Wi-Fi sleeping)" if rec["asleep"] else "Awake (Online)"
        self.battery_last_action = f"{rec['name']} -> {state_word} ({time.strftime('%H:%M:%S')})"
        self._notify()
        return self.get_battery_status()

    async def async_step_battery_sleep(self) -> dict[str, Any]:
        prev_sleeping = [m for m, d in self.battery_devices.items() if d["asleep"]]
        for m in prev_sleeping:
            await self.async_set_battery_sleep(m, False)

        all_macs = list(self.battery_devices.keys())
        fresh = [m for m in all_macs if m not in prev_sleeping]
        pool = fresh if len(fresh) >= self.battery_sleep_count else all_macs
        chosen = random.sample(pool, min(self.battery_sleep_count, len(pool)))
        names: list[str] = []
        for m in chosen:
            await self.async_set_battery_sleep(m, True)
            names.append(self.battery_devices[m]["name"])

        self.battery_cycle_count += 1
        self.battery_last_action = (
            f"Sleeping: {', '.join(names)} ({time.strftime('%H:%M:%S')})"
            if names
            else f"All awake ({time.strftime('%H:%M:%S')})"
        )
        self._notify()
        return self.get_battery_status()

    async def async_configure_battery_sleep(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "mac" in payload and "asleep" in payload:
            return await self.async_set_battery_sleep(str(payload["mac"]), bool(payload["asleep"]))
        if payload.get("step_now"):
            return await self.async_step_battery_sleep()

        if "interval_seconds" in payload:
            self.battery_interval_seconds = max(30, min(3600, int(payload["interval_seconds"])))
        if "sleep_count" in payload:
            self.battery_sleep_count = max(
                1, min(len(self.battery_devices), int(payload["sleep_count"]))
            )
        if "enabled" in payload:
            want = bool(payload["enabled"])
            if want and not self.battery_enabled:
                self.battery_enabled = True
                await self.async_step_battery_sleep()
                self._schedule_battery_next()
            elif not want and self.battery_enabled:
                self.battery_enabled = False
                self._cancel_battery_timer()
                for m, d in list(self.battery_devices.items()):
                    if d["asleep"]:
                        await self.async_set_battery_sleep(m, False)
                self.battery_last_action = "Paused (all battery devices awake)"
        elif self.battery_enabled:
            self._schedule_battery_next()
        self._notify()
        return self.get_battery_status()

    @callback
    def _cancel_battery_timer(self) -> None:
        if self._battery_unsub is not None:
            self._battery_unsub()
            self._battery_unsub = None

    @callback
    def _schedule_battery_next(self) -> None:
        self._cancel_battery_timer()
        if not self.battery_enabled:
            return
        self._battery_unsub = async_call_later(
            self.hass, max(30.0, float(self.battery_interval_seconds)), self._handle_battery_timer
        )

    @callback
    def _handle_battery_timer(self, _now: Any) -> None:
        self._battery_unsub = None
        if not self.battery_enabled:
            return
        self.hass.async_create_background_task(
            self._async_battery_tick(), name="ha_simulator_lab_battery_sleep_tick"
        )

    async def _async_battery_tick(self) -> None:
        try:
            await self.async_step_battery_sleep()
        except Exception as err:
            _LOGGER.debug("Battery sleep tick error: %s", err)
        finally:
            if self.battery_enabled:
                self._schedule_battery_next()

    # ------------------------------------------------------------------
    # Mobile Away / Home Controls
    # ------------------------------------------------------------------

    async def async_set_mobile_away(self, mac: str, away: bool) -> dict[str, Any]:
        key = str(mac or "").strip().lower()
        rec = self.mobile_devices.get(key)
        if not rec:
            raise ValueError(f"Unknown simulated mobile device MAC: {mac}")

        rec["away"] = bool(away)
        rec["last_changed"] = int(time.time())
        if rec["away"]:
            rec["wifi_connection"] = "<not connected>"
            rec["network_type"] = "cellular"
            rec["battery_pct"] = max(20, int(rec["battery_pct"]) - random.randint(1, 3))
        else:
            rec["wifi_connection"] = self._vmgr.default_ssid
            rec["network_type"] = "wifi"
            rec["battery_pct"] = min(100, int(rec["battery_pct"]) + random.randint(1, 5))

        await self._sync_orchestrator(key, str(rec["ip"]), not rec["away"])
        state_word = "Away (Cellular / GPS not_home)" if rec["away"] else "Home (Wi-Fi / GPS home)"
        self.mobile_last_action = f"{rec['name']} -> {state_word} ({time.strftime('%H:%M:%S')})"
        self._notify()
        return self.get_mobile_status()

    async def async_step_mobile_presence(self) -> dict[str, Any]:
        away_macs = [m for m, d in self.mobile_devices.items() if d["away"]]
        home_macs = [m for m, d in self.mobile_devices.items() if not d["away"]]

        if away_macs:
            target = away_macs[0]
            await self.async_set_mobile_away(target, False)
            verb = f"{self.mobile_devices[target]['name']} arrived Home"
        elif home_macs:
            target = random.choice(home_macs)
            await self.async_set_mobile_away(target, True)
            verb = f"{self.mobile_devices[target]['name']} left (Away)"
        else:
            verb = "No mobile devices configured"

        self.mobile_cycle_count += 1
        self.mobile_last_action = f"{verb} ({time.strftime('%H:%M:%S')})"
        self._notify()
        return self.get_mobile_status()

    async def async_configure_mobile_presence(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "mac" in payload and "away" in payload:
            return await self.async_set_mobile_away(str(payload["mac"]), bool(payload["away"]))
        if payload.get("step_now"):
            return await self.async_step_mobile_presence()

        if "interval_seconds" in payload:
            self.mobile_interval_seconds = max(30, min(3600, int(payload["interval_seconds"])))
        if "enabled" in payload:
            want = bool(payload["enabled"])
            if want and not self.mobile_enabled:
                self.mobile_enabled = True
                await self.async_step_mobile_presence()
                self._schedule_mobile_next()
            elif not want and self.mobile_enabled:
                self.mobile_enabled = False
                self._cancel_mobile_timer()
                for m, d in list(self.mobile_devices.items()):
                    if d["away"]:
                        await self.async_set_mobile_away(m, False)
                self.mobile_last_action = "Paused (all mobile devices Home)"
        elif self.mobile_enabled:
            self._schedule_mobile_next()
        self._notify()
        return self.get_mobile_status()

    @callback
    def _cancel_mobile_timer(self) -> None:
        if self._mobile_unsub is not None:
            self._mobile_unsub()
            self._mobile_unsub = None

    @callback
    def _schedule_mobile_next(self) -> None:
        self._cancel_mobile_timer()
        if not self.mobile_enabled:
            return
        self._mobile_unsub = async_call_later(
            self.hass, max(30.0, float(self.mobile_interval_seconds)), self._handle_mobile_timer
        )

    @callback
    def _handle_mobile_timer(self, _now: Any) -> None:
        self._mobile_unsub = None
        if not self.mobile_enabled:
            return
        self.hass.async_create_background_task(
            self._async_mobile_tick(), name="ha_simulator_lab_mobile_presence_tick"
        )

    async def _async_mobile_tick(self) -> None:
        try:
            await self.async_step_mobile_presence()
        except Exception as err:
            _LOGGER.debug("Mobile presence tick error: %s", err)
        finally:
            if self.mobile_enabled:
                self._schedule_mobile_next()

    @callback
    def async_stop(self) -> None:
        """Cancel all timers cleanly on unload or Home Assistant stop."""
        self.battery_enabled = False
        self.mobile_enabled = False
        self._cancel_battery_timer()
        self._cancel_mobile_timer()
