"""Dynamic virtual home manager for HA Simulator Lab.

Handles Floors, Rooms (Areas), single & bulk procedural device generation,
live state updates, registry cleanup, and portable JSON profile export/import.
"""

from __future__ import annotations

import copy
import json
import os
import random
import re
import time
import uuid
from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
)
from homeassistant.helpers import (
    device_registry as dr,
)
from homeassistant.helpers import (
    entity_registry as er,
)
from homeassistant.helpers import (
    floor_registry as fr,
)
from homeassistant.helpers.storage import Store

from .const import (
    DEFAULT_SSID,
    DOMAIN,
    HOME_PRESETS,
    MAX_BULK_GENERATE,
    PROCEDURAL_NAME_SUFFIXES,
    PROFILE_SCHEMA_VERSION,
    STORAGE_KEY_VIRTUAL_HOME,
    STORAGE_VERSION,
    VIRTUAL_DEVICE_TEMPLATES,
)

FLAT_STATE_KEYS: tuple[str, ...] = (
    "is_on",
    "brightness",
    "is_locked",
    "value",
    "is_closed",
    "position",
    "percentage",
    "playback_state",
    "media_title",
    "media_artist",
    "media_album_name",
    "volume_level",
    "is_volume_muted",
    "track_index",
    "is_recording",
    "motion_detection_enabled",
    "image_file",
    "scene",
    "overlay_timestamp",
    "hvac_mode",
    "target_temperature",
    "current_temperature",
    "activity",
    "battery_pct",
    "alarm_state",
    "away",
)


def _slugify(text: str, fallback: str = "device") -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")[:28]
    return slug or fallback


def _sanitize_state_patch(patch: dict[str, Any]) -> dict[str, Any]:
    clean = copy.deepcopy(patch)
    if "image_file" in clean:
        raw_img = str(clean.get("image_file") or "").strip()
        clean["image_file"] = os.path.basename(raw_img) if raw_img else ""
    return clean


