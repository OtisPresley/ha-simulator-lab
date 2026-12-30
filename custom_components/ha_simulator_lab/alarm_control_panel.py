"""Alarm control panel platform for HA Simulator Lab virtual security panels."""

from __future__ import annotations

from typing import Any

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import SimulatorVirtualEntity
from .virtual_devices import VirtualHomeManager

_STATE_MAP: dict[str, AlarmControlPanelState] = {
    "disarmed": AlarmControlPanelState.DISARMED,
    "armed_home": AlarmControlPanelState.ARMED_HOME,
    "armed_away": AlarmControlPanelState.ARMED_AWAY,
    "armed_night": AlarmControlPanelState.ARMED_NIGHT,
    "triggered": AlarmControlPanelState.TRIGGERED,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up virtual alarm control panel entities."""
    vmgr: VirtualHomeManager = hass.data[DOMAIN][entry.entry_id]["virtual_manager"]
    async_add_entities(
        [
            SimulatorVirtualAlarmPanel(vmgr, rec["id"])
            for rec in vmgr.get_devices_for_platform("alarm_control_panel")
        ]
    )

    @callback
    def _add(rec: dict[str, Any]) -> None:
        async_add_entities([SimulatorVirtualAlarmPanel(vmgr, rec["id"])])

    vmgr.register_platform_adder("alarm_control_panel", _add)


class SimulatorVirtualAlarmPanel(SimulatorVirtualEntity, AlarmControlPanelEntity):
    """Virtual security alarm control panel."""

    _attr_code_arm_required = False
    _attr_supported_features = (
        AlarmControlPanelEntityFeature.ARM_HOME
        | AlarmControlPanelEntityFeature.ARM_AWAY
        | AlarmControlPanelEntityFeature.ARM_NIGHT
        | AlarmControlPanelEntityFeature.TRIGGER
    )

    @property
    def alarm_state(self) -> AlarmControlPanelState:
        raw = str(self._state_dict.get("alarm_state", "disarmed")).lower()
        return _STATE_MAP.get(raw, AlarmControlPanelState.DISARMED)

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"alarm_state": "disarmed"}})

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"alarm_state": "armed_home"}})

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"alarm_state": "armed_away"}})

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"alarm_state": "armed_night"}})

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        await self._manager.async_update_device(self._device_id, {"state": {"alarm_state": "triggered"}})
