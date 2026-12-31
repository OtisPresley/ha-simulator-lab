"""Real cross-integration end-to-end verification tests.

These tests dynamically load sibling repositories from ``REPO_ROOT.parent`` and
skip cleanly when run in standalone CI (where only ``ha-simulator-lab`` is
checked out). Locally they verify wire-level compatibility against:
- ``control4-mediaplayer`` (Control4 UDP amp/matrix switch + Episode TCP JSON)
- ``snmp-switch-manager`` (``SwitchSnmpClient`` over SNMPv2c & SNMPv3 + SETs)
- ``snmp-network-manager`` (``TopologyEngine`` + live UniFi HTTPS + PoE cascade)
- ``otis-ai-companion`` (presence classification & 7-pack blueprint audit)
"""

from __future__ import annotations

import asyncio
import contextlib
import http.cookiejar
import importlib.util
import json
import socket
import ssl
import sys
import types
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = REPO_ROOT.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

CONTROL4_DIR = WORKSPACE_ROOT / "control4-mediaplayer" / "custom_components" / "control4_mediaplayer"
SNMP_SWITCH_CC_DIR = WORKSPACE_ROOT / "snmp-switch-manager" / "custom_components"
SNMP_NET_CC_DIR = WORKSPACE_ROOT / "snmp-network-manager" / "custom_components"
OTIS_CC_DIR = WORKSPACE_ROOT / "otis-ai-companion" / "custom_components"