class VirtualHomeManager:
    """Manages persistence, registries, procedural generation, and live updates."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        default_ssid: str = DEFAULT_SSID,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY_VIRTUAL_HOME
        )
        self._devices: dict[str, dict[str, Any]] = {}
        self._settings: dict[str, Any] = {"default_ssid": default_ssid}
        self._snapshots: dict[str, dict[str, Any]] = {}
        self._platform_adders: dict[str, Callable[[dict[str, Any]], None]] = {}
        self._entity_listeners: dict[str, Callable[[], None]] = {}

    @property
    def default_ssid(self) -> str:
        return str(self._settings.get("default_ssid") or DEFAULT_SSID)

    async def async_load(self) -> None:
        """Load persisted virtual home state from HA Store."""
        raw = await self._store.async_load()
        if isinstance(raw, dict):
            stored_devices = raw.get("devices")
            settings = raw.get("settings")
            snapshots = raw.get("snapshots")
            self._devices = copy.deepcopy(stored_devices) if isinstance(stored_devices, dict) else {}
            if isinstance(settings, dict):
                self._settings.update(copy.deepcopy(settings))
            self._snapshots = copy.deepcopy(snapshots) if isinstance(snapshots, dict) else {}
        else:
            self._devices = {}
            self._snapshots = {}

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "devices": self._devices,
                "settings": self._settings,
                "snapshots": self._snapshots,
            }
        )

    async def async_set_default_ssid(self, ssid: str) -> None:
        clean = str(ssid or "").strip() or DEFAULT_SSID
        self._settings["default_ssid"] = clean
        await self._async_save()
        for listener in list(self._entity_listeners.values()):
            listener()

    @callback
    def register_platform_adder(
        self, platform: str, adder: Callable[[dict[str, Any]], None]
    ) -> None:
        """Register a platform callback that adds a newly created entity immediately."""
        self._platform_adders[platform] = adder

    @callback
    def register_entity_listener(
        self, device_id: str, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Register an entity's state-write callback."""
        self._entity_listeners[device_id] = listener

        @callback
        def _unsub() -> None:
            if self._entity_listeners.get(device_id) is listener:
                self._entity_listeners.pop(device_id, None)

        return _unsub

    @callback
    def get_devices_for_platform(self, platform: str) -> list[dict[str, Any]]:
        return [
            dev for dev in self._devices.values() if dev.get("platform") == platform
        ]

    @callback
    def get_device(self, device_id: str) -> dict[str, Any] | None:
        return self._devices.get(device_id)

    @callback
    def list_devices(self) -> list[dict[str, Any]]:
        """Return all managed devices enriched with live HA entity_id."""
        ent_reg = er.async_get(self.hass)
        out: list[dict[str, Any]] = []
        for dev in self._devices.values():
            rec = copy.deepcopy(dev)
            platform = str(rec.get("platform", "sensor"))
            unique_id = f"{DOMAIN}_{rec['id']}"
            rec["entity_id"] = (
                ent_reg.async_get_entity_id(platform, DOMAIN, unique_id)
                if ent_reg is not None
                else None
            )
            out.append(rec)
        return sorted(out, key=lambda d: d.get("created_at", 0))

    def _get_device_entry(self, dev_reg: Any, device_id: str) -> Any:
        """Look up a device registry entry across HA 2026.2+ and 2026.8+."""
        identifier = (DOMAIN, device_id)
        by_ident = getattr(dev_reg, "async_get_device_by_identifier", None)
        if callable(by_ident):
            return by_ident(identifier, self.entry.entry_id)
        entries_for = getattr(dr, "async_entries_for_config_entry", None)
        if callable(entries_for):
            for dev in entries_for(dev_reg, self.entry.entry_id):
                if identifier in getattr(dev, "identifiers", ()):
                    return dev
        return None

    def _device_owned_by_entry(self, device: Any) -> bool:
        """Check single-entry (2026.8+) or set (2026.2.x) device ownership."""
        entry_id = self.entry.entry_id
        single = getattr(device, "config_entry_id", None)
        if single is not None:
            return single == entry_id
        return entry_id in getattr(device, "config_entries", ())

    @callback
    def apply_device_area(self, device_id: str) -> None:
        """Assign area_id on the Device Registry entry (HA 2026+ compliant)."""
        rec = self._devices.get(device_id)
        if not rec or not rec.get("area_id"):
            return
        dev_reg = dr.async_get(self.hass)
        if dev_reg is None:
            return
        device = self._get_device_entry(dev_reg, device_id)
        if device is not None:
            dev_reg.async_update_device(device.id, area_id=rec["area_id"])

    # ------------------------------------------------------------------
    # Floors & Rooms Builder
    # ------------------------------------------------------------------

    @callback
    def list_floors(self) -> list[dict[str, Any]]:
        floor_reg = fr.async_get(self.hass)
        if floor_reg is None:
            return []
        floors = floor_reg.async_list_floors()
        return sorted(
            [
                {
                    "floor_id": f.floor_id,
                    "name": f.name,
                    "level": getattr(f, "level", None),
                    "icon": getattr(f, "icon", None),
                }
                for f in floors
            ],
            key=lambda x: (x["level"] if isinstance(x["level"], int) else 999, x["name"].lower()),
        )

    @callback
    def list_areas(self) -> list[dict[str, Any]]:
        area_reg = ar.async_get(self.hass)
        if area_reg is None:
            return []
        return sorted(
            [
                {
                    "area_id": a.id,
                    "name": a.name,
                    "floor_id": getattr(a, "floor_id", None),
                    "icon": getattr(a, "icon", None),
                }
                for a in area_reg.async_list_areas()
            ],
            key=lambda x: x["name"].lower(),
        )

    def _ensure_floor(
        self, name: str, level: int | None = None, icon: str | None = None
    ) -> tuple[str | None, bool]:
        floor_reg = fr.async_get(self.hass)
        if floor_reg is None:
            return None, False
        target = name.strip()
        for existing in floor_reg.async_list_floors():
            if existing.name.lower() == target.lower():
                return existing.floor_id, False
        kwargs: dict[str, Any] = {}
        if level is not None:
            kwargs["level"] = int(level)
        if icon:
            kwargs["icon"] = icon
        created = floor_reg.async_create(target, **kwargs)
        return created.floor_id, True

    async def async_create_room(
        self,
        name: str,
        floor_id: str | None = None,
        icon: str | None = None,
    ) -> dict[str, Any]:
        """Create a Home Assistant area if it does not already exist."""
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("Room name is required")
        area_reg = ar.async_get(self.hass)
        if area_reg is None:
            raise RuntimeError("Area registry unavailable")
        for existing in area_reg.async_list_areas():
            if existing.name.lower() == clean_name.lower():
                if floor_id and not getattr(existing, "floor_id", None):
                    area_reg.async_update(existing.id, floor_id=floor_id)
                return {
                    "area_id": existing.id,
                    "name": existing.name,
                    "floor_id": floor_id or getattr(existing, "floor_id", None),
                    "created": False,
                }
        kwargs: dict[str, Any] = {}
        if floor_id:
            kwargs["floor_id"] = floor_id
        if icon:
            kwargs["icon"] = icon
        created = area_reg.async_create(clean_name, **kwargs)
        return {
            "area_id": created.id,
            "name": created.name,
            "floor_id": getattr(created, "floor_id", None),
            "created": True,
        }

    def _is_area_in_use(self, area_id: str) -> bool:
        """Return True if any HA device or entity is assigned to ``area_id``."""
        dev_reg = dr.async_get(self.hass)
        if dev_reg is not None:
            raw_devs = getattr(dev_reg, "devices", None)
            if type(raw_devs) is dict:
                if any(getattr(d, "area_id", None) == area_id for d in raw_devs.values()):
                    return True
            else:
                entries_fn = getattr(dr, "async_entries_for_area", None)
                if callable(entries_fn) and entries_fn(dev_reg, area_id):
                    return True
        ent_reg = er.async_get(self.hass)
        if ent_reg is not None:
            raw_ents = getattr(ent_reg, "entities", None)
            if type(raw_ents) is dict:
                if any(getattr(e, "area_id", None) == area_id for e in raw_ents.values()):
                    return True
            else:
                entries_fn = getattr(er, "async_entries_for_area", None)
                if callable(entries_fn) and entries_fn(ent_reg, area_id):
                    return True
        return False

    async def async_remove_room(self, area_id: str) -> dict[str, Any]:
        """Delete a Home Assistant area by ID."""
        clean_id = str(area_id or "").strip()
        if not clean_id:
            raise ValueError("area_id is required")
        area_reg = ar.async_get(self.hass)
        if area_reg is None:
            raise RuntimeError("Area registry unavailable")
        existing_ids = {a.id for a in area_reg.async_list_areas()}
        if clean_id not in existing_ids:
            raise KeyError(f"Unknown area: {clean_id}")
        area_reg.async_delete(clean_id)
        return {"deleted": clean_id}

    async def async_prune_empty_rooms_and_floors(
        self,
        keep_area_names: set[str] | None = None,
        keep_floor_names: set[str] | None = None,
    ) -> dict[str, int]:
        """Delete empty rooms (unused by any device/entity) and orphaned floors."""
        areas_removed = 0
        floors_removed = 0

        area_reg = ar.async_get(self.hass)
        if area_reg is not None and hasattr(area_reg, "async_delete"):
            keep_a = {n.lower() for n in keep_area_names} if keep_area_names is not None else None
            for area in list(area_reg.async_list_areas()):
                if self._is_area_in_use(area.id):
                    continue
                if keep_a is not None and area.name.lower() in keep_a:
                    continue
                area_reg.async_delete(area.id)
                areas_removed += 1

        floor_reg = fr.async_get(self.hass)
        if floor_reg is not None and hasattr(floor_reg, "async_delete"):
            used_floor_ids: set[str] = set()
            if area_reg is not None:
                used_floor_ids = {
                    str(getattr(a, "floor_id", ""))
                    for a in area_reg.async_list_areas()
                    if getattr(a, "floor_id", None)
                }
            keep_f = {n.lower() for n in keep_floor_names} if keep_floor_names is not None else None
            for floor in list(floor_reg.async_list_floors()):
                if floor.floor_id in used_floor_ids:
                    continue
                if keep_f is not None and floor.name.lower() in keep_f:
                    continue
                floor_reg.async_delete(floor.floor_id)
                floors_removed += 1

        return {"areas_removed": areas_removed, "floors_removed": floors_removed}

    async def async_apply_home_preset(self, preset_id: str) -> dict[str, Any]:
        """Create missing floors and rooms from a generic home preset."""
        preset = HOME_PRESETS.get(preset_id)
        if not preset:
            raise ValueError(f"Unknown home preset: {preset_id}")
        floor_map: dict[str, str | None] = {}
        floors_created = 0
        for fl in preset.get("floors", []):
            fid, was_created = self._ensure_floor(
                fl["name"], level=fl.get("level"), icon=fl.get("icon")
            )
            floor_map[fl["name"]] = fid
            if was_created:
                floors_created += 1

        areas_created = 0
        area_ids: list[str] = []
        for rm in preset.get("areas", []):
            fid = floor_map.get(rm.get("floor", ""))
            res = await self.async_create_room(
                rm["name"], floor_id=fid, icon=rm.get("icon")
            )
            area_ids.append(res["area_id"])
            if res.get("created"):
                areas_created += 1

        return {
            "preset_id": preset_id,
            "floors_created": floors_created,
            "areas_created": areas_created,
            "area_ids": area_ids,
        }

    # ------------------------------------------------------------------
    # Single & Bulk Procedural Device CRUD
    # ------------------------------------------------------------------

    def _build_record(
        self,
        template_id: str,
        name: str,
        area_id: str | None = None,
        initial_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tmpl = VIRTUAL_DEVICE_TEMPLATES.get(template_id)
        if not tmpl:
            raise ValueError(f"Unsupported virtual device template: {template_id}")
        clean_name = (name or "").strip() or str(tmpl["label"])
        slug = _slugify(clean_name)
        dev_id = f"sim_{slug}_{uuid.uuid4().hex[:6]}"
        state = copy.deepcopy(tmpl["default_state"])
        if isinstance(initial_state, dict):
            state.update(_sanitize_state_patch(initial_state))
        return {
            "id": dev_id,
            "template_id": template_id,
            "platform": str(tmpl["platform"]),
            "device_class": tmpl.get("device_class"),
            "unit": tmpl.get("unit"),
            "name": clean_name,
            "area_id": (area_id or "").strip() or None,
            "state": state,
            "created_at": int(time.time()),
        }

    def _spawn_entity(self, record: dict[str, Any]) -> None:
        adder = self._platform_adders.get(str(record["platform"]))
        if adder is not None:
            adder(record)
        self.apply_device_area(record["id"])

    async def async_add_device(
        self,
        template_id: str,
        name: str,
        area_id: str | None = None,
        initial_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a single virtual smart-home device and spawn its HA entity."""
        record = self._build_record(template_id, name, area_id, initial_state)
        self._devices[record["id"]] = record
        await self._async_save()
        self._spawn_entity(record)
        return copy.deepcopy(record)

    def _random_initial_state(
        self, template_id: str, rng: random.Random
    ) -> dict[str, Any]:
        if template_id == "light":
            return {"is_on": rng.choice([False, True]), "brightness": rng.randint(150, 255)}
        if template_id == "temperature_sensor":
            return {"value": round(rng.uniform(68.0, 74.0), 1)}
        if template_id == "humidity_sensor":
            return {"value": round(rng.uniform(35.0, 58.0), 1)}
        if template_id == "power_sensor":
            return {"value": round(rng.uniform(15.0, 420.0), 1)}
        if template_id == "battery_sensor":
            return {"value": rng.randint(55, 100)}
        if template_id == "climate":
            target = rng.randint(68, 73)
            return {
                "hvac_mode": "heat_cool",
                "target_temperature": float(target),
                "current_temperature": round(target + rng.uniform(-1.5, 1.5), 1),
            }
        if template_id == "vacuum":
            return {"activity": "docked", "battery_pct": rng.randint(80, 100)}
        if template_id == "mobile_tracker":
            return {"away": False, "battery_pct": rng.randint(55, 100)}
        return {}

    async def async_generate_devices(
        self,
        counts: dict[str, int],
        area_ids: list[str] | None = None,
        distribution: str = "even",
        seed: int | None = None,
    ) -> list[dict[str, Any]]:
        """Bulk-generate virtual devices distributed evenly or randomly across rooms."""
        if not isinstance(counts, dict):
            raise ValueError("counts must be a mapping of template_id -> quantity")

        clean_counts: list[tuple[str, int]] = []
        total = 0
        for tid, raw_qty in counts.items():
            qty = int(raw_qty)
            if qty <= 0:
                continue
            if tid not in VIRTUAL_DEVICE_TEMPLATES:
                raise ValueError(f"Unsupported template_id: {tid}")
            clean_counts.append((tid, qty))
            total += qty

        if total > MAX_BULK_GENERATE:
            raise ValueError(
                f"Cannot generate more than {MAX_BULK_GENERATE} devices per request (got {total})"
            )
        if total == 0:
            return []

        area_map = {a["area_id"]: a["name"] for a in self.list_areas()}
        if area_ids:
            targets: list[str | None] = [aid for aid in area_ids if aid in area_map]
            if not targets:
                targets = list(area_ids)
        else:
            targets = list(area_map.keys()) if area_map else [None]

        rng = random.Random(seed)
        existing_names = {d.get("name", "").lower() for d in self._devices.values()}
        created_records: list[dict[str, Any]] = []
        rr_idx = 0

        for tid, qty in clean_counts:
            suffixes = PROCEDURAL_NAME_SUFFIXES.get(tid, [str(VIRTUAL_DEVICE_TEMPLATES[tid]["label"])])
            for _ in range(qty):
                if distribution == "random":
                    area_id = rng.choice(targets)
                else:
                    area_id = targets[rr_idx % len(targets)]
                    rr_idx += 1

                room_name = area_map.get(area_id or "", "Home") if area_id else "Home"
                suffix = rng.choice(suffixes)
                base_name = f"{room_name} {suffix}"
                name = base_name
                n = 2
                while name.lower() in existing_names:
                    name = f"{base_name} {n}"
                    n += 1
                existing_names.add(name.lower())

                init_state = self._random_initial_state(tid, rng)
                rec = self._build_record(tid, name, area_id=area_id, initial_state=init_state)
                self._devices[rec["id"]] = rec
                created_records.append(rec)

        await self._async_save()
        for rec in created_records:
            self._spawn_entity(rec)

        return [copy.deepcopy(r) for r in created_records]

    async def async_update_device(
        self, device_id: str, updates: dict[str, Any]
    ) -> dict[str, Any]:
        """Update metadata and/or live state on a virtual device."""
        rec = self._devices.get(device_id)
        if not rec:
            raise KeyError(f"Unknown virtual device: {device_id}")

        if "name" in updates and updates["name"]:
            rec["name"] = str(updates["name"]).strip()
            dev_reg = dr.async_get(self.hass)
            device = self._get_device_entry(dev_reg, device_id) if dev_reg is not None else None
            if device is not None:
                dev_reg.async_update_device(device.id, name=rec["name"])

        if "area_id" in updates:
            new_area = (
                (str(updates["area_id"]).strip() or None)
                if updates["area_id"]
                else None
            )
            rec["area_id"] = new_area
            dev_reg = dr.async_get(self.hass)
            device = self._get_device_entry(dev_reg, device_id) if dev_reg is not None else None
            if device is not None:
                dev_reg.async_update_device(device.id, area_id=new_area)

        state_patch = updates.get("state")
        if isinstance(state_patch, dict):
            rec["state"].update(_sanitize_state_patch(state_patch))
        else:
            flat = {k: updates[k] for k in FLAT_STATE_KEYS if k in updates}
            if flat:
                rec["state"].update(_sanitize_state_patch(flat))

        await self._async_save()

        listener = self._entity_listeners.get(device_id)
        if listener is not None:
            listener()

        return copy.deepcopy(rec)

    async def async_remove_device(self, device_id: str) -> dict[str, Any]:
        """Safely remove a virtual device and its HA registry entries."""
        rec = self._devices.pop(device_id, None)
        if not rec:
            raise KeyError(f"Unknown virtual device: {device_id}")

        await self._async_save()

        platform = str(rec.get("platform", "sensor"))
        unique_id = f"{DOMAIN}_{device_id}"

        ent_reg = er.async_get(self.hass)
        entity_id = None
        if ent_reg is not None:
            entity_id = ent_reg.async_get_entity_id(platform, DOMAIN, unique_id)
            if entity_id:
                ent_entry = ent_reg.async_get(entity_id)
                if (
                    ent_entry is not None
                    and ent_entry.platform == DOMAIN
                    and ent_entry.config_entry_id == self.entry.entry_id
                ):
                    ent_reg.async_remove(entity_id)

        dev_reg = dr.async_get(self.hass)
        if dev_reg is not None:
            device = self._get_device_entry(dev_reg, device_id)
            if device is not None and self._device_owned_by_entry(device):
                dev_reg.async_remove_device(device.id)

        return {"deleted": device_id, "entity_id": entity_id}

    async def async_reset_all_devices(self) -> int:
        """Delete all virtual devices managed by this integration."""
        ids = list(self._devices.keys())
        for dev_id in ids:
            await self.async_remove_device(dev_id)
        return len(ids)

    # ------------------------------------------------------------------
    # Portable JSON Profile Export / Import
    # ------------------------------------------------------------------

    def export_profile(self, name: str = "Simulator Lab Profile") -> dict[str, Any]:
        """Export floors, areas, settings, and virtual devices as portable JSON."""
        floors = self.list_floors()
        floor_names = {f["floor_id"]: f["name"] for f in floors}
        areas = self.list_areas()
        area_names = {a["area_id"]: a["name"] for a in areas}

        devices_out: list[dict[str, Any]] = []
        for dev in sorted(self._devices.values(), key=lambda d: d.get("created_at", 0)):
            aid = dev.get("area_id")
            devices_out.append(
                {
                    "template_id": dev["template_id"],
                    "name": dev["name"],
                    "area": area_names.get(aid) if aid else None,
                    "state": copy.deepcopy(dev.get("state", {})),
                }
            )

        return {
            "schema_version": PROFILE_SCHEMA_VERSION,
            "name": str(name or "Simulator Lab Profile").strip(),
            "settings": copy.deepcopy(self._settings),
            "floors": [
                {"name": f["name"], "level": f.get("level"), "icon": f.get("icon")}
                for f in floors
            ],
            "areas": [
                {
                    "name": a["name"],
                    "floor": floor_names.get(a.get("floor_id")) if a.get("floor_id") else None,
                    "icon": a.get("icon"),
                }
                for a in areas
            ],
            "devices": devices_out,
        }

    async def async_import_profile(
        self, profile: dict[str, Any], replace: bool = False
    ) -> dict[str, Any]:
        """Import a portable JSON profile (merging or replacing virtual devices)."""
        if not isinstance(profile, dict):
            raise ValueError("Profile must be a JSON object")
        version = int(profile.get("schema_version", 1))
        if version > PROFILE_SCHEMA_VERSION:
            raise ValueError(f"Unsupported profile schema_version: {version}")

        devices_in = profile.get("devices", [])
        if not isinstance(devices_in, list):
            raise ValueError("Profile 'devices' must be a list")

        removed = 0
        areas_removed = 0
        floors_removed = 0
        if replace:
            removed = await self.async_reset_all_devices()
            incoming_areas = {
                str(rm["name"]).strip().lower()
                for rm in (profile.get("areas") if isinstance(profile.get("areas"), list) else [])
                if isinstance(rm, dict) and rm.get("name")
            }
            incoming_floors = {
                str(fl["name"]).strip().lower()
                for fl in (profile.get("floors") if isinstance(profile.get("floors"), list) else [])
                if isinstance(fl, dict) and fl.get("name")
            }
            if incoming_areas or incoming_floors:
                pruned = await self.async_prune_empty_rooms_and_floors(
                    keep_area_names=incoming_areas if incoming_areas else None,
                    keep_floor_names=incoming_floors,
                )
                areas_removed = pruned["areas_removed"]
                floors_removed = pruned["floors_removed"]

        settings_in = profile.get("settings")
        if isinstance(settings_in, dict) and settings_in.get("default_ssid"):
            self._settings["default_ssid"] = str(settings_in["default_ssid"]).strip() or DEFAULT_SSID

        floor_map: dict[str, str | None] = {}
        floors_created = 0
        for fl in profile.get("floors", []) if isinstance(profile.get("floors"), list) else []:
            if not isinstance(fl, dict) or not fl.get("name"):
                continue
            fid, was_created = self._ensure_floor(
                str(fl["name"]), level=fl.get("level"), icon=fl.get("icon")
            )
            floor_map[str(fl["name"])] = fid
            if was_created:
                floors_created += 1

        area_map: dict[str, str] = {a["name"].lower(): a["area_id"] for a in self.list_areas()}
        areas_created = 0
        for rm in profile.get("areas", []) if isinstance(profile.get("areas"), list) else []:
            if not isinstance(rm, dict) or not rm.get("name"):
                continue
            fid = floor_map.get(str(rm.get("floor") or ""))
            res = await self.async_create_room(
                str(rm["name"]), floor_id=fid, icon=rm.get("icon")
            )
            area_map[str(rm["name"]).lower()] = res["area_id"]
            if res.get("created"):
                areas_created += 1

        created_count = 0
        skipped_count = 0
        new_records: list[dict[str, Any]] = []
        for item in devices_in:
            if not isinstance(item, dict):
                skipped_count += 1
                continue
            tid = str(item.get("template_id") or "")
            if tid not in VIRTUAL_DEVICE_TEMPLATES:
                skipped_count += 1
                continue
            area_name = str(item.get("area") or "").strip().lower()
            area_id = area_map.get(area_name) if area_name else None
            rec = self._build_record(
                template_id=tid,
                name=str(item.get("name") or VIRTUAL_DEVICE_TEMPLATES[tid]["label"]),
                area_id=area_id,
                initial_state=item.get("state") if isinstance(item.get("state"), dict) else None,
            )
            self._devices[rec["id"]] = rec
            new_records.append(rec)
            created_count += 1

        await self._async_save()
        for rec in new_records:
            self._spawn_entity(rec)

        return {
            "removed": removed,
            "areas_removed": areas_removed,
            "floors_removed": floors_removed,
            "floors_created": floors_created,
            "areas_created": areas_created,
            "devices_created": created_count,
            "devices_skipped": skipped_count,
        }

    # ------------------------------------------------------------------
    # Protocol Snapshot Persistence
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_snapshot_id(snapshot_id: str) -> str:
        raw_id = str(snapshot_id or "").strip()
        if not raw_id or raw_id != os.path.basename(raw_id) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", raw_id):
            raise ValueError("Invalid snapshot_id")
        return raw_id

    @staticmethod
    def _resolve_snapshot_path(base_dir_raw: str, raw_id: str) -> str:
        """Resolve a contained filesystem path for a snapshot JSON payload (executor-only)."""
        base_dir = os.path.realpath(base_dir_raw)
        target = os.path.realpath(os.path.join(base_dir, f"{raw_id}.json"))
        if not target.startswith(base_dir + os.sep):
            raise ValueError("Snapshot path escaped storage directory")
        return target

    @callback
    def list_snapshots(self) -> list[dict[str, Any]]:
        """Return metadata for all saved protocol snapshots."""
        return sorted(
            [copy.deepcopy(meta) for meta in self._snapshots.values()],
            key=lambda s: s.get("created_at", 0),
            reverse=True,
        )

    async def async_save_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Defensively scrub secrets, persist payload to disk, and store metadata."""
        from .cloner import scrub_secrets

        if not isinstance(snapshot, dict):
            raise ValueError("Snapshot must be an object")
        raw_id = self._validate_snapshot_id(str(snapshot.get("id") or f"snap_{uuid.uuid4().hex[:10]}"))
        base_dir_raw = self.hass.config.path(".storage", DOMAIN, "snapshots")
        payload = scrub_secrets(snapshot.get("payload", {}))

        def _write_file() -> None:
            snap_path = self._resolve_snapshot_path(base_dir_raw, raw_id)
            os.makedirs(os.path.dirname(snap_path), exist_ok=True)
            with open(snap_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)

        await self.hass.async_add_executor_job(_write_file)

        meta = {
            "id": raw_id,
            "name": str(snapshot.get("name") or raw_id).strip(),
            "protocol": str(snapshot.get("protocol") or "generic").strip().lower(),
            "source_filename": os.path.basename(str(snapshot.get("source_filename") or f"{raw_id}.json")),
            "anonymized": bool(snapshot.get("anonymized", False)),
            "item_count": int(snapshot.get("item_count", 0)),
            "created_at": int(snapshot.get("created_at") or time.time()),
        }
        self._snapshots[raw_id] = meta
        await self._async_save()
        return copy.deepcopy(meta)

    async def async_read_snapshot_payload(self, snapshot_id: str) -> tuple[dict[str, Any], Any]:
        """Load snapshot metadata and JSON payload from storage inside an executor."""
        raw_id = self._validate_snapshot_id(snapshot_id)
        meta = self._snapshots.get(raw_id)
        if meta is None:
            raise KeyError(f"Unknown snapshot: {raw_id}")
        base_dir_raw = self.hass.config.path(".storage", DOMAIN, "snapshots")

        def _read_file() -> Any:
            snap_path = self._resolve_snapshot_path(base_dir_raw, raw_id)
            if not os.path.isfile(snap_path):
                raise FileNotFoundError(f"Snapshot payload file missing: {raw_id}")
            with open(snap_path, encoding="utf-8") as fh:
                return json.load(fh)

        payload = await self.hass.async_add_executor_job(_read_file)
        return copy.deepcopy(meta), payload

    async def async_remove_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        """Remove snapshot metadata and delete its stored payload file."""
        raw_id = self._validate_snapshot_id(snapshot_id)
        if raw_id not in self._snapshots:
            raise KeyError(f"Unknown snapshot: {raw_id}")
        base_dir_raw = self.hass.config.path(".storage", DOMAIN, "snapshots")
        self._snapshots.pop(raw_id, None)
        await self._async_save()

        def _delete_file() -> bool:
            snap_path = self._resolve_snapshot_path(base_dir_raw, raw_id)
            if os.path.isfile(snap_path):
                os.remove(snap_path)
                return True
            return False

        deleted_file = await self.hass.async_add_executor_job(_delete_file)
        return {"deleted": raw_id, "deleted_file": deleted_file}
