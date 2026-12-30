"""Generic Household Activity Simulator for HA Simulator Lab."""

from __future__ import annotations

import logging
import random
import time
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

from .virtual_devices import VirtualHomeManager

_LOGGER = logging.getLogger(__name__)


class HouseholdActivitySimulator:
    """Simulates a person moving room-to-room across virtual sensors, lights, and cameras."""

    def __init__(self, hass: HomeAssistant, manager: VirtualHomeManager) -> None:
        self.hass = hass
        self._mgr = manager
        self.enabled: bool = False
        self.interval_seconds: int = 45
        self.current_room: str | None = None
        self.current_area_id: str | None = None
        self.last_action: str | None = None
        self.step_count: int = 0
        self._active_sensor_id: str | None = None
        self._active_light_id: str | None = None
        self._active_camera_ids: list[str] = []
        self._unsub_timer: CALLBACK_TYPE | None = None

    def get_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "interval_seconds": self.interval_seconds,
            "current_room": self.current_room,
            "current_area_id": self.current_area_id,
            "last_action": self.last_action,
            "step_count": self.step_count,
        }

    async def async_configure(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "interval_seconds" in payload:
            self.interval_seconds = max(10, min(600, int(payload["interval_seconds"])))
        if "enabled" in payload:
            want = bool(payload["enabled"])
            if want and not self.enabled:
                self.enabled = True
                await self.async_step()
                self._schedule_next()
            elif not want and self.enabled:
                self.enabled = False
                self._cancel_timer()
                await self._clear_active()
                self.current_room = None
                self.current_area_id = None
                self.last_action = "Paused"
        elif self.enabled:
            self._schedule_next()
        return self.get_status()

    @callback
    def _cancel_timer(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None

    @callback
    def async_stop(self) -> None:
        self.enabled = False
        self._cancel_timer()

    @callback
    def _schedule_next(self) -> None:
        self._cancel_timer()
        if not self.enabled:
            return
        self._unsub_timer = async_call_later(
            self.hass, max(10.0, float(self.interval_seconds)), self._handle_timer
        )

    @callback
    def _handle_timer(self, _now: Any) -> None:
        self._unsub_timer = None
        if not self.enabled:
            return
        self.hass.async_create_background_task(
            self._async_tick(), name="ha_simulator_lab_household_tick"
        )

    async def _async_tick(self) -> None:
        try:
            await self.async_step()
        except Exception as err:
            _LOGGER.debug("Household simulator tick error: %s", err)
        finally:
            if self.enabled:
                self._schedule_next()

    async def _clear_active(self) -> None:
        if self._active_sensor_id and self._mgr.get_device(self._active_sensor_id):
            await self._mgr.async_update_device(self._active_sensor_id, {"state": {"is_on": False}})
        self._active_sensor_id = None

        if self._active_light_id and self._mgr.get_device(self._active_light_id):
            await self._mgr.async_update_device(self._active_light_id, {"state": {"is_on": False}})
        self._active_light_id = None

        for cam_id in list(self._active_camera_ids):
            if self._mgr.get_device(cam_id):
                await self._mgr.async_update_device(cam_id, {"state": {"scene": "normal"}})
        self._active_camera_ids.clear()

    async def async_step(self) -> dict[str, Any]:
        """Advance simulated occupancy into another room."""
        await self._clear_active()
        devices = self._mgr.list_devices()
        area_map = {a["area_id"]: a["name"] for a in self._mgr.list_areas()}

        sensors = [
            d for d in devices if d.get("template_id") in ("motion_sensor", "occupancy_sensor")
        ]
        lights = [d for d in devices if d.get("platform") == "light"]
        cameras = [
            d
            for d in devices
            if d.get("platform") == "camera" and d.get("state", {}).get("is_on", True)
        ]

        chosen_area_id: str | None = None
        parts: list[str] = []

        if sensors:
            other = [s for s in sensors if s.get("area_id") != self.current_area_id] or sensors
            sensor = random.choice(other)
            self._active_sensor_id = sensor["id"]
            await self._mgr.async_update_device(sensor["id"], {"state": {"is_on": True}})
            chosen_area_id = sensor.get("area_id")
            parts.append(f"Motion: {sensor.get('name')}")
        elif lights:
            other = [lt for lt in lights if lt.get("area_id") != self.current_area_id] or lights
            light = random.choice(other)
            chosen_area_id = light.get("area_id")
        elif area_map:
            other_areas = [aid for aid in area_map if aid != self.current_area_id] or list(area_map)
            chosen_area_id = random.choice(other_areas)

        room_label = (
            area_map.get(chosen_area_id, chosen_area_id)
            if chosen_area_id
            else "Home"
        )
        self.current_area_id = chosen_area_id
        self.current_room = room_label

        matching_lights = [
            lt for lt in lights if chosen_area_id and lt.get("area_id") == chosen_area_id
        ]
        if matching_lights:
            lt = random.choice(matching_lights)
            self._active_light_id = lt["id"]
            await self._mgr.async_update_device(
                lt["id"], {"state": {"is_on": True, "brightness": random.randint(150, 255)}}
            )
            parts.append(f"Light: {lt.get('name')}")

        matching_cams = [
            cam for cam in cameras if chosen_area_id and cam.get("area_id") == chosen_area_id
        ]
        for cam in matching_cams:
            await self._mgr.async_update_device(cam["id"], {"state": {"scene": "person"}})
            self._active_camera_ids.append(cam["id"])
        if matching_cams:
            parts.append(f"Camera: {matching_cams[0].get('name')}")

        summary = " • ".join(parts) if parts else f"Moved to {room_label}"
        self.step_count += 1
        self.last_action = f"{room_label}: {summary} ({time.strftime('%H:%M:%S')})"
        return self.get_status()
