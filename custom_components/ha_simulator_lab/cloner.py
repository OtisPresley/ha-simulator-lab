"""Live Home Assistant API cloner and registry/snapshot file importer.

Ephemeral Long-Lived Access Tokens are used strictly in memory for live
cloning and are never logged, persisted, or returned in responses.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
import urllib.parse
import uuid
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .config_flow import validate_http_url
from .const import (
    DEFAULT_SSID,
    DEMO_TRACKS,
    PLATFORMS,
    PROFILE_SCHEMA_VERSION,
    VIRTUAL_DEVICE_TEMPLATES,
)

try:
    import aiohttp
except ImportError:  # pragma: no cover - standalone tests without aiohttp installed
    aiohttp = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)

CLONEABLE_DOMAINS: tuple[str, ...] = tuple(PLATFORMS)
MAX_CLONE_DEVICES = 500
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
SUPPORTED_PROTOCOLS: tuple[str, ...] = (
    "snmp",
    "unifi",
    "mqtt",
    "modbus",
    "http_rest",
    "mdns_ssdp",
    "av_matrix",
    "generic",
)

_SECRET_KEY_RE = re.compile(
    r"(?:password|passwd|secret|token|api[_-]?key|auth(?:orization)?|cookie|"
    r"passphrase|psk|community|pin|lock[_-]?code|private[_-]?key)",
    re.IGNORECASE,
)

_IPV4_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b"
)
_MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")

_BINARY_SENSOR_CLASS_MAP: dict[str, str] = {
    "motion": "motion_sensor",
    "moving": "motion_sensor",
    "vibration": "motion_sensor",
    "occupancy": "occupancy_sensor",
    "presence": "occupancy_sensor",
    "door": "door_sensor",
    "window": "door_sensor",
    "opening": "door_sensor",
    "garage_door": "door_sensor",
    "moisture": "leak_sensor",
    "leak": "leak_sensor",
}

_SENSOR_CLASS_MAP: dict[str, str] = {
    "temperature": "temperature_sensor",
    "humidity": "humidity_sensor",
    "power": "power_sensor",
    "battery": "battery_sensor",
}

_SENSOR_UNIT_MAP: dict[str, str] = {
    "°f": "temperature_sensor",
    "°c": "temperature_sensor",
    "f": "temperature_sensor",
    "c": "temperature_sensor",
    "w": "power_sensor",
    "kw": "power_sensor",
}

_VACUUM_STATES = frozenset({"cleaning", "docked", "paused", "idle", "returning", "error"})
_ALARM_STATES = frozenset({"disarmed", "armed_home", "armed_away", "armed_night", "triggered"})
_HVAC_MODES = frozenset({"off", "heat", "cool", "heat_cool"})
_PLAYBACK_STATES = frozenset({"playing", "paused", "idle", "off"})

_ANON_SSID_KEYS = frozenset({"ssid", "wifi_ssid"})
_ANON_COORD_KEYS = frozenset({"latitude", "longitude", "lat", "lon"})
_ANON_HOST_KEYS = frozenset({"hostname", "host", "dns_name"})
_ANON_SERIAL_KEYS = frozenset({"serial", "serial_number"})


def _safe_float(val: Any, fallback: float) -> float:
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return fallback
    if parsed != parsed:  # NaN check
        return fallback
    return parsed


def _safe_int(val: Any, fallback: int, *, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        parsed = int(round(float(val)))
    except (TypeError, ValueError):
        return fallback
    if minimum is not None:
        parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def scrub_secrets(obj: Any) -> Any:
    """Recursively copy JSON-like structures and redact secret-bearing keys."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for key, value in obj.items():
            key_str = str(key)
            if _SECRET_KEY_RE.search(key_str):
                out[key_str] = "<redacted>"
            else:
                out[key_str] = scrub_secrets(value)
        return out
    if isinstance(obj, list):
        return [scrub_secrets(item) for item in obj]
    return copy.deepcopy(obj)


