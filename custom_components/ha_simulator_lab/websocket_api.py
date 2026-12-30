"""Admin-gated WebSocket API for HA Simulator Lab."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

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