def _http_exchange(host: str, port: int, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    req = (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(raw_body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("latin-1") + raw_body
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(req)
        chunks = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    resp_raw = b"".join(chunks)
    head, payload = resp_raw.split(b"\r\n\r\n", 1)
    status = int(head.split(b" ", 2)[1])
    return status, json.loads(payload.decode("utf-8")) if payload else {}


def _unifi_https_fetch(port: int, username: str = "admin", password: str = "labpass") -> tuple[list[dict], list[dict]]:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ctx),
        urllib.request.HTTPCookieProcessor(cj),
    )
    login_req = urllib.request.Request(
        f"https://127.0.0.1:{port}/api/login",
        data=json.dumps({"username": username, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(login_req, timeout=5) as resp:
        assert resp.status == 200
    with opener.open(f"https://127.0.0.1:{port}/proxy/network/api/s/default/stat/device", timeout=5) as resp:
        assert resp.status == 200
        devices = json.loads(resp.read().decode("utf-8"))["data"]
    with opener.open(f"https://127.0.0.1:{port}/proxy/network/api/s/default/stat/sta", timeout=5) as resp:
        assert resp.status == 200
        clients = json.loads(resp.read().decode("utf-8"))["data"]
    return devices, clients


def _load_file_module(mod_name: str, file_path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(mod_name, file_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def _isolated_sibling_imports(*extra_sys_paths: Path, module_prefixes: tuple[str, ...] = ()):
    """Isolate sys.path, sys.modules, and minor HA stub attributes for sibling imports."""
    saved_path = list(sys.path)
    saved_mods = dict(sys.modules)
    ha_core = sys.modules.get("homeassistant.core")
    ha_exc = sys.modules.get("homeassistant.exceptions")
    ha_helpers = sys.modules.get("homeassistant.helpers")
    vol_mod = sys.modules.get("voluptuous")
    added_attrs: list[tuple[types.ModuleType, str, bool, Any]] = []
    added_mods: list[str] = []

    def _ensure_attr(mod: types.ModuleType | None, name: str, value: Any) -> None:
        if mod is None:
            return
        existed = hasattr(mod, name)
        old = getattr(mod, name, None)
        if not existed:
            setattr(mod, name, value)
            added_attrs.append((mod, name, existed, old))

    def _ensure_submod(full_name: str) -> types.ModuleType:
        if full_name in sys.modules:
            return sys.modules[full_name]
        mod = types.ModuleType(full_name)
        sys.modules[full_name] = mod
        added_mods.append(full_name)
        if "." in full_name:
            parent_name, child_name = full_name.rsplit(".", 1)
            parent = sys.modules.get(parent_name)
            if parent is not None:
                _ensure_attr(parent, child_name, mod)
        return mod

    # Provide lightweight HA helpers if absent from conftest stubs
    _ensure_attr(ha_core, "State", object)
    _ensure_attr(vol_mod, "In", lambda values: values)
    _ensure_attr(ha_exc, "ConfigEntryAuthFailed", type("ConfigEntryAuthFailed", (Exception,), {}))
    _ensure_attr(ha_exc, "ConfigEntryNotReady", type("ConfigEntryNotReady", (Exception,), {}))
    _ensure_attr(ha_helpers, "__path__", [])

    if "homeassistant.helpers.config_validation" not in sys.modules:
        cv_mod = _ensure_submod("homeassistant.helpers.config_validation")
        cv_mod.config_entry_only_config_schema = lambda domain: (lambda cfg: cfg)
        cv_mod.empty_config_schema = lambda domain: (lambda cfg: cfg)
        cv_mod.boolean = bool
        cv_mod.string = str
        cv_mod.positive_int = int

    if "homeassistant.helpers.update_coordinator" not in sys.modules:
        uc_mod = _ensure_submod("homeassistant.helpers.update_coordinator")

        class _DataUpdateCoordinator:
            def __class_getitem__(cls, _item: Any) -> Any:
                return cls

            def __init__(self, hass: Any, logger: Any, **kwargs: Any) -> None:
                self.hass = hass
                self.logger = logger
                self.data: Any = None

        uc_mod.DataUpdateCoordinator = _DataUpdateCoordinator
        uc_mod.UpdateFailed = type("UpdateFailed", (Exception,), {})
        uc_mod.CoordinatorEntity = object

    if "homeassistant.helpers.storage" not in sys.modules:
        st_mod = _ensure_submod("homeassistant.helpers.storage")

        class _Store:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                self._data: Any = None

            async def async_load(self) -> Any:
                return self._data

            async def async_save(self, data: Any) -> None:
                self._data = data

        st_mod.Store = _Store

    if "homeassistant.helpers.area_registry" in sys.modules:
        ar_mod = sys.modules["homeassistant.helpers.area_registry"]
        _ensure_attr(ar_mod, "AreaRegistry", object)
    if "homeassistant.helpers.device_registry" in sys.modules:
        dr_mod = sys.modules["homeassistant.helpers.device_registry"]
        _ensure_attr(dr_mod, "DeviceRegistry", object)
        _ensure_attr(dr_mod, "DeviceEntry", object)
    if "homeassistant.helpers.entity_registry" in sys.modules:
        er_mod = sys.modules["homeassistant.helpers.entity_registry"]
        _ensure_attr(er_mod, "EntityRegistry", object)

    for p in extra_sys_paths:
        p_str = str(p)
        if p_str not in sys.path:
            sys.path.insert(0, p_str)

    try:
        yield
    finally:
        sys.path[:] = saved_path
        for name in list(sys.modules):
            if name not in saved_mods:
                if name in added_mods or (module_prefixes and name.startswith(module_prefixes)):
                    sys.modules.pop(name, None)
        for mod, name, existed, old in reversed(added_attrs):
            if existed:
                setattr(mod, name, old)
            elif hasattr(mod, name):
                delattr(mod, name)


class _ExecutorHass:
    """Minimal fake HomeAssistant exposing async_add_executor_job for client tests."""

    def __init__(self) -> None:
        self.states = MagicMock()
        self.config_entries = MagicMock()
        self.config_entries.async_entries = lambda domain=None: []

    async def async_add_executor_job(self, func: Any, *args: Any) -> Any:
        return await asyncio.to_thread(func, *args)


@pytest.mark.skipif(not CONTROL4_DIR.is_dir(), reason="control4-mediaplayer sibling repo not present")
@pytest.mark.asyncio
async def test_e2e_control4_and_episode_managers() -> None:
    from simulators.base import NetworkAllocator
    from simulators.packs.av_matrix_pack import AvMatrixSimulatorPack

    with _isolated_sibling_imports(module_prefixes=("_e2e_c4_",)):
        mgr_mod = _load_file_module("_e2e_c4_manager", CONTROL4_DIR / "manager.py")
        amp_mod = _load_file_module("_e2e_c4_amp", CONTROL4_DIR / "control4Amp.py")

        alloc = NetworkAllocator(mode="port_multiplex", bind_host="127.0.0.1")
        pack = AvMatrixSimulatorPack()
        await pack.start(alloc)
        try:
            # 1. Control4 8-zone matrix amp (UDP)
            ep_amp = await pack.spawn_device("c4_8zone_amp", "E2E C4 Amp", {"port": 0})
            c4_mgr = mgr_mod.Control4AmpManager(host="127.0.0.1", port=ep_amp.port, udp_timeout=2.0)
            c4_ch = amp_mod.AmpChannel(c4_mgr, 1)

            info = await c4_mgr.async_device_info()
            assert info and info.get("mac")

            await c4_ch.async_turn_on(volume=0.45)
            await c4_ch.async_set_source(3)
            await c4_ch.async_mute_volume(True)
            await c4_ch.async_mute_volume(False)

            status = await c4_mgr.async_status(max_age=0)
            assert status is not None
            z1 = mgr_mod.zone_state(status, 1, None)
            assert z1 is not None and z1["on"] is True
            assert z1["source_index"] == 3
            assert abs(z1["volume"] - 0.45) <= 0.02
            assert z1["muted"] is False

            await c4_ch.async_turn_off()
            status_off = await c4_mgr.async_status(max_age=0)
            z1_off = mgr_mod.zone_state(status_off, 1, None)
            assert z1_off is not None and z1_off["on"] is False

            # 2. Control4 16-zone audio matrix switch (UDP, c4.asw.*)
            ep_sw = await pack.spawn_device("c4_16zams_matrix", "E2E C4 Matrix", {"port": 0})
            sw_mgr = mgr_mod.Control4MatrixSwitchManager(host="127.0.0.1", port=ep_sw.port, udp_timeout=2.0)
            sw_ch = amp_mod.AmpChannel(sw_mgr, 2)

            await sw_ch.async_turn_on(volume=0.60)
            await sw_ch.async_set_source(4)
            await sw_ch.async_mute_volume(True)
            sw_status = await sw_mgr.async_status(max_age=0)
            assert sw_status is not None
            z2 = mgr_mod.zone_state(sw_status, 2, None)
            assert z2 is not None and z2["on"] is True
            assert z2["source_index"] == 4
            assert abs(z2["volume"] - 0.60) <= 0.02
            assert z2["muted"] is True
            await sw_ch.async_turn_off()
            assert mgr_mod.zone_state(await sw_mgr.async_status(max_age=0), 2, None)["on"] is False

            # 3. Episode Response 12-zone DSP amp (TCP \x00-framed JSON)
            ep_epi = await pack.spawn_device("ea_rsp_12d", "E2E Episode DSP", {"port": 0})
            epi_mgr = mgr_mod.EpisodeAmpManager(
                host="127.0.0.1",
                port=ep_epi.port,
                username="episode",
                password="",
                timeout=2.0,
            )
            epi_ch = amp_mod.AmpChannel(epi_mgr, 1)
            try:
                ok, err = await epi_mgr.async_validate_connection()
                assert ok is True, f"Episode validation failed: {err}"

                await epi_ch.async_turn_on(volume=0.50)
                await epi_ch.async_set_source(2)
                await epi_ch.async_mute_volume(True)
                epi_status = await epi_mgr.async_status(max_age=0)
                assert epi_status is not None
                ez1 = mgr_mod.zone_state(epi_status, 1, None)
                assert ez1 is not None and ez1["on"] is True
                assert ez1["source_index"] == 2
                assert abs(ez1["volume"] - 0.50) <= 0.02
                assert ez1["muted"] is True

                await epi_ch.async_turn_off()
                epi_off = await epi_mgr.async_status(max_age=0)
                assert mgr_mod.zone_state(epi_off, 1, None)["on"] is False
            finally:
                await epi_mgr.async_close()
        finally:
            await pack.stop()


@pytest.mark.skipif(not SNMP_SWITCH_CC_DIR.is_dir(), reason="snmp-switch-manager sibling repo not present")
@pytest.mark.asyncio
async def test_e2e_snmp_switch_manager_v2c_and_v3() -> None:
    from simulators.base import NetworkAllocator
    from simulators.packs.snmp_pack import SnmpSimulatorPack

    with _isolated_sibling_imports(SNMP_SWITCH_CC_DIR, module_prefixes=("snmp_switch_manager",)):
        from snmp_switch_manager.const import (
            CONF_ENV_ENABLE,
            CONF_POE_ENABLE,
            CONF_SNMPV3_AUTH_PASSWORD,
            CONF_SNMPV3_AUTH_PROTOCOL,
            CONF_SNMPV3_PRIV_PASSWORD,
            CONF_SNMPV3_PRIV_PROTOCOL,
            CONF_SNMPV3_USERNAME,
            SNMP_VERSION_V2C,
            SNMP_VERSION_V3,
            SNMPV3_AUTH_SHA,
            SNMPV3_PRIV_AES,
        )
        from snmp_switch_manager.snmp import SwitchSnmpClient

        alloc = NetworkAllocator(mode="port_multiplex", bind_host="127.0.0.1")
        pack = SnmpSimulatorPack()
        await pack.start(alloc)
        hass = _ExecutorHass()
        try:
            # SNMPv2c
            ep_v2 = await pack.spawn_device(
                "managed_switch_8p",
                "E2E Switch v2c",
                {"port": 0, "community": "public"},
            )
            c_v2 = SwitchSnmpClient(
                hass,
                "127.0.0.1",
                {"version": SNMP_VERSION_V2C, "community": "public", "port": ep_v2.port},
                poe_options={CONF_POE_ENABLE: True},
                env_options={CONF_ENV_ENABLE: True},
            )
            try:
                await c_v2.async_initialize()
                data_v2 = await c_v2.async_poll()
                assert c_v2.cache.get("sysDescr")
                assert c_v2.cache.get("sysName") == "E2E Switch v2c"
                if_table_v2 = data_v2.get("ifTable") or {}
                assert len(if_table_v2) >= 8
                assert data_v2.get("poe_ports") or data_v2.get("poe_budget_total_w")
                assert (
                    data_v2.get("env_cpu_5s") is not None
                    or data_v2.get("env_unit_temp_c") is not None
                    or data_v2.get("env_temps_c")
                )

                assert await c_v2.set_admin_status(1, 2)
                assert await c_v2.set_poe_admin(1, 1, 2)
                assert await c_v2.set_alias(1, "Uplink-Main")
                mib_v2 = pack.get_mib(ep_v2.device_id)
                port1_v2 = next(p for p in mib_v2.get_ports_summary() if p["if_index"] == 1)
                assert port1_v2["admin_up"] is False
                assert port1_v2["oper_up"] is False
                assert port1_v2["poe_enabled"] is False
                assert port1_v2["alias"] == "Uplink-Main"
            finally:
                await c_v2.async_close()

            # SNMPv3 (SHA + AES)
            ep_v3 = await pack.spawn_device(
                "managed_switch_8p",
                "E2E Switch v3",
                {
                    "port": 0,
                    "v3_user": "labadmin",
                    "v3_auth_key": "labauthpass123",
                    "v3_priv_key": "labprivpass123",
                },
            )
            c_v3 = SwitchSnmpClient(
                hass,
                "127.0.0.1",
                {
                    "version": SNMP_VERSION_V3,
                    "port": ep_v3.port,
                    CONF_SNMPV3_USERNAME: "labadmin",
                    CONF_SNMPV3_AUTH_PROTOCOL: SNMPV3_AUTH_SHA,
                    CONF_SNMPV3_AUTH_PASSWORD: "labauthpass123",
                    CONF_SNMPV3_PRIV_PROTOCOL: SNMPV3_PRIV_AES,
                    CONF_SNMPV3_PRIV_PASSWORD: "labprivpass123",
                },
                poe_options={CONF_POE_ENABLE: True},
                env_options={CONF_ENV_ENABLE: True},
            )
            try:
                await c_v3.async_initialize()
                data_v3 = await c_v3.async_poll()
                assert c_v3.cache.get("sysDescr")
                assert c_v3.cache.get("sysName") == "E2E Switch v3"
                if_table_v3 = data_v3.get("ifTable") or {}
                assert len(if_table_v3) >= 8
                assert data_v3.get("poe_ports") or data_v3.get("poe_budget_total_w")

                assert await c_v3.set_admin_status(1, 2)
                assert await c_v3.set_poe_admin(1, 1, 2)
                mib_v3 = pack.get_mib(ep_v3.device_id)
                port1_v3 = next(p for p in mib_v3.get_ports_summary() if p["if_index"] == 1)
                assert port1_v3["admin_up"] is False
                assert port1_v3["oper_up"] is False
                assert port1_v3["poe_enabled"] is False
            finally:
                await c_v3.async_close()
        finally:
            await pack.stop()


@pytest.mark.skipif(
    not (SNMP_NET_CC_DIR.is_dir() and SNMP_SWITCH_CC_DIR.is_dir()),
    reason="snmp-network-manager / snmp-switch-manager sibling repos not present",
)
@pytest.mark.asyncio
async def test_e2e_snmp_network_manager_topology_and_cascade(tmp_path: Path) -> None:
    from simulators.orchestrator import OrchestratorServer

    with _isolated_sibling_imports(
        SNMP_SWITCH_CC_DIR,
        SNMP_NET_CC_DIR,
        module_prefixes=("snmp_switch_manager", "snmp_network_manager"),
    ):
        from snmp_network_manager.topology import TopologyEngine
        from snmp_switch_manager.const import SNMP_VERSION_V2C
        from snmp_switch_manager.snmp import SwitchSnmpClient

        orch = OrchestratorServer(
            host="127.0.0.1",
            port=0,
            network_mode="port_multiplex",
            bind_host="127.0.0.1",
            persist_dir=str(tmp_path / "state"),
            manage_ping=False,
        )
        await orch.start()
        hass = _ExecutorHass()
        sw_client = None
        gw_client = None
        try:
            st, _ = await asyncio.to_thread(
                _http_exchange, "127.0.0.1", orch.port, "POST", "/api/packs/unifi/enable"
            )
            assert st == 200
            _, sw_ep = await asyncio.to_thread(
                _http_exchange,
                "127.0.0.1",
                orch.port,
                "POST",
                "/api/devices",
                {"pack_id": "snmp", "template_id": "managed_switch_8p", "name": "Lab Switch"},
            )
            _, gw_ep = await asyncio.to_thread(
                _http_exchange,
                "127.0.0.1",
                orch.port,
                "POST",
                "/api/devices",
                {"pack_id": "snmp", "template_id": "network_gateway", "name": "Lab Gateway"},
            )
            _, u_ep = await asyncio.to_thread(
                _http_exchange,
                "127.0.0.1",
                orch.port,
                "POST",
                "/api/devices",
                {"pack_id": "unifi", "template_id": "unifi_controller", "name": "Lab UniFi"},
            )

            sw_client = SwitchSnmpClient(
                hass,
                "127.0.0.1",
                {"version": SNMP_VERSION_V2C, "community": "public", "port": sw_ep["port"]},
            )
            gw_client = SwitchSnmpClient(
                hass,
                "127.0.0.1",
                {"version": SNMP_VERSION_V2C, "community": "public", "port": gw_ep["port"]},
            )
            await sw_client.async_initialize()
            await gw_client.async_initialize()

            # Auto-wire switch <-> gateway LLDP + generate non-WiFi wired devices
            st, _ = await asyncio.to_thread(
                _http_exchange, "127.0.0.1", orch.port, "POST", "/api/topology/auto-wire", {}
            )
            assert st == 200
            st, gen_wired = await asyncio.to_thread(
                _http_exchange,
                "127.0.0.1",
                orch.port,
                "POST",
                "/api/topology/generate-wired",
                {"count": 3, "switch_id": sw_ep["device_id"]},
            )
            assert st == 200 and gen_wired["count"] == 3

            engine = TopologyEngine(hass)
            sw_raw = await engine._async_fetch_switch_raw_data("Lab Switch", sw_client)
            gw_raw = await engine._async_fetch_switch_raw_data("Lab Gateway", gw_client)

            assert sw_raw.get("if_names")
            assert sw_raw.get("if_operstatus")
            assert sw_raw.get("base_mac")
            assert sw_raw.get("lldp_names")
            assert sw_raw.get("q_fdb") or sw_raw.get("fdb")
            assert gw_raw.get("arp_mac")
            assert int(gw_raw.get("ip_forwarding") or 0) == 1
            assert int(sw_raw.get("ip_forwarding") or 0) == 2
            assert gw_raw.get("ip_addrs")
            arp_oids_all = [str(o) for o, _ in (gw_raw.get("arp_mac") or [])]
            for wd in gen_wired["created"]:
                assert any(o.endswith(f".{wd['ip']}") for o in arp_oids_all)

            # Live UniFi HTTPS controller API check
            u_https_port = u_ep["state"]["https_port"]
            u_devs, u_clients = await asyncio.to_thread(_unifi_https_fetch, u_https_port)
            by_name = {d.get("name"): d for d in u_devs}
            assert "Lab AP Main" in by_name and by_name["Lab AP Main"]["state"] == 1
            assert "Lab AP Garage" in by_name and by_name["Lab AP Garage"]["state"] == 1
            garage_uplink = by_name["Lab AP Garage"].get("uplink") or {}
            assert garage_uplink.get("type") == "wireless"
            assert garage_uplink.get("uplink_mac") == by_name["Lab AP Main"]["mac"]
            assert len(u_clients) == 6

            # Cut PoE on port 1 via REAL SNMP SET from snmp-switch-manager
            # (keeps link independent unless ifAdminStatus is also disabled, yet cascades powered APs!)
            assert await sw_client.set_poe_admin(1, 1, 2)
            await orch.flush_coupling()

            u_devs_down, u_clients_down = await asyncio.to_thread(_unifi_https_fetch, u_https_port)
            by_name_down = {d.get("name"): d for d in u_devs_down}
            assert by_name_down["Lab AP Main"]["state"] == 0
            assert by_name_down["Lab AP Garage"]["state"] == 0
            assert len(u_clients_down) == 2

            # Dropped AP MACs purged from switch FDB & gateway ARP
            sw_raw_down = await engine._async_fetch_switch_raw_data("Lab Switch", sw_client)
            gw_raw_down = await engine._async_fetch_switch_raw_data("Lab Gateway", gw_client)
            fdb_entries = sw_raw_down.get("q_fdb") or []
            assert not any(str(oid).endswith(".2.1.1") for oid, _ in fdb_entries)
            arp_oids = [str(oid) for oid, _ in (gw_raw_down.get("arp_mac") or [])]
            assert not any(oid.endswith(".10.250.1.10") for oid in arp_oids)

            # Disabling admin status via REAL SNMP SET drops ifOperStatus to 2 (down)
            assert await sw_client.set_admin_status(1, 2)
            sw_raw_admin_down = await engine._async_fetch_switch_raw_data("Lab Switch", sw_client)
            oper_map = {
                str(oid).split(".")[-1]: str(val)
                for oid, val in (sw_raw_admin_down.get("if_operstatus") or [])
            }
            assert oper_map.get("1") == "2"

            # Restore via orchestrator scenario
            st, _ = await asyncio.to_thread(
                _http_exchange,
                "127.0.0.1",
                orch.port,
                "POST",
                "/api/scenarios/run",
                {"scenario_id": "restore_main_ap"},
            )
            assert st == 200
            u_devs_up, u_clients_up = await asyncio.to_thread(_unifi_https_fetch, u_https_port)
            by_name_up = {d.get("name"): d for d in u_devs_up}
            assert by_name_up["Lab AP Main"]["state"] == 1
            assert by_name_up["Lab AP Garage"]["state"] == 1
            assert len(u_clients_up) == 6
        finally:
            if sw_client is not None:
                await sw_client.async_close()
            if gw_client is not None:
                await gw_client.async_close()
            await orch.stop()


@pytest.mark.skipif(not OTIS_CC_DIR.is_dir(), reason="otis-ai-companion sibling repo not present")
@pytest.mark.asyncio
async def test_e2e_otis_ai_companion_virtual_home(tmp_path: Path) -> None:
    from unittest.mock import patch

    from custom_components.ha_simulator_lab.device_presence_sim import DevicePresenceSimulator
    from custom_components.ha_simulator_lab.household_sim import HouseholdActivitySimulator
    from tests.test_ha_simulator_lab import _make_manager

    hass, mgr, fr, ar, er, dr = _make_manager(tmp_path)
    with (
        patch("custom_components.ha_simulator_lab.virtual_devices.fr.async_get", return_value=fr),
        patch("custom_components.ha_simulator_lab.virtual_devices.ar.async_get", return_value=ar),
        patch("custom_components.ha_simulator_lab.virtual_devices.er.async_get", return_value=er),
        patch("custom_components.ha_simulator_lab.virtual_devices.dr.async_get", return_value=dr),
    ):
        await mgr.async_load()
        await mgr.async_apply_home_preset("suburban_home")
        await mgr.async_generate_devices(
            {
                "light": 6,
                "motion_sensor": 4,
                "occupancy_sensor": 3,
                "door_sensor": 2,
                "lock": 1,
                "camera": 2,
                "climate": 1,
                "battery_sensor": 2,
                "mobile_tracker": 1,
            },
            distribution="even",
            seed=42,
        )

    # Populate simulated areas/entities into registries & hass.states for Otis
    areas_by_id: dict[str, Any] = {}
    for area in mgr.list_areas():
        area_obj = types.SimpleNamespace(
            id=area["area_id"],
            name=area["name"],
            floor_id=area.get("floor_id"),
            aliases=set(),
        )
        areas_by_id[area["area_id"]] = area_obj

    entities_by_id: dict[str, Any] = {}
    state_map: dict[str, Any] = {}
    motion_ids: list[str] = []
    door_ids: list[str] = []

    from custom_components.ha_simulator_lab.const import VIRTUAL_DEVICE_TEMPLATES

    for dev in mgr.list_devices():
        platform = dev["platform"]
        tpl = VIRTUAL_DEVICE_TEMPLATES.get(dev.get("template_id") or "", {})
        slug = dev["name"].lower().replace(" ", "_")
        entity_id = f"{platform}.{slug}"
        dc = dev.get("device_class") or tpl.get("device_class") or ""
        st_data = dev.get("state") or {}
        if platform == "binary_sensor":
            state_val = "on" if st_data.get("is_on") else "off"
            if dc in ("motion", "occupancy"):
                motion_ids.append(entity_id)
            elif dc == "door":
                door_ids.append(entity_id)
        elif platform in ("light", "switch", "fan"):
            state_val = "on" if st_data.get("is_on") else "off"
        elif platform == "lock":
            state_val = "locked" if st_data.get("is_locked", True) else "unlocked"
        elif platform == "sensor":
            state_val = str(st_data.get("value", 0))
        elif platform == "climate":
            state_val = str(st_data.get("hvac_mode", "heat_cool"))
        else:
            state_val = "idle"
        attrs = {"friendly_name": dev["name"]}
        if dc:
            attrs["device_class"] = dc
        entities_by_id[entity_id] = types.SimpleNamespace(
            entity_id=entity_id,
            area_id=dev.get("area_id"),
            device_id=dev.get("id") or dev.get("device_id") or entity_id,
            domain=platform,
            platform="ha_simulator_lab",
            disabled_by=None,
            hidden_by=None,
            original_device_class=dc or None,
            device_class=dc or None,
            entity_category=None,
        )
        state_map[entity_id] = types.SimpleNamespace(
            entity_id=entity_id,
            state=state_val,
            attributes=attrs,
        )

    assert motion_ids, "Expected suburban_home preset to include motion/occupancy sensors"

    # Household activity & presence simulator state transitions
    hh = HouseholdActivitySimulator(hass, mgr)
    await hh.async_step()
    presence = DevicePresenceSimulator(hass, mgr)
    await presence.async_step_battery_sleep()
    await presence.async_step_mobile_presence()
    bat_status = presence.get_battery_status()
    mob_status = presence.get_mobile_status()
    assert isinstance(bat_status, dict) and "devices" in bat_status
    assert isinstance(mob_status, dict) and "devices" in mob_status

    hass.states.async_all = lambda domain=None: [
        s for s in state_map.values() if domain is None or s.entity_id.startswith(f"{domain}.")
    ]
    hass.states.get = lambda eid: state_map.get(eid)

    area_reg = types.SimpleNamespace(
        areas=areas_by_id,
        async_get_area=lambda aid: areas_by_id.get(aid),
        async_list_areas=lambda: list(areas_by_id.values()),
    )
    ent_reg = types.SimpleNamespace(
        entities=entities_by_id,
        async_get=lambda eid: entities_by_id.get(eid),
    )

    with _isolated_sibling_imports(OTIS_CC_DIR, module_prefixes=("otis_ai",)):
        from enum import StrEnum

        import homeassistant.const as ha_const
        import homeassistant.helpers.area_registry as ha_ar
        import homeassistant.helpers.entity_registry as ha_er

        # Lightweight package stub so submodules import without running otis_ai.__init__

        class _Platform(StrEnum):
            CONVERSATION = "conversation"
            SENSOR = "sensor"
            BINARY_SENSOR = "binary_sensor"
            SWITCH = "switch"

        orig_platform = getattr(ha_const, "Platform", None)
        had_platform = hasattr(ha_const, "Platform")
        ha_const.Platform = _Platform
        otis_pkg = types.ModuleType("otis_ai")
        otis_pkg.__path__ = [str(OTIS_CC_DIR / "otis_ai")]
        sys.modules["otis_ai"] = otis_pkg

        orig_ar_get = ha_ar.async_get
        orig_er_get = ha_er.async_get
        ha_ar.async_get = lambda h: area_reg
        ha_er.async_get = lambda h: ent_reg
        try:
            from otis_ai.const import classify_presence_binary_sensor
            from otis_ai.home_blueprint_auditor import audit_home_blueprint

            for mid in motion_ids:
                dc = state_map[mid].attributes.get("device_class", "motion")
                assert classify_presence_binary_sensor(mid, device_class=dc, platform="ha_simulator_lab") not in (
                    "excluded",
                    "ignore",
                )
            for did in door_ids:
                assert classify_presence_binary_sensor(did, device_class="door", platform="ha_simulator_lab") in (
                    "excluded",
                    "ignore",
                )

            report = audit_home_blueprint(hass)
            assert isinstance(report, dict)
            items = report.get("items") or report.get("blueprints") or []
            assert report.get("total_blueprints", 0) >= 1 or len(items) > 0
        finally:
            ha_ar.async_get = orig_ar_get
            ha_er.async_get = orig_er_get
            if had_platform:
                ha_const.Platform = orig_platform
            elif hasattr(ha_const, "Platform"):
                delattr(ha_const, "Platform")
