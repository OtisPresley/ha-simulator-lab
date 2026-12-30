"""Admin-gated WebSocket API for HA Simulator Lab."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from .cloner import (
    CLONEABLE_DOMAINS,
    async_fetch_live_ha,
    build_profile_from_ha_data,
    parse_uploaded_files,
)
from .const import CAMERA_SCENES, DOMAIN, HOME_PRESETS, VIRTUAL_DEVICE_TEMPLATES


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
        ws_add_device,
        ws_generate_devices,
        ws_update_device,
        ws_remove_device,
        ws_reset_devices,
        ws_export_profile,
        ws_import_profile,
        ws_update_household_sim,
        ws_clone_live_ha,
        ws_import_files,
        ws_remove_snapshot,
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
