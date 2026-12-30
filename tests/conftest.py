"""Lightweight Home Assistant stubs for standalone pytest runs."""

from __future__ import annotations

import sys
import types
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


def _ensure_mod(name: str) -> types.ModuleType:
    if name in sys.modules:
        return sys.modules[name]
    mod = types.ModuleType(name)
    sys.modules[name] = mod
    if "." in name:
        parent_name, child = name.rsplit(".", 1)
        setattr(_ensure_mod(parent_name), child, mod)
    return mod


if "voluptuous" not in sys.modules:
    vol = _ensure_mod("voluptuous")
    vol.Required = lambda k, default=None: k
    vol.Optional = lambda k, default=None: k
    vol.Schema = lambda s: s
    vol.Coerce = lambda t: t
    vol.Any = lambda *args: args

if "homeassistant" not in sys.modules:
    ha_core = _ensure_mod("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_core.ServiceCall = object
    ha_core.CALLBACK_TYPE = Any
    ha_core.callback = lambda fn: fn

    ha_const = _ensure_mod("homeassistant.const")
    ha_const.EVENT_HOMEASSISTANT_STOP = "homeassistant_stop"

    class _UnitOfTemperature(StrEnum):
        FAHRENHEIT = "°F"
        CELSIUS = "°C"

    ha_const.UnitOfTemperature = _UnitOfTemperature

    ha_event = _ensure_mod("homeassistant.helpers.event")
    ha_event.async_call_later = lambda hass, delay, cb: (lambda: None)

    ha_exc = _ensure_mod("homeassistant.exceptions")
    ha_exc.HomeAssistantError = type("HomeAssistantError", (Exception,), {})

    ha_cfg = _ensure_mod("homeassistant.config_entries")
    ha_cfg.ConfigEntry = object
    ha_cfg.ConfigFlowResult = dict

    class _ConfigFlow:
        def __init_subclass__(cls, domain: str | None = None, **kwargs: Any) -> None:
            super().__init_subclass__(**kwargs)
            cls.domain = domain

    ha_cfg.ConfigFlow = _ConfigFlow
    ha_cfg.OptionsFlow = object

    ha_flow = _ensure_mod("homeassistant.data_entry_flow")
    ha_flow.FlowResult = dict

    ha_http = _ensure_mod("homeassistant.components.http")
    ha_http.StaticPathConfig = lambda url_path, path, cache_headers=False: (url_path, path, cache_headers)

    ha_fe = _ensure_mod("homeassistant.components.frontend")
    ha_fe.add_extra_js_url = lambda hass, url: None
    ha_fe.async_remove_panel = lambda hass, url_path: None

    ha_panel = _ensure_mod("homeassistant.components.panel_custom")
    ha_panel.async_register_panel = lambda *args, **kwargs: None

    ha_ws = _ensure_mod("homeassistant.components.websocket_api")
    ha_ws.ActiveConnection = object
    ha_ws.async_register_command = lambda hass, cmd: None

    def _deco(fn):
        def _wrapped(*args, **kwargs):
            return fn(*args, **kwargs)

        _wrapped.__wrapped__ = fn
        return _wrapped

    ha_ws.websocket_command = lambda schema: _deco
    ha_ws.require_admin = _deco
    ha_ws.async_response = _deco

    ha_svc = _ensure_mod("homeassistant.helpers.service")
    ha_svc.async_register_admin_service = lambda *args, **kwargs: None

    ha_ar = _ensure_mod("homeassistant.helpers.area_registry")
    ha_ar.async_get = lambda hass: None

    ha_fr = _ensure_mod("homeassistant.helpers.floor_registry")
    ha_fr.async_get = lambda hass: None

    ha_dr = _ensure_mod("homeassistant.helpers.device_registry")
    ha_dr.async_get = lambda hass: None

    @dataclass
    class _DeviceInfo:
        identifiers: set[tuple[str, str]] = field(default_factory=set)
        name: str | None = None
        manufacturer: str | None = None
        model: str | None = None

    ha_dr.DeviceInfo = _DeviceInfo

    ha_er = _ensure_mod("homeassistant.helpers.entity_registry")
    ha_er.async_get = lambda hass: None

    ha_aiohttp = _ensure_mod("homeassistant.helpers.aiohttp_client")
    ha_aiohttp.async_get_clientsession = lambda hass: None

    ha_ent = _ensure_mod("homeassistant.helpers.entity")

    class _Entity:
        def async_on_remove(self, fn):
            pass

        async def async_added_to_hass(self):
            pass

        def async_write_ha_state(self):
            pass

    ha_ent.Entity = _Entity

    ha_ep = _ensure_mod("homeassistant.helpers.entity_platform")
    ha_ep.AddEntitiesCallback = Any

    ha_store = _ensure_mod("homeassistant.helpers.storage")

    class _Store:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, hass, version, key) -> None:
            self.data = None

        async def async_load(self):
            return self.data

        async def async_save(self, data):
            self.data = data

    ha_store.Store = _Store

    # 13 Platform stubs
    ha_light = _ensure_mod("homeassistant.components.light")
    ha_light.LightEntity = _Entity
    ha_light.ATTR_BRIGHTNESS = "brightness"
    ha_light.ColorMode = types.SimpleNamespace(BRIGHTNESS="brightness")

    ha_switch = _ensure_mod("homeassistant.components.switch")
    ha_switch.SwitchEntity = _Entity

    ha_bs = _ensure_mod("homeassistant.components.binary_sensor")
    ha_bs.BinarySensorEntity = _Entity

    class _BinDC(StrEnum):
        MOTION = "motion"
        OCCUPANCY = "occupancy"
        DOOR = "door"
        WINDOW = "window"
        MOISTURE = "moisture"
        PROBLEM = "problem"

    ha_bs.BinarySensorDeviceClass = _BinDC

    ha_sensor = _ensure_mod("homeassistant.components.sensor")
    ha_sensor.SensorEntity = _Entity

    class _SensorDC(StrEnum):
        TEMPERATURE = "temperature"
        HUMIDITY = "humidity"
        POWER = "power"
        BATTERY = "battery"

    class _SensorSC(StrEnum):
        MEASUREMENT = "measurement"

    ha_sensor.SensorDeviceClass = _SensorDC
    ha_sensor.SensorStateClass = _SensorSC

    ha_lock = _ensure_mod("homeassistant.components.lock")
    ha_lock.LockEntity = _Entity

    ha_cover = _ensure_mod("homeassistant.components.cover")
    ha_cover.CoverEntity = _Entity
    ha_cover.ATTR_POSITION = "position"
    ha_cover.CoverDeviceClass = types.SimpleNamespace(BLIND="blind")
    ha_cover.CoverEntityFeature = types.SimpleNamespace(OPEN=1, CLOSE=2, SET_POSITION=4)

    ha_fan = _ensure_mod("homeassistant.components.fan")
    ha_fan.FanEntity = _Entity
    ha_fan.FanEntityFeature = types.SimpleNamespace(SET_SPEED=1, TURN_ON=2, TURN_OFF=4)

    ha_mp = _ensure_mod("homeassistant.components.media_player")
    ha_mp.MediaPlayerEntity = _Entity
    ha_mp.MediaPlayerEntityFeature = types.SimpleNamespace(
        PLAY=1, PAUSE=2, STOP=4, TURN_ON=8, TURN_OFF=16,
        VOLUME_SET=32, VOLUME_MUTE=64, NEXT_TRACK=128, PREVIOUS_TRACK=256, PLAY_MEDIA=512,
    )

    class _MPState(StrEnum):
        PLAYING = "playing"
        PAUSED = "paused"
        IDLE = "idle"
        OFF = "off"

    ha_mp.MediaPlayerState = _MPState
    ha_mp.MediaType = types.SimpleNamespace(MUSIC="music")

    ha_cam = _ensure_mod("homeassistant.components.camera")

    class _Camera(_Entity):
        content_type = "image/jpeg"

        def __init__(self) -> None:
            self.access_tokens = ["tok"]

    ha_cam.Camera = _Camera
    ha_cam.CameraEntityFeature = types.SimpleNamespace(ON_OFF=1, STREAM=2)

    ha_clim = _ensure_mod("homeassistant.components.climate")
    ha_clim.ClimateEntity = _Entity
    ha_clim.ATTR_TEMPERATURE = "temperature"
    ha_clim.ClimateEntityFeature = types.SimpleNamespace(TARGET_TEMPERATURE=1)

    class _HVACMode(StrEnum):
        OFF = "off"
        HEAT = "heat"
        COOL = "cool"
        HEAT_COOL = "heat_cool"

    class _HVACAction(StrEnum):
        OFF = "off"
        HEATING = "heating"
        COOLING = "cooling"
        IDLE = "idle"

    ha_clim.HVACMode = _HVACMode
    ha_clim.HVACAction = _HVACAction

    ha_vac = _ensure_mod("homeassistant.components.vacuum")
    ha_vac.StateVacuumEntity = _Entity
    ha_vac.VacuumEntityFeature = types.SimpleNamespace(START=1, PAUSE=2, STOP=4, RETURN_HOME=8, LOCATE=16)

    class _VacActivity(StrEnum):
        CLEANING = "cleaning"
        DOCKED = "docked"
        PAUSED = "paused"
        IDLE = "idle"
        RETURNING = "returning"
        ERROR = "error"

    ha_vac.VacuumActivity = _VacActivity

    ha_alarm = _ensure_mod("homeassistant.components.alarm_control_panel")
    ha_alarm.AlarmControlPanelEntity = _Entity
    ha_alarm.AlarmControlPanelEntityFeature = types.SimpleNamespace(
        ARM_HOME=1, ARM_AWAY=2, ARM_NIGHT=4, TRIGGER=8
    )

    class _AlarmState(StrEnum):
        DISARMED = "disarmed"
        ARMED_HOME = "armed_home"
        ARMED_AWAY = "armed_away"
        ARMED_NIGHT = "armed_night"
        TRIGGERED = "triggered"

    ha_alarm.AlarmControlPanelState = _AlarmState

    ha_dt = _ensure_mod("homeassistant.components.device_tracker")
    ha_dt.TrackerEntity = _Entity

    class _SourceType(StrEnum):
        GPS = "gps"

    ha_dt.SourceType = _SourceType
