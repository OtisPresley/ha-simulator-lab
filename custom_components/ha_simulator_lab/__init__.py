"""HA Simulator Lab custom integration."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import shutil
import socket
import subprocess
import urllib.parse
from typing import Any

import voluptuous as vol
from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.service import async_register_admin_service

from .const import (
    CARD_JS_FILENAME,
    CARD_URL_BASE,
    CONF_DEFAULT_SSID,
    CONF_ORCHESTRATOR_URL,
    CONF_REGISTER_SIDEBAR,
    DEFAULT_ORCHESTRATOR_URL,
    DEFAULT_REGISTER_SIDEBAR,
    DEFAULT_SSID,
    DOMAIN,
    INTEGRATION_VERSION,
    PLATFORMS,
    SIDEBAR_ICON,
    SIDEBAR_TITLE,
    SIDEBAR_URL_PATH,
)
from .device_presence_sim import DevicePresenceSimulator
from .household_sim import HouseholdActivitySimulator
from .virtual_devices import VirtualHomeManager
from .websocket_api import _async_orch_request, async_register_websocket_commands

_LOGGER = logging.getLogger(__name__)


def _read_manifest_version() -> str:
    manifest_path = os.path.join(os.path.dirname(__file__), "manifest.json")
    with open(manifest_path, encoding="utf-8") as fh:
        data = json.load(fh)
    return str(data.get("version") or INTEGRATION_VERSION)


async def _async_get_version(hass: HomeAssistant) -> str:
    try:
        from homeassistant.loader import async_get_integration

        integration = await async_get_integration(hass, DOMAIN)
        if getattr(integration, "version", None):
            return str(integration.version)
    except Exception:
        pass
    try:
        return await hass.async_add_executor_job(_read_manifest_version)
    except Exception:
        return INTEGRATION_VERSION


async def _async_register_frontend(hass: HomeAssistant, register_sidebar: bool) -> None:
    domain_data = hass.data.setdefault(DOMAIN, {})
    frontend_dir = os.path.join(os.path.dirname(__file__), "frontend")
    card_path = os.path.join(frontend_dir, CARD_JS_FILENAME)
    version = await _async_get_version(hass)
    card_url = f"{CARD_URL_BASE}/{CARD_JS_FILENAME}?v={version}"
    try:
        mtime = await hass.async_add_executor_job(os.path.getmtime, card_path)
        card_url = f"{CARD_URL_BASE}/{CARD_JS_FILENAME}?v={version}&t={int(mtime)}"
    except OSError:
        pass

    if not domain_data.get("_static_registered"):
        if hasattr(hass, "http") and hass.http is not None:
            await hass.http.async_register_static_paths(
                [StaticPathConfig(CARD_URL_BASE, frontend_dir, cache_headers=False)]
            )
        frontend.add_extra_js_url(hass, card_url)
        domain_data["_static_registered"] = True

    if register_sidebar and not domain_data.get("_sidebar_registered"):
        try:
            await panel_custom.async_register_panel(
                hass,
                webcomponent_name="ha-simulator-lab-panel",
                frontend_url_path=SIDEBAR_URL_PATH,
                sidebar_title=SIDEBAR_TITLE,
                sidebar_icon=SIDEBAR_ICON,
                module_url=card_url,
                require_admin=True,
                embed_iframe=False,
            )
            domain_data["_sidebar_registered"] = True
        except Exception as err:
            _LOGGER.warning("Could not register Simulator Lab sidebar panel: %s", err)


def _get_first_runtime(hass: HomeAssistant) -> dict[str, Any]:
    for val in hass.data.get(DOMAIN, {}).values():
        if isinstance(val, dict) and "virtual_manager" in val:
            return val
    raise HomeAssistantError("HA Simulator Lab is not configured")


def _register_admin_services(hass: HomeAssistant) -> None:
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("_services_registered"):
        return

    async def _svc_apply_preset(call: ServiceCall) -> None:
        try:
            await _get_first_runtime(hass)["virtual_manager"].async_apply_home_preset(
                str(call.data["preset_id"])
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err

    async def _svc_add_device(call: ServiceCall) -> None:
        try:
            await _get_first_runtime(hass)["virtual_manager"].async_add_device(
                template_id=str(call.data["template_id"]),
                name=str(call.data["name"]),
                area_id=call.data.get("area_id"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err

    async def _svc_generate_devices(call: ServiceCall) -> None:
        try:
            await _get_first_runtime(hass)["virtual_manager"].async_generate_devices(
                counts=dict(call.data["counts"]),
                area_ids=call.data.get("area_ids"),
                distribution=str(call.data.get("distribution", "even")),
                seed=call.data.get("seed"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err

    async def _svc_update_device(call: ServiceCall) -> None:
        try:
            await _get_first_runtime(hass)["virtual_manager"].async_update_device(
                str(call.data["device_id"]), dict(call.data["payload"])
            )
        except (KeyError, ValueError) as err:
            raise HomeAssistantError(str(err)) from err

    async def _svc_remove_device(call: ServiceCall) -> None:
        try:
            await _get_first_runtime(hass)["virtual_manager"].async_remove_device(
                str(call.data["device_id"])
            )
        except KeyError as err:
            raise HomeAssistantError(str(err)) from err

    async def _svc_reset_devices(_call: ServiceCall) -> None:
        await _get_first_runtime(hass)["virtual_manager"].async_reset_all_devices()

    async_register_admin_service(
        hass, DOMAIN, "apply_preset", _svc_apply_preset, schema=vol.Schema({vol.Required("preset_id"): str})
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "add_device",
        _svc_add_device,
        schema=vol.Schema(
            {
                vol.Required("template_id"): str,
                vol.Required("name"): str,
                vol.Optional("area_id"): str,
            }
        ),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "generate_devices",
        _svc_generate_devices,
        schema=vol.Schema(
            {
                vol.Required("counts"): dict,
                vol.Optional("area_ids"): list,
                vol.Optional("distribution", default="even"): str,
                vol.Optional("seed"): vol.Coerce(int),
            }
        ),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        "update_device",
        _svc_update_device,
        schema=vol.Schema({vol.Required("device_id"): str, vol.Required("payload"): dict}),
    )
    async_register_admin_service(
        hass, DOMAIN, "remove_device", _svc_remove_device, schema=vol.Schema({vol.Required("device_id"): str})
    )
    async_register_admin_service(hass, DOMAIN, "reset_devices", _svc_reset_devices, schema=vol.Schema({}))
    domain_data["_services_registered"] = True


async def _async_sync_orchestrator_client_online(
    hass: HomeAssistant,
    orchestrator_url: str,
    mac: str,
    ip: str,
    online: bool,
) -> None:
    if not orchestrator_url:
        return
    try:
        status, state_data = await _async_orch_request(hass, orchestrator_url, "GET", "/api/state")
        if status >= 400 or not isinstance(state_data, dict):
            return
        for dev in state_data.get("devices", []):
            if dev.get("pack_id") == "unifi" and dev.get("device_id"):
                await _async_orch_request(
                    hass,
                    orchestrator_url,
                    "PATCH",
                    f"/api/devices/{dev['device_id']}",
                    {"client_state": {"mac": mac, "ip": ip, "online": online}},
                )
    except Exception as err:
        _LOGGER.debug("Could not sync client %s online=%s to orchestrator: %s", mac, online, err)


def _ensure_lab_ping_routes(orchestrator_url: str) -> bool:
    """Route simulated 10.250.0.0/16 LAN/VLAN subnets via the orchestrator for ICMP PING."""
    if not orchestrator_url:
        return False
    ip_cmd = shutil.which("ip")
    if not ip_cmd:
        return False
    try:
        host = urllib.parse.urlparse(orchestrator_url).hostname
        if not host:
            return False
        resolved = socket.gethostbyname(host)
        ip_obj = ipaddress.IPv4Address(resolved)
        if not ip_obj.is_private or ip_obj.is_loopback:
            return False
        res = subprocess.run(
            [ip_cmd, "route", "replace", "10.250.0.0/16", "via", str(ip_obj)],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if res.returncode == 0:
            return True
        _LOGGER.debug("Could not add 10.250.0.0/16 route via %s: %s", ip_obj, res.stderr.strip())
    except Exception as err:
        _LOGGER.debug("Skipping lab ICMP route setup for %s: %s", orchestrator_url, err)
    return False


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up HA Simulator Lab from a config entry."""
    cfg = {**entry.data, **entry.options}
    default_ssid = str(cfg.get(CONF_DEFAULT_SSID, DEFAULT_SSID) or DEFAULT_SSID)
    orchestrator_url = str(cfg.get(CONF_ORCHESTRATOR_URL, DEFAULT_ORCHESTRATOR_URL) or "")
    register_sidebar = bool(cfg.get(CONF_REGISTER_SIDEBAR, DEFAULT_REGISTER_SIDEBAR))

    if orchestrator_url:
        await hass.async_add_executor_job(_ensure_lab_ping_routes, orchestrator_url)

    virtual_manager = VirtualHomeManager(hass, entry, default_ssid=default_ssid)
    await virtual_manager.async_load()
    if virtual_manager.default_ssid != default_ssid:
        await virtual_manager.async_set_default_ssid(default_ssid)

    household_sim = HouseholdActivitySimulator(hass, virtual_manager)

    async def _sync_cb(mac: str, ip: str, online: bool) -> None:
        await _async_sync_orchestrator_client_online(hass, orchestrator_url, mac, ip, online)

    presence_sim = DevicePresenceSimulator(
        hass,
        virtual_manager,
        sync_client_online=_sync_cb if orchestrator_url else None,
    )

    @callback
    def _on_ha_stop(_event: Any) -> None:
        household_sim.async_stop()
        presence_sim.async_stop()

    unsub_stop = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_ha_stop)

    domain_data = hass.data.setdefault(DOMAIN, {})
    domain_data[entry.entry_id] = {
        "virtual_manager": virtual_manager,
        "household_sim": household_sim,
        "presence_sim": presence_sim,
        "orchestrator_url": orchestrator_url,
        "unsub_stop": unsub_stop,
    }

    if not domain_data.get("_ws_registered"):
        async_register_websocket_commands(hass)
        domain_data["_ws_registered"] = True

    _register_admin_services(hass)
    await _async_register_frontend(hass, register_sidebar=register_sidebar)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload HA Simulator Lab."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        domain_data = hass.data.get(DOMAIN, {})
        removed = domain_data.pop(entry.entry_id, None)
        if isinstance(removed, dict):
            if "household_sim" in removed:
                removed["household_sim"].async_stop()
            if "presence_sim" in removed:
                removed["presence_sim"].async_stop()
            unsub_stop = removed.get("unsub_stop")
            if callable(unsub_stop):
                unsub_stop()
        has_others = any(isinstance(v, dict) and "virtual_manager" in v for v in domain_data.values())
        if not has_others and domain_data.get("_sidebar_registered"):
            try:
                frontend.async_remove_panel(hass, SIDEBAR_URL_PATH)
                domain_data["_sidebar_registered"] = False
            except Exception:
                pass
    return unload_ok
