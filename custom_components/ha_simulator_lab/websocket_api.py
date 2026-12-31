"""Admin-gated WebSocket API for HA Simulator Lab."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .cloner import (
    CLONEABLE_DOMAINS,
    async_fetch_live_ha,
    build_profile_from_ha_data,
    parse_uploaded_files,
)
from .config_flow import validate_http_url
from .const import CAMERA_SCENES, DOMAIN, HOME_PRESETS, VIRTUAL_DEVICE_TEMPLATES

try:
    import aiohttp
except ImportError:  # pragma: no cover - standalone tests without aiohttp installed
    aiohttp = None  # type: ignore[assignment]

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _get_runtime(hass: HomeAssistant) -> dict[str, Any] | None:
    for val in hass.data.get(DOMAIN, {}).values():
        if isinstance(val, dict) and "virtual_manager" in val:
            return val
    return None


@callback
def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register admin-gated WebSocket commands."""
    for cmd in (
        ws_get_state,
        ws_apply_preset,
        ws_create_room,
        ws_remove_room,
        ws_prune_empty_rooms,
        ws_add_device,
        ws_generate_devices,
        ws_update_device,
        ws_remove_device,
        ws_reset_devices,
        ws_export_profile,
        ws_import_profile,
        ws_update_household_sim,
        ws_update_battery_sleep,
        ws_update_mobile_presence,
        ws_clone_live_ha,
        ws_import_files,
        ws_remove_snapshot,
        ws_orchestrator_status,
        ws_orchestrator_action,
    ):
        websocket_api.async_register_command(hass, cmd)


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/get_state"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_get_state(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    vmgr = rt["virtual_manager"]
    connection.send_result(
        msg["id"],
        {
            "floors": vmgr.list_floors(),
            "areas": vmgr.list_areas(),
            "devices": vmgr.list_devices(),
            "templates": VIRTUAL_DEVICE_TEMPLATES,
            "presets": HOME_PRESETS,
            "camera_scenes": list(CAMERA_SCENES),
            "default_ssid": vmgr.default_ssid,
            "household_sim": rt["household_sim"].get_status(),
            "battery_sleep": (
                rt["presence_sim"].get_battery_status() if rt.get("presence_sim") else None
            ),
            "mobile_presence": (
                rt["presence_sim"].get_mobile_status() if rt.get("presence_sim") else None
            ),
            "orchestrator_url": rt.get("orchestrator_url", ""),
            "snapshots": vmgr.list_snapshots(),
            "cloneable_domains": list(CLONEABLE_DOMAINS),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/apply_preset",
        vol.Required("preset_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_apply_preset(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        res = await rt["virtual_manager"].async_apply_home_preset(msg["preset_id"])
        connection.send_result(msg["id"], res)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/create_room",
        vol.Required("name"): str,
        vol.Optional("floor_id"): vol.Any(str, None),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_create_room(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        res = await rt["virtual_manager"].async_create_room(
            msg["name"], floor_id=msg.get("floor_id")
        )
        connection.send_result(msg["id"], res)
    except (ValueError, RuntimeError) as err:
        connection.send_error(msg["id"], "create_failed", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/remove_room",
        vol.Required("area_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_remove_room(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        res = await rt["virtual_manager"].async_remove_room(msg["area_id"])
        connection.send_result(msg["id"], res)
    except (ValueError, KeyError, RuntimeError) as err:
        connection.send_error(msg["id"], "remove_failed", str(err))


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/prune_empty_rooms"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_prune_empty_rooms(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    res = await rt["virtual_manager"].async_prune_empty_rooms_and_floors()
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/add_device",
        vol.Required("template_id"): str,
        vol.Required("name"): str,
        vol.Optional("area_id"): vol.Any(str, None),
        vol.Optional("initial_state"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_add_device(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        created = await rt["virtual_manager"].async_add_device(
            template_id=msg["template_id"],
            name=msg["name"],
            area_id=msg.get("area_id"),
            initial_state=msg.get("initial_state"),
        )
        connection.send_result(msg["id"], created)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/generate_devices",
        vol.Required("counts"): dict,
        vol.Optional("area_ids"): list,
        vol.Optional("distribution", default="even"): str,
        vol.Optional("seed"): vol.Any(int, None),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_generate_devices(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        created = await rt["virtual_manager"].async_generate_devices(
            counts=msg["counts"],
            area_ids=msg.get("area_ids"),
            distribution=msg.get("distribution", "even"),
            seed=msg.get("seed"),
        )
        connection.send_result(msg["id"], {"created_count": len(created), "devices": created})
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/update_device",
        vol.Required("device_id"): str,
        vol.Required("payload"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_update_device(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        updated = await rt["virtual_manager"].async_update_device(
            msg["device_id"], msg["payload"]
        )
        connection.send_result(msg["id"], updated)
    except (KeyError, ValueError) as err:
        connection.send_error(msg["id"], "update_failed", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/remove_device",
        vol.Required("device_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_remove_device(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        res = await rt["virtual_manager"].async_remove_device(msg["device_id"])
        connection.send_result(msg["id"], res)
    except KeyError as err:
        connection.send_error(msg["id"], "not_found", str(err))


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/reset_devices"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_reset_devices(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    count = await rt["virtual_manager"].async_reset_all_devices()
    connection.send_result(msg["id"], {"removed": count})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/export_profile",
        vol.Optional("name", default="Simulator Lab Profile"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_export_profile(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    connection.send_result(
        msg["id"], rt["virtual_manager"].export_profile(msg.get("name", "Simulator Lab Profile"))
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/import_profile",
        vol.Required("profile"): dict,
        vol.Optional("replace", default=False): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_import_profile(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        res = await rt["virtual_manager"].async_import_profile(
            msg["profile"], replace=bool(msg.get("replace", False))
        )
        connection.send_result(msg["id"], res)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/update_household_sim",
        vol.Optional("enabled"): bool,
        vol.Optional("interval_seconds"): vol.Coerce(int),
        vol.Optional("step_now", default=False): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_update_household_sim(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    sim = rt["household_sim"]
    if msg.get("step_now"):
        res = await sim.async_step()
    else:
        res = await sim.async_configure(
            {k: v for k, v in msg.items() if k in ("enabled", "interval_seconds")}
        )
    connection.send_result(msg["id"], res)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/update_battery_sleep",
        vol.Optional("enabled"): bool,
        vol.Optional("interval_seconds"): vol.Coerce(int),
        vol.Optional("sleep_count"): vol.Coerce(int),
        vol.Optional("step_now", default=False): bool,
        vol.Optional("mac"): str,
        vol.Optional("asleep"): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_update_battery_sleep(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt or not rt.get("presence_sim"):
        connection.send_error(msg["id"], "not_configured", "Presence simulator is unavailable")
        return
    payload = {
        k: v
        for k, v in msg.items()
        if k in ("enabled", "interval_seconds", "sleep_count", "step_now", "mac", "asleep")
    }
    try:
        res = await rt["presence_sim"].async_configure_battery_sleep(payload)
        connection.send_result(msg["id"], res)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/update_mobile_presence",
        vol.Optional("enabled"): bool,
        vol.Optional("interval_seconds"): vol.Coerce(int),
        vol.Optional("step_now", default=False): bool,
        vol.Optional("mac"): str,
        vol.Optional("away"): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_update_mobile_presence(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    rt = _get_runtime(hass)
    if not rt or not rt.get("presence_sim"):
        connection.send_error(msg["id"], "not_configured", "Presence simulator is unavailable")
        return
    payload = {
        k: v for k, v in msg.items() if k in ("enabled", "interval_seconds", "step_now", "mac", "away")
    }
    try:
        res = await rt["presence_sim"].async_configure_mobile_presence(payload)
        connection.send_result(msg["id"], res)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/clone_live_ha",
        vol.Required("ha_url"): str,
        vol.Required("token"): str,
        vol.Optional("domains"): list,
        vol.Optional("anonymize", default=False): bool,
        vol.Optional("replace", default=False): bool,
        vol.Optional("dry_run", default=False): bool,
        vol.Optional("max_devices", default=250): vol.Coerce(int),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_clone_live_ha(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Clone entities and registries from a live HA instance using an ephemeral token."""
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        fetched = await async_fetch_live_ha(
            hass,
            ha_url=msg["ha_url"],
            token=msg["token"],
        )
        built = build_profile_from_ha_data(
            states=fetched["states"],
            floors=fetched["floors"],
            areas=fetched["areas"],
            devices=fetched["devices"],
            entities=fetched["entities"],
            domains=msg.get("domains"),
            anonymize=bool(msg.get("anonymize", False)),
            max_devices=int(msg.get("max_devices", 250)),
            profile_name="Cloned HA Profile",
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))
        return
    except RuntimeError as err:
        connection.send_error(msg["id"], "clone_failed", str(err))
        return

    result: dict[str, Any] = {
        "dry_run": bool(msg.get("dry_run", False)),
        "registry_source": fetched["registry_source"],
        "warnings": fetched["warnings"],
        "summary": built["summary"],
    }
    if not result["dry_run"]:
        imported = await rt["virtual_manager"].async_import_profile(
            built["profile"], replace=bool(msg.get("replace", False))
        )
        result["imported"] = imported
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/import_files",
        vol.Required("files"): list,
        vol.Optional("domains"): list,
        vol.Optional("anonymize", default=False): bool,
        vol.Optional("replace", default=False): bool,
        vol.Optional("dry_run", default=False): bool,
        vol.Optional("max_devices", default=250): vol.Coerce(int),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_import_files(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Import uploaded HA registry JSONs, states, profiles, and protocol snapshots."""
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        parsed = parse_uploaded_files(
            msg["files"],
            domains=msg.get("domains"),
            anonymize=bool(msg.get("anonymize", False)),
            max_devices=int(msg.get("max_devices", 250)),
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))
        return

    dry_run = bool(msg.get("dry_run", False))
    result: dict[str, Any] = {
        "dry_run": dry_run,
        "detected_files": parsed["detected_files"],
        "profile_summary": parsed["profile_summary"],
        "snapshots_count": len(parsed["protocol_snapshots"]),
    }

    if not dry_run:
        vmgr = rt["virtual_manager"]
        if parsed["profile"] is not None:
            result["imported"] = await vmgr.async_import_profile(
                parsed["profile"], replace=bool(msg.get("replace", False))
            )
        saved_snaps: list[dict[str, Any]] = []
        for snap in parsed["protocol_snapshots"]:
            saved_snaps.append(await vmgr.async_save_snapshot(snap))
        result["saved_snapshots"] = saved_snaps

    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/remove_snapshot",
        vol.Required("snapshot_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_remove_snapshot(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Remove a saved protocol snapshot."""
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    try:
        res = await rt["virtual_manager"].async_remove_snapshot(msg["snapshot_id"])
        connection.send_result(msg["id"], res)
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_input", str(err))
    except KeyError as err:
        connection.send_error(msg["id"], "not_found", str(err))


async def _async_orch_request(
    hass: HomeAssistant,
    base_url: str,
    method: str,
    path: str,
    json_body: dict[str, Any] | None = None,
    timeout_seconds: int = 10,
) -> tuple[int, Any]:
    clean_url = validate_http_url(base_url, allow_empty=False)
    session = async_get_clientsession(hass)
    kwargs: dict[str, Any] = {}
    if json_body is not None:
        kwargs["json"] = json_body
    if aiohttp is not None:
        kwargs["timeout"] = aiohttp.ClientTimeout(total=timeout_seconds)

    async def _do_req() -> tuple[int, Any]:
        req_fn = getattr(session, method.lower())
        async with req_fn(f"{clean_url}{path}", **kwargs) as resp:
            return int(resp.status), await resp.json()

    try:
        return await asyncio.wait_for(_do_req(), timeout=timeout_seconds)
    except (TimeoutError, asyncio.TimeoutError) as err:  # noqa: UP041
        raise RuntimeError("Timed out reaching Simulator Lab Orchestrator") from err
    except OSError as err:
        raise RuntimeError("Network error reaching Simulator Lab Orchestrator") from err


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/orchestrator_status"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_orchestrator_status(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return status of the optional protocol orchestrator."""
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    orch_url = str(rt.get("orchestrator_url") or "").strip()
    if not orch_url:
        connection.send_result(msg["id"], {"connected": False, "standalone": True})
        return
    try:
        status, state_data = await _async_orch_request(hass, orch_url, "GET", "/api/state")
        if status >= 400:
            connection.send_error(msg["id"], "orchestrator_error", f"Orchestrator returned HTTP {status}")
            return
        connection.send_result(
            msg["id"],
            {
                "connected": True,
                "standalone": False,
                "orchestrator_url": orch_url,
                "network_mode": state_data.get("network_mode"),
                "packs": state_data.get("packs", []),
                "devices": state_data.get("devices", []),
                "scenarios": state_data.get("scenarios", []),
                "auto_roam": state_data.get("auto_roam"),
                "auto_outage": state_data.get("auto_outage"),
                "telemetry_sim": state_data.get("telemetry_sim"),
                "port_stress": state_data.get("port_stress"),
                "ping_responder": state_data.get("ping_responder"),
                "topology": state_data.get("topology"),
                "ipam": state_data.get("ipam"),
                "recent_events": state_data.get("recent_events", []),
            },
        )
    except (ValueError, RuntimeError) as err:
        connection.send_result(
            msg["id"],
            {"connected": False, "standalone": False, "orchestrator_url": orch_url, "error": str(err)},
        )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/orchestrator_action",
        vol.Required("action"): str,
        vol.Optional("pack_id"): str,
        vol.Optional("device_id"): str,
        vol.Optional("template_id"): str,
        vol.Optional("name"): str,
        vol.Optional("payload"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_orchestrator_action(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Proxy validated admin actions to the configured protocol orchestrator."""
    rt = _get_runtime(hass)
    if not rt:
        connection.send_error(msg["id"], "not_configured", "HA Simulator Lab is not configured")
        return
    orch_url = str(rt.get("orchestrator_url") or "").strip()
    if not orch_url:
        connection.send_error(msg["id"], "standalone_mode", "No Orchestrator URL configured")
        return

    action = str(msg["action"]).strip().lower()
    pack_id = str(msg.get("pack_id") or "").strip()
    device_id = str(msg.get("device_id") or "").strip()

    try:
        if action in ("enable_pack", "disable_pack"):
            if not _SAFE_ID_RE.match(pack_id):
                raise ValueError("Invalid pack_id")
            verb = "enable" if action == "enable_pack" else "disable"
            status, body = await _async_orch_request(hass, orch_url, "POST", f"/api/packs/{pack_id}/{verb}")
        elif action == "spawn_device":
            if not _SAFE_ID_RE.match(pack_id):
                raise ValueError("Invalid pack_id")
            req_body = {
                "pack_id": pack_id,
                "template_id": str(msg.get("template_id") or ""),
                "name": str(msg.get("name") or ""),
                "config": msg.get("payload") or {},
            }
            status, body = await _async_orch_request(hass, orch_url, "POST", "/api/devices", req_body)
        elif action == "update_device":
            if not _SAFE_ID_RE.match(device_id):
                raise ValueError("Invalid device_id")
            status, body = await _async_orch_request(
                hass, orch_url, "PATCH", f"/api/devices/{device_id}", msg.get("payload") or {}
            )
        elif action == "remove_device":
            if not _SAFE_ID_RE.match(device_id):
                raise ValueError("Invalid device_id")
            status, body = await _async_orch_request(hass, orch_url, "DELETE", f"/api/devices/{device_id}")
        elif action == "run_scenario":
            status, body = await _async_orch_request(
                hass, orch_url, "POST", "/api/scenarios/run", msg.get("payload") or {}
            )
        elif action == "ipam_preview":
            status, body = await _async_orch_request(
                hass, orch_url, "POST", "/api/ipam/preview", msg.get("payload") or {}
            )
        elif action == "reconcile":
            status, body = await _async_orch_request(hass, orch_url, "POST", "/api/reconcile", {})
        elif action in (
            "topology_attach",
            "topology_detach",
            "topology_bind_ap",
            "topology_link_switches",
            "topology_unlink_switches",
            "topology_auto_wire",
            "topology_generate_wired",
            "topology_clear_wired",
        ):
            topo_routes = {
                "topology_attach": "/api/topology/attach",
                "topology_detach": "/api/topology/detach",
                "topology_bind_ap": "/api/topology/bind-ap",
                "topology_link_switches": "/api/topology/link-switches",
                "topology_unlink_switches": "/api/topology/unlink-switches",
                "topology_auto_wire": "/api/topology/auto-wire",
                "topology_generate_wired": "/api/topology/generate-wired",
                "topology_clear_wired": "/api/topology/clear-wired",
            }
            status, body = await _async_orch_request(
                hass, orch_url, "POST", topo_routes[action], msg.get("payload") or {}
            )
        elif action in (
            "auto_roam",
            "auto_roam_trigger",
            "auto_outage",
            "auto_outage_trigger",
            "telemetry_sim",
            "telemetry_sim_trigger",
            "port_stress",
            "port_stress_trigger",
        ):
            route_map = {
                "auto_roam": "/api/auto-roam",
                "auto_roam_trigger": "/api/auto-roam/trigger",
                "auto_outage": "/api/auto-outage",
                "auto_outage_trigger": "/api/auto-outage/trigger",
                "telemetry_sim": "/api/telemetry-sim",
                "telemetry_sim_trigger": "/api/telemetry-sim/trigger",
                "port_stress": "/api/port-stress",
                "port_stress_trigger": "/api/port-stress/trigger",
            }
            status, body = await _async_orch_request(
                hass, orch_url, "POST", route_map[action], msg.get("payload") or {}
            )
        elif action == "load_snapshot":
            if not _SAFE_ID_RE.match(pack_id):
                raise ValueError("Invalid pack_id")
            req_payload = msg.get("payload") or {}
            snapshot_id = str(req_payload.get("snapshot_id") or "").strip()
            if not snapshot_id:
                raise ValueError("Missing snapshot_id")
            _meta, snap_data = await rt["virtual_manager"].async_read_snapshot_payload(snapshot_id)
            snap_body = snap_data if isinstance(snap_data, dict) else {"data": snap_data}
            status, body = await _async_orch_request(
                hass, orch_url, "POST", f"/api/snapshots/{pack_id}", snap_body
            )
        else:
            raise ValueError(f"Unsupported orchestrator action: {action}")
    except (ValueError, KeyError, FileNotFoundError) as err:
        connection.send_error(msg["id"], "invalid_input", str(err))
        return
    except RuntimeError as err:
        connection.send_error(msg["id"], "orchestrator_error", str(err))
        return

    if status >= 400:
        err_msg = body.get("error") if isinstance(body, dict) else f"HTTP {status}"
        connection.send_error(msg["id"], "orchestrator_error", str(err_msg))
        return
    connection.send_result(msg["id"], body)