class _ProtocolAnonymizer:
    """Deterministic anonymizer for protocol snapshot payloads."""

    def __init__(self) -> None:
        self._ip_map: dict[str, str] = {}
        self._mac_map: dict[str, str] = {}
        self._host_map: dict[str, str] = {}
        self._serial_map: dict[str, str] = {}

    def _map_ip(self, ip_str: str) -> str:
        existing = self._ip_map.get(ip_str)
        if existing is not None:
            return existing
        idx = len(self._ip_map) + 1
        a_idx = ((idx - 1) // 250) + 1
        b_idx = ((idx - 1) % 250) + 1
        fake = f"10.250.{a_idx}.{b_idx}"
        self._ip_map[ip_str] = fake
        return fake

    def _map_mac(self, mac_str: str) -> str:
        norm = mac_str.lower().replace("-", ":")
        existing = self._mac_map.get(norm)
        if existing is not None:
            return existing
        idx = len(self._mac_map) + 1
        b3 = (idx >> 16) & 0xFF
        b4 = (idx >> 8) & 0xFF
        b5 = idx & 0xFF
        fake = f"02:00:00:{b3:02x}:{b4:02x}:{b5:02x}"
        self._mac_map[norm] = fake
        return fake

    def _map_host(self, host_str: str) -> str:
        norm = host_str.strip().lower()
        existing = self._host_map.get(norm)
        if existing is not None:
            return existing
        fake = f"sim-host-{len(self._host_map) + 1}"
        self._host_map[norm] = fake
        return fake

    def _map_serial(self, serial_str: str) -> str:
        norm = serial_str.strip().upper()
        existing = self._serial_map.get(norm)
        if existing is not None:
            return existing
        fake = f"SIM-SN-{len(self._serial_map) + 1:04d}"
        self._serial_map[norm] = fake
        return fake

    def _anon_string(self, text: str) -> str:
        text = _MAC_RE.sub(lambda m: self._map_mac(m.group(0)), text)
        text = _IPV4_RE.sub(lambda m: self._map_ip(m.group(0)), text)
        return text

    def transform(self, obj: Any) -> Any:
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for key, value in obj.items():
                key_str = str(key)
                key_low = key_str.lower()
                if key_low in _ANON_SSID_KEYS and isinstance(value, str):
                    out[key_str] = DEFAULT_SSID
                elif key_low in _ANON_COORD_KEYS and isinstance(value, (int, float, str)):
                    out[key_str] = 0.0
                elif key_low in _ANON_HOST_KEYS and isinstance(value, str) and value.strip():
                    out[key_str] = self._map_host(value)
                elif key_low in _ANON_SERIAL_KEYS and isinstance(value, str) and value.strip():
                    out[key_str] = self._map_serial(value)
                else:
                    out[key_str] = self.transform(value)
            return out
        if isinstance(obj, list):
            return [self.transform(item) for item in obj]
        if isinstance(obj, str):
            return self._anon_string(obj)
        return copy.deepcopy(obj)


def anonymize_protocol_payload(obj: Any) -> Any:
    """Scrub secrets and deterministically anonymize network identifiers."""
    scrubbed = scrub_secrets(obj)
    return _ProtocolAnonymizer().transform(scrubbed)


def _normalize_domains(domains: list[str] | tuple[str, ...] | None) -> set[str]:
    if domains is None:
        return set(CLONEABLE_DOMAINS)
    return {str(d).strip().lower() for d in domains if str(d).strip().lower() in CLONEABLE_DOMAINS}


def _resolve_sensor_template(attrs: dict[str, Any]) -> str | None:
    dclass = str(attrs.get("device_class") or "").strip().lower()
    if dclass in _SENSOR_CLASS_MAP:
        return _SENSOR_CLASS_MAP[dclass]
    unit = str(attrs.get("unit_of_measurement") or "").strip().lower()
    if unit in _SENSOR_UNIT_MAP:
        return _SENSOR_UNIT_MAP[unit]
    return None


def map_entity_to_virtual_device(
    entity_id: str,
    state: str | None,
    attrs: dict[str, Any] | None,
    *,
    name_override: str | None = None,
    area_name: str | None = None,
    anonymize: bool = False,
    anon_index: int = 1,
) -> tuple[dict[str, Any] | None, str | None]:
    """Map an HA entity state/registry entry to a Simulator Lab device record."""
    if not entity_id or "." not in entity_id:
        return None, "invalid_entity_id"

    domain, obj_id = entity_id.split(".", 1)
    domain = domain.strip().lower()
    if domain not in CLONEABLE_DOMAINS:
        return None, "unsupported_domain"

    raw_attrs = attrs if isinstance(attrs, dict) else {}
    raw_state = str(state).strip().lower() if state is not None else ""
    dclass = str(raw_attrs.get("device_class") or "").strip().lower()

    template_id: str | None = None
    state_out: dict[str, Any] = {}

    if domain == "light":
        template_id = "light"
        is_on = raw_state == "on"
        brightness = _safe_int(raw_attrs.get("brightness"), 200 if is_on else 0, minimum=0, maximum=255)
        state_out = {"is_on": is_on, "brightness": brightness}
    elif domain == "switch":
        template_id = "switch"
        state_out = {"is_on": raw_state == "on"}
    elif domain == "lock":
        template_id = "lock"
        state_out = {"is_locked": raw_state != "unlocked"}
    elif domain == "binary_sensor":
        template_id = _BINARY_SENSOR_CLASS_MAP.get(dclass, "motion_sensor")
        state_out = {"is_on": raw_state == "on"}
    elif domain == "sensor":
        template_id = _resolve_sensor_template(raw_attrs)
        if template_id is None:
            return None, "unsupported_sensor_class"
        default_val = {
            "temperature_sensor": 71.0,
            "humidity_sensor": 45.0,
            "power_sensor": 120.0,
            "battery_sensor": 92.0,
        }[template_id]
        state_out = {"value": _safe_float(raw_state, default_val)}
    elif domain == "cover":
        template_id = "cover"
        if "current_position" in raw_attrs and raw_attrs.get("current_position") is not None:
            pos = _safe_int(raw_attrs.get("current_position"), 100, minimum=0, maximum=100)
        else:
            pos = 0 if raw_state == "closed" else 100
        state_out = {"position": pos, "is_closed": raw_state == "closed" or pos == 0}
    elif domain == "fan":
        template_id = "fan"
        is_on = raw_state == "on"
        pct = _safe_int(raw_attrs.get("percentage"), 50 if is_on else 0, minimum=0, maximum=100)
        state_out = {"is_on": is_on, "percentage": pct}
    elif domain == "media_player":
        template_id = "media_player"
        playback = raw_state if raw_state in _PLAYBACK_STATES else "idle"
        vol = _safe_float(raw_attrs.get("volume_level"), 0.65)
        vol = max(0.0, min(1.0, round(vol, 2)))
        muted = bool(raw_attrs.get("is_volume_muted", False))
        if anonymize:
            track = DEMO_TRACKS[(max(1, anon_index) - 1) % len(DEMO_TRACKS)]
            title, artist, album = track
        else:
            title = str(raw_attrs.get("media_title") or DEMO_TRACKS[0][0])
            artist = str(raw_attrs.get("media_artist") or DEMO_TRACKS[0][1])
            album = str(raw_attrs.get("media_album_name") or DEMO_TRACKS[0][2])
        state_out = {
            "playback_state": playback,
            "volume_level": vol,
            "is_volume_muted": muted,
            "media_title": title,
            "media_artist": artist,
            "media_album_name": album,
            "track_index": 0,
        }
    elif domain == "camera":
        template_id = "camera"
        # Never copy private camera paths, tokens, or stream URLs.
        state_out = {
            "is_on": raw_state != "off",
            "is_recording": raw_state == "recording",
            "motion_detection_enabled": True,
            "image_file": "",
            "scene": "normal",
            "overlay_timestamp": True,
        }
    elif domain == "climate":
        template_id = "climate"
        mode = raw_state
        if mode == "auto":
            mode = "heat_cool"
        if mode not in _HVAC_MODES:
            mode = "heat_cool"
        target_temp = _safe_float(raw_attrs.get("temperature"), 71.0)
        current_temp = _safe_float(raw_attrs.get("current_temperature"), target_temp)
        state_out = {
            "hvac_mode": mode,
            "target_temperature": target_temp,
            "current_temperature": current_temp,
        }
    elif domain == "vacuum":
        template_id = "vacuum"
        activity = raw_state if raw_state in _VACUUM_STATES else "docked"
        battery = _safe_int(raw_attrs.get("battery_level"), 100, minimum=0, maximum=100)
        state_out = {"activity": activity, "battery_pct": battery}
    elif domain == "alarm_control_panel":
        template_id = "alarm_control_panel"
        alarm_state = raw_state if raw_state in _ALARM_STATES else "disarmed"
        state_out = {"alarm_state": alarm_state}
    elif domain == "device_tracker":
        template_id = "mobile_tracker"
        # Never copy GPS latitude/longitude or real Wi-Fi SSIDs.
        away = raw_state not in ("home", "on", "connected", "")
        battery = _safe_int(raw_attrs.get("battery_level"), 86, minimum=0, maximum=100)
        state_out = {"away": away, "battery_pct": battery}

    if template_id is None:
        return None, "unsupported_domain"

    tmpl_label = str(VIRTUAL_DEVICE_TEMPLATES[template_id]["label"])
    if anonymize:
        prefix = area_name or "Home"
        display_name = f"{prefix} {tmpl_label} {anon_index}"
    else:
        friendly = str(name_override or raw_attrs.get("friendly_name") or "").strip()
        display_name = friendly or obj_id.replace("_", " ").title()

    return (
        {
            "template_id": template_id,
            "name": display_name,
            "area": area_name,
            "state": state_out,
        },
        None,
    )


def build_profile_from_ha_data(
    *,
    states: list[dict[str, Any]] | None = None,
    floors: list[dict[str, Any]] | None = None,
    areas: list[dict[str, Any]] | None = None,
    devices: list[dict[str, Any]] | None = None,
    entities: list[dict[str, Any]] | None = None,
    domains: list[str] | tuple[str, ...] | None = None,
    anonymize: bool = False,
    max_devices: int = 250,
    profile_name: str = "Cloned HA Profile",
) -> dict[str, Any]:
    """Convert HA states and/or registry exports into a portable Simulator Lab profile."""
    allowed_domains = _normalize_domains(domains)
    cap = max(1, min(MAX_CLONE_DEVICES, _safe_int(max_devices, 250, minimum=1, maximum=MAX_CLONE_DEVICES)))

    # Floor registry mapping
    floor_id_to_name: dict[str, str] = {}
    floors_out: list[dict[str, Any]] = []
    for idx, fl in enumerate(floors or [], start=1):
        if not isinstance(fl, dict):
            continue
        fid = str(fl.get("floor_id") or fl.get("id") or "").strip()
        raw_name = str(fl.get("name") or "").strip()
        if not raw_name:
            continue
        final_name = f"Floor {idx}" if anonymize else raw_name
        if fid:
            floor_id_to_name[fid] = final_name
        floors_out.append(
            {
                "name": final_name,
                "level": fl.get("level"),
                "icon": fl.get("icon"),
            }
        )

    # Area registry mapping
    area_id_to_name: dict[str, str] = {}
    areas_out: list[dict[str, Any]] = []
    for idx, area in enumerate(areas or [], start=1):
        if not isinstance(area, dict):
            continue
        aid = str(area.get("area_id") or area.get("id") or "").strip()
        raw_name = str(area.get("name") or "").strip()
        if not raw_name:
            continue
        final_name = f"Room {idx}" if anonymize else raw_name
        fid = str(area.get("floor_id") or "").strip()
        if aid:
            area_id_to_name[aid] = final_name
        areas_out.append(
            {
                "name": final_name,
                "floor": floor_id_to_name.get(fid) if fid else None,
                "icon": area.get("icon"),
            }
        )

    # Device registry area & display name lookup
    device_area_map: dict[str, str] = {}
    device_name_map: dict[str, str] = {}
    for dev in devices or []:
        if not isinstance(dev, dict):
            continue
        did = str(dev.get("id") or "").strip()
        aid = str(dev.get("area_id") or "").strip()
        if did and aid:
            device_area_map[did] = aid
        dname = str(dev.get("name_by_user") or dev.get("name") or "").strip()
        if did and dname:
            device_name_map[did] = dname

    # Entity registry lookup
    ent_reg_map: dict[str, dict[str, Any]] = {}
    for ent in entities or []:
        if not isinstance(ent, dict):
            continue
        eid = str(ent.get("entity_id") or "").strip()
        if eid:
            ent_reg_map[eid] = ent

    state_map: dict[str, dict[str, Any]] = {}
    ordered_entity_ids: list[str] = []
    for st in states or []:
        if not isinstance(st, dict):
            continue
        eid = str(st.get("entity_id") or "").strip()
        if eid and eid not in state_map:
            state_map[eid] = st
            ordered_entity_ids.append(eid)

    # Include registry-only entities when states are absent or partial.
    for eid in ent_reg_map:
        if eid not in state_map:
            ordered_entity_ids.append(eid)

    devices_out: list[dict[str, Any]] = []
    by_platform: dict[str, int] = {}
    skipped_reasons: dict[str, int] = {}
    skipped = 0
    truncated = False
    anon_counter: dict[str, int] = {}

    for eid in ordered_entity_ids:
        if "." not in eid:
            skipped += 1
            skipped_reasons["invalid_entity_id"] = skipped_reasons.get("invalid_entity_id", 0) + 1
            continue

        domain = eid.split(".", 1)[0].strip().lower()
        if domain not in allowed_domains:
            skipped += 1
            reason = "domain_filtered" if domain in CLONEABLE_DOMAINS else "unsupported_domain"
            skipped_reasons[reason] = skipped_reasons.get(reason, 0) + 1
            continue

        ent_meta = ent_reg_map.get(eid)
        if ent_meta and ent_meta.get("disabled_by"):
            skipped += 1
            skipped_reasons["disabled_entity"] = skipped_reasons.get("disabled_entity", 0) + 1
            continue

        st_obj = state_map.get(eid)
        raw_state = st_obj.get("state") if st_obj else None
        raw_attrs: dict[str, Any] = {}
        if st_obj and isinstance(st_obj.get("attributes"), dict):
            raw_attrs.update(st_obj["attributes"])
        if ent_meta:
            if not raw_attrs.get("device_class"):
                dc = ent_meta.get("device_class") or ent_meta.get("original_device_class")
                if dc:
                    raw_attrs["device_class"] = dc
            if not raw_attrs.get("unit_of_measurement") and ent_meta.get("unit_of_measurement"):
                raw_attrs["unit_of_measurement"] = ent_meta["unit_of_measurement"]

        name_override = None
        area_id = None
        if ent_meta:
            area_id = ent_meta.get("area_id")
            if not area_id and ent_meta.get("device_id"):
                area_id = device_area_map.get(str(ent_meta["device_id"]))
            # Preserve HA's composed friendly_name from /api/states when available;
            # only fall back to registry names when states lack friendly_name.
            if not str(raw_attrs.get("friendly_name") or "").strip():
                raw_ent_name = str(ent_meta.get("name") or ent_meta.get("original_name") or "").strip()
                dev_name = device_name_map.get(str(ent_meta.get("device_id") or ""), "")
                if dev_name and raw_ent_name:
                    if raw_ent_name.lower().startswith(dev_name.lower()):
                        name_override = raw_ent_name
                    elif raw_ent_name.lower() in dev_name.lower():
                        name_override = dev_name
                    else:
                        name_override = f"{dev_name} {raw_ent_name}".strip()
                else:
                    name_override = raw_ent_name or dev_name or None

        area_name = area_id_to_name.get(str(area_id)) if area_id else None
        next_idx = anon_counter.get(domain, 0) + 1

        mapped, skip_reason = map_entity_to_virtual_device(
            eid,
            str(raw_state) if raw_state is not None else None,
            raw_attrs,
            name_override=str(name_override) if name_override else None,
            area_name=area_name,
            anonymize=anonymize,
            anon_index=next_idx,
        )
        if mapped is None:
            skipped += 1
            key = skip_reason or "skipped"
            skipped_reasons[key] = skipped_reasons.get(key, 0) + 1
            continue

        if len(devices_out) >= cap:
            truncated = True
            break

        anon_counter[domain] = next_idx
        devices_out.append(mapped)
        platform = str(VIRTUAL_DEVICE_TEMPLATES[mapped["template_id"]]["platform"])
        by_platform[platform] = by_platform.get(platform, 0) + 1

    profile = {
        "schema_version": PROFILE_SCHEMA_VERSION,
        "name": str(profile_name or "Cloned HA Profile").strip(),
        "settings": {"default_ssid": DEFAULT_SSID},
        "floors": floors_out,
        "areas": areas_out,
        "devices": devices_out,
    }
    summary = {
        "floors": len(floors_out),
        "areas": len(areas_out),
        "devices": len(devices_out),
        "by_platform": by_platform,
        "skipped": skipped,
        "skipped_reasons": skipped_reasons,
        "anonymized": bool(anonymize),
        "truncated": truncated,
    }
    return {"profile": profile, "summary": summary}


def _detect_protocol(filename: str, data: Any) -> str:
    low = filename.lower()
    if "snmp" in low or "mib" in low:
        return "snmp"
    if "unifi" in low or "protect" in low:
        return "unifi"
    if "mqtt" in low:
        return "mqtt"
    if "modbus" in low:
        return "modbus"
    if "mdns" in low or "ssdp" in low or "zeroconf" in low:
        return "mdns_ssdp"
    if "av_matrix" in low or "episode" in low or "matrix" in low:
        return "av_matrix"
    if "http" in low or "rest" in low:
        return "http_rest"

    if isinstance(data, dict):
        proto = str(data.get("protocol") or "").strip().lower()
        if proto in SUPPORTED_PROTOCOLS:
            return proto
        keys = {str(k).lower() for k in data}
        if "oids" in keys or "sysdescr" in keys or "walk" in keys:
            return "snmp"
        if "controllers" in keys or ("sites" in keys and "clients" in keys):
            return "unifi"
        if "topics" in keys or "broker" in keys:
            return "mqtt"
        if "registers" in keys or "coils" in keys or "unit_id" in keys:
            return "modbus"
        if "services" in keys and ("mdns" in keys or "ssdp" in keys):
            return "mdns_ssdp"
        if "endpoints" in keys:
            return "http_rest"
        if "inputs" in keys and "outputs" in keys:
            return "av_matrix"
    return "generic"


def _count_snapshot_items(payload: Any) -> int:
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, dict):
        for key in ("devices", "oids", "topics", "registers", "endpoints", "services", "clients", "items", "entries"):
            val = payload.get(key)
            if isinstance(val, (list, dict)):
                return len(val)
        return len(payload)
    return 1


def _extract_ha_storage_items(data: dict[str, Any], list_key: str) -> list[dict[str, Any]] | None:
    inner = data.get("data")
    if isinstance(inner, dict) and isinstance(inner.get(list_key), list):
        return inner[list_key]
    return None


def _is_ha_states_list(items: Any) -> bool:
    if not isinstance(items, list) or not items:
        return False
    sample = items[0]
    return isinstance(sample, dict) and "entity_id" in sample and "state" in sample


def _is_simulator_profile(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    if "schema_version" not in data or not isinstance(data.get("devices"), list):
        return False
    devices = data["devices"]
    return not devices or (isinstance(devices[0], dict) and "template_id" in devices[0])


def _anonymize_profile_in_place(profile: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(profile)
    out["settings"] = {"default_ssid": DEFAULT_SSID}
    floor_rename: dict[str, str] = {}
    new_floors: list[dict[str, Any]] = []
    for idx, fl in enumerate(out.get("floors") or [], start=1):
        if not isinstance(fl, dict) or not fl.get("name"):
            continue
        old_name = str(fl["name"])
        new_name = f"Floor {idx}"
        floor_rename[old_name] = new_name
        new_floors.append({**fl, "name": new_name})
    out["floors"] = new_floors

    area_rename: dict[str, str] = {}
    new_areas: list[dict[str, Any]] = []
    for idx, area in enumerate(out.get("areas") or [], start=1):
        if not isinstance(area, dict) or not area.get("name"):
            continue
        old_name = str(area["name"])
        new_name = f"Room {idx}"
        area_rename[old_name] = new_name
        old_floor = str(area.get("floor") or "")
        new_areas.append(
            {**area, "name": new_name, "floor": floor_rename.get(old_floor) if old_floor else None}
        )
    out["areas"] = new_areas

    counts: dict[str, int] = {}
    new_devices: list[dict[str, Any]] = []
    for dev in out.get("devices") or []:
        if not isinstance(dev, dict):
            continue
        tid = str(dev.get("template_id") or "")
        tmpl = VIRTUAL_DEVICE_TEMPLATES.get(tid)
        if not tmpl:
            continue
        idx = counts.get(tid, 0) + 1
        counts[tid] = idx
        area_old = str(dev.get("area") or "")
        area_new = area_rename.get(area_old) if area_old else None
        state = copy.deepcopy(dev.get("state") if isinstance(dev.get("state"), dict) else {})
        if tid == "camera":
            state["image_file"] = ""
        elif tid == "media_player":
            track = DEMO_TRACKS[(idx - 1) % len(DEMO_TRACKS)]
            state["media_title"], state["media_artist"], state["media_album_name"] = track
        new_devices.append(
            {
                "template_id": tid,
                "name": f"{area_new or 'Home'} {tmpl['label']} {idx}",
                "area": area_new,
                "state": state,
            }
        )
    out["devices"] = new_devices
    return out


def parse_uploaded_files(
    files: list[dict[str, Any]],
    *,
    domains: list[str] | tuple[str, ...] | None = None,
    anonymize: bool = False,
    max_devices: int = 250,
) -> dict[str, Any]:
    """Parse uploaded HA registry JSONs, states, profiles, and protocol snapshots."""
    if not isinstance(files, list) or not files:
        raise ValueError("Provide at least one JSON file to import")

    total_bytes = 0
    floors: list[dict[str, Any]] = []
    areas: list[dict[str, Any]] = []
    devices: list[dict[str, Any]] = []
    entities: list[dict[str, Any]] = []
    states: list[dict[str, Any]] = []
    has_ha_data = False

    profile_blobs: list[dict[str, Any]] = []
    protocol_snapshots: list[dict[str, Any]] = []
    detected_files: list[dict[str, Any]] = []

    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError("Each uploaded file entry must be an object with filename and content")
        filename = str(entry.get("filename") or "upload.json").strip()
        raw_content = entry.get("content")

        if isinstance(raw_content, (bytes, bytearray)):
            total_bytes += len(raw_content)
            if total_bytes > MAX_UPLOAD_BYTES:
                raise ValueError(f"Uploaded payload exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
            try:
                parsed = json.loads(raw_content.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as err:
                raise ValueError(f"Invalid JSON in {filename}: {err}") from err
        elif isinstance(raw_content, str):
            total_bytes += len(raw_content.encode("utf-8"))
            if total_bytes > MAX_UPLOAD_BYTES:
                raise ValueError(f"Uploaded payload exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
            try:
                parsed = json.loads(raw_content)
            except json.JSONDecodeError as err:
                raise ValueError(f"Invalid JSON in {filename}: {err}") from err
        elif isinstance(raw_content, (dict, list)):
            serialized = json.dumps(raw_content)
            total_bytes += len(serialized.encode("utf-8"))
            if total_bytes > MAX_UPLOAD_BYTES:
                raise ValueError(f"Uploaded payload exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
            parsed = copy.deepcopy(raw_content)
        else:
            raise ValueError(f"Unsupported content format for {filename}")

        low_name = filename.lower()

        if _is_simulator_profile(parsed):
            profile_blobs.append(parsed)
            detected_files.append({"filename": filename, "kind": "simulator_profile"})
            continue

        if isinstance(parsed, dict):
            reg_key = str(parsed.get("key") or "").lower()
            data_block = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
            floor_items = _extract_ha_storage_items(parsed, "floors")
            if floor_items is not None and (
                "floor_registry" in reg_key or "floor" in low_name or "floors" in data_block
            ):
                floors.extend(floor_items)
                has_ha_data = True
                detected_files.append({"filename": filename, "kind": "ha_floor_registry", "count": len(floor_items)})
                continue

            area_items = _extract_ha_storage_items(parsed, "areas")
            if area_items is not None and (
                "area_registry" in reg_key or "area" in low_name or "areas" in data_block
            ):
                areas.extend(area_items)
                has_ha_data = True
                detected_files.append({"filename": filename, "kind": "ha_area_registry", "count": len(area_items)})
                continue

            dev_items = _extract_ha_storage_items(parsed, "devices")
            if dev_items is not None and (
                "device_registry" in reg_key or "device" in low_name or "devices" in data_block
            ):
                devices.extend(dev_items)
                has_ha_data = True
                detected_files.append({"filename": filename, "kind": "ha_device_registry", "count": len(dev_items)})
                continue

            ent_items = _extract_ha_storage_items(parsed, "entities")
            if ent_items is not None and (
                "entity_registry" in reg_key or "entity" in low_name or "entities" in data_block
            ):
                entities.extend(ent_items)
                has_ha_data = True
                detected_files.append({"filename": filename, "kind": "ha_entity_registry", "count": len(ent_items)})
                continue

            if _is_ha_states_list(parsed.get("states")):
                states.extend(parsed["states"])
                has_ha_data = True
                detected_files.append({"filename": filename, "kind": "ha_states", "count": len(parsed["states"])})
                continue

        if _is_ha_states_list(parsed):
            states.extend(parsed)
            has_ha_data = True
            detected_files.append({"filename": filename, "kind": "ha_states", "count": len(parsed)})
            continue

        # Treat remaining JSON objects/arrays as protocol snapshots.
        protocol = _detect_protocol(filename, parsed)
        safe_payload = anonymize_protocol_payload(parsed) if anonymize else scrub_secrets(parsed)
        snap_name = filename.rsplit(".", 1)[0] if "." in filename else filename
        snapshot = {
            "id": f"snap_{uuid.uuid4().hex[:10]}",
            "name": snap_name,
            "protocol": protocol,
            "source_filename": filename,
            "anonymized": bool(anonymize),
            "item_count": _count_snapshot_items(safe_payload),
            "created_at": int(time.time()),
            "payload": safe_payload,
        }
        protocol_snapshots.append(snapshot)
        detected_files.append(
            {
                "filename": filename,
                "kind": "protocol_snapshot",
                "protocol": protocol,
                "count": snapshot["item_count"],
            }
        )

    combined_profile: dict[str, Any] | None = None
    profile_summary: dict[str, Any] | None = None

    if has_ha_data:
        built = build_profile_from_ha_data(
            states=states,
            floors=floors,
            areas=areas,
            devices=devices,
            entities=entities,
            domains=domains,
            anonymize=anonymize,
            max_devices=max_devices,
            profile_name="Imported HA Registry Profile",
        )
        combined_profile = built["profile"]
        profile_summary = built["summary"]

    for blob in profile_blobs:
        processed = _anonymize_profile_in_place(blob) if anonymize else copy.deepcopy(blob)
        if combined_profile is None:
            devs = list(processed.get("devices") or [])
            by_plat: dict[str, int] = {}
            for d in devs:
                tmpl = VIRTUAL_DEVICE_TEMPLATES.get(str(d.get("template_id") or ""))
                if tmpl:
                    plat = str(tmpl["platform"])
                    by_plat[plat] = by_plat.get(plat, 0) + 1
            raw_settings = processed.get("settings")
            clean_settings = (
                raw_settings if isinstance(raw_settings, dict) else {"default_ssid": DEFAULT_SSID}
            )
            combined_profile = {
                "schema_version": PROFILE_SCHEMA_VERSION,
                "name": str(processed.get("name") or "Imported Simulator Profile"),
                "settings": clean_settings,
                "floors": list(processed.get("floors") or []),
                "areas": list(processed.get("areas") or []),
                "devices": devs,
            }
            profile_summary = {
                "floors": len(combined_profile["floors"]),
                "areas": len(combined_profile["areas"]),
                "devices": len(combined_profile["devices"]),
                "by_platform": by_plat,
                "skipped": 0,
                "skipped_reasons": {},
                "anonymized": bool(anonymize),
                "truncated": False,
            }
        else:
            existing_floors = {
                f["name"].lower()
                for f in combined_profile["floors"]
                if isinstance(f, dict) and f.get("name")
            }
            for fl in processed.get("floors") or []:
                if isinstance(fl, dict) and fl.get("name") and fl["name"].lower() not in existing_floors:
                    combined_profile["floors"].append(fl)
                    existing_floors.add(fl["name"].lower())
            existing_areas = {
                a["name"].lower()
                for a in combined_profile["areas"]
                if isinstance(a, dict) and a.get("name")
            }
            for area in processed.get("areas") or []:
                if isinstance(area, dict) and area.get("name") and area["name"].lower() not in existing_areas:
                    combined_profile["areas"].append(area)
                    existing_areas.add(area["name"].lower())
            for dev in processed.get("devices") or []:
                if not isinstance(dev, dict):
                    continue
                tmpl = VIRTUAL_DEVICE_TEMPLATES.get(str(dev.get("template_id") or ""))
                if not tmpl:
                    continue
                combined_profile["devices"].append(dev)
                if profile_summary is not None:
                    plat = str(tmpl["platform"])
                    profile_summary["by_platform"][plat] = profile_summary["by_platform"].get(plat, 0) + 1
            if profile_summary is not None:
                profile_summary["floors"] = len(combined_profile["floors"])
                profile_summary["areas"] = len(combined_profile["areas"])
                profile_summary["devices"] = len(combined_profile["devices"])

    return {
        "profile": combined_profile,
        "profile_summary": profile_summary,
        "protocol_snapshots": protocol_snapshots,
        "detected_files": detected_files,
    }


def _to_ws_url(http_url: str) -> str:
    parsed = urllib.parse.urlparse(http_url)
    scheme = "wss" if parsed.scheme == "https" else "ws"
    path = parsed.path.rstrip("/") + "/api/websocket"
    return urllib.parse.urlunparse((scheme, parsed.netloc, path, "", "", ""))


async def _async_fetch_registries_ws(
    session: Any,
    ws_url: str,
    token: str,
    timeout_seconds: int,
) -> tuple[dict[str, list[dict[str, Any]]], str | None]:
    """Best-effort fetch of HA floor/area/device/entity registries over WebSocket."""
    result: dict[str, list[dict[str, Any]]] = {
        "floors": [],
        "areas": [],
        "devices": [],
        "entities": [],
    }
    commands = (
        (1, "floors", "config/floor_registry/list"),
        (2, "areas", "config/area_registry/list"),
        (3, "devices", "config/device_registry/list"),
        (4, "entities", "config/entity_registry/list"),
    )

    async def _run() -> dict[str, list[dict[str, Any]]]:
        ws_kwargs: dict[str, Any] = {}
        if aiohttp is not None:
            ws_kwargs["timeout"] = aiohttp.ClientTimeout(total=timeout_seconds)
        async with session.ws_connect(ws_url, **ws_kwargs) as ws:
            first = await ws.receive_json()
            if not isinstance(first, dict) or first.get("type") != "auth_required":
                raise RuntimeError("Unexpected WebSocket greeting")
            await ws.send_json({"type": "auth", "access_token": token})
            auth_reply = await ws.receive_json()
            if not isinstance(auth_reply, dict) or auth_reply.get("type") != "auth_ok":
                raise ValueError("WebSocket authentication failed")

            for msg_id, bucket, cmd_type in commands:
                await ws.send_json({"id": msg_id, "type": cmd_type})
                reply = None
                for _ in range(5):
                    candidate = await ws.receive_json()
                    if isinstance(candidate, dict) and (candidate.get("id") == msg_id or "id" not in candidate):
                        reply = candidate
                        break
                if isinstance(reply, dict) and reply.get("success") and isinstance(reply.get("result"), list):
                    result[bucket] = reply["result"]
        return result

    try:
        fetched = await asyncio.wait_for(_run(), timeout=timeout_seconds)
        return fetched, None
    except ValueError:
        return result, "WebSocket registry authentication failed; falling back to states only."
    except (TimeoutError, asyncio.TimeoutError):  # noqa: UP041
        return result, "WebSocket registry fetch timed out; falling back to states only."
    except Exception:
        return result, "WebSocket registry fetch unavailable; falling back to states only."


async def async_fetch_live_ha(
    hass: HomeAssistant,
    *,
    ha_url: str,
    token: str,
    timeout_seconds: int = 15,
) -> dict[str, Any]:
    """Fetch states (and best-effort registries) from a live HA instance.

    The bearer token is never logged, stored, or included in errors/results.
    """
    clean_url = validate_http_url(ha_url, allow_empty=False)
    clean_token = str(token or "").strip()
    if not clean_token:
        raise ValueError("Long-Lived Access Token is required")

    session = async_get_clientsession(hass)
    headers = {"Authorization": f"Bearer {clean_token}"}
    req_kwargs: dict[str, Any] = {"headers": headers}
    if aiohttp is not None:
        req_kwargs["timeout"] = aiohttp.ClientTimeout(total=timeout_seconds)

    states_url = f"{clean_url}/api/states"
    try:
        async def _get_states() -> tuple[int, Any]:
            async with session.get(states_url, **req_kwargs) as resp:
                status = int(resp.status)
                if status in (401, 403):
                    return status, None
                if status >= 400:
                    return status, None
                data = await resp.json()
                return status, data

        status, states_payload = await asyncio.wait_for(_get_states(), timeout=timeout_seconds)
    except (TimeoutError, asyncio.TimeoutError) as err:  # noqa: UP041
        raise RuntimeError("Timed out connecting to Home Assistant API") from err
    except OSError as err:
        raise RuntimeError("Network error connecting to Home Assistant API") from err
    except Exception as err:
        raise RuntimeError(f"Failed to query Home Assistant API ({type(err).__name__})") from err

    if status in (401, 403):
        raise ValueError("Authentication rejected by Home Assistant (HTTP 401/403)")
    if status >= 400:
        raise RuntimeError(f"Home Assistant API returned HTTP {status}")
    if not isinstance(states_payload, list):
        raise RuntimeError("Home Assistant /api/states returned an unexpected payload")

    ws_url = _to_ws_url(clean_url)
    registries, ws_warning = await _async_fetch_registries_ws(
        session, ws_url, clean_token, timeout_seconds
    )

    warnings: list[str] = []
    if ws_warning:
        warnings.append(ws_warning)
        registry_source = "states_only"
    else:
        registry_source = "websocket+rest"

    return {
        "states": states_payload,
        "floors": registries["floors"],
        "areas": registries["areas"],
        "devices": registries["devices"],
        "entities": registries["entities"],
        "registry_source": registry_source,
        "warnings": warnings,
    }
