"""Central asyncio HTTP control plane for HA Simulator Lab protocol packs."""

from __future__ import annotations

import argparse
import asyncio
import collections
import contextlib
import hashlib
import json
import logging
import os
import random
import re
import signal
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

from simulators.base import (
    BaseSimulatorPack,
    NetworkAllocator,
    NetworkMode,
    PingResponderManager,
)
from simulators.packs import DEFAULT_OPEN_PACKS, PACK_REGISTRY, get_pack_class
from simulators.packs.av_matrix_pack import AvMatrixSimulatorPack
from simulators.packs.http_rest_pack import _read_http_request, _send_json_response
from simulators.packs.snmp_pack import SnmpSimulatorPack
from simulators.packs.unifi_pack import UniFiSimulatorPack

_LOGGER = logging.getLogger("ha_simulator_orchestrator")

# Strictly locally-administered synthetic OUIs (bit 1 of first octet set -> 0x02)
SYNTHETIC_OUIS: dict[str, str] = {
    "snmp": "02:10:00",
    "unifi": "02:20:00",
    "unifi_ap": "02:20:01",
    "unifi_client": "02:20:02",
    "av_matrix": "02:c4:00",
    "mqtt": "02:30:00",
    "http_rest": "02:40:00",
    "modbus": "02:50:00",
    "mdns_ssdp": "02:60:00",
    "generic": "02:42:ac",
}

ROAMING_DEVICE_KEYWORDS: tuple[str, ...] = (
    "laptop",
    "phone",
    "tablet",
    "watch",
    "mobile",
    "deck",
    "handheld",
    "portable",
    "workstation",
)

LAB_SCENARIOS: list[dict[str, str]] = [
    {
        "id": "poe_cut_main_ap",
        "name": "Cut Main AP PoE (Mesh Cascade)",
        "description": (
            "Disables PoE on the primary SNMP switch port 1, dropping Lab AP Main, "
            "mesh child Lab AP Garage, and their clients (ARP/FDB purged + ICMP detached)."
        ),
        "category": "network_fault",
    },
    {
        "id": "restore_main_ap",
        "name": "Restore Main AP PoE",
        "description": (
            "Restores PoE power and link on the primary SNMP switch port 1, bringing "
            "Lab AP Main, mesh child Lab AP Garage, and their clients back online."
        ),
        "category": "recovery",
    },
    {
        "id": "wan_gateway_outage",
        "name": "Simulate WAN Gateway Outage",
        "description": (
            "Takes the SNMP network gateway offline to test timeout and outage diagnostics."
        ),
        "category": "network_fault",
    },
    {
        "id": "high_switch_thermal_load",
        "name": "Switch High CPU & Thermal Spike",
        "description": "Spikes the primary SNMP switch to 94.5% CPU load and 82°C temperature.",
        "category": "hardware_stress",
    },
    {
        "id": "av_party_mode",
        "name": "Whole-Home AV Party Mode",
        "description": "Powers on all zones across AV Matrix amplifiers on Source 1 at 40% volume.",
        "category": "audio",
    },
    {
        "id": "av_all_zones_off",
        "name": "All AV Zones Off",
        "description": "Powers off and unmutes all zones across AV Matrix amplifiers.",
        "category": "audio",
    },
    {
        "id": "reset_all",
        "name": "Reset All Simulator State",
        "description": (
            "Restores active outages and stressed ports, resets SNMP/UniFi/AV devices, "
            "and reconciles L2/L3/ICMP topology."
        ),
        "category": "reset",
    },
]

_DEFAULT_AP_SWITCH_PORTS: dict[str, tuple[str | None, int]] = {
    "02:00:00:00:01:01": (None, 1),
    "02:00:00:00:01:02": (None, 2),
}

WIRED_DEVICE_CATALOG: tuple[tuple[str, int], ...] = (
    ("Synology NAS", 10),
    ("Office Laser Printer", 10),
    ("Rack UPS", 10),
    ("NVR Security Hub", 20),
    ("Apple TV 4K", 10),
    ("HomeLab Server", 10),
    ("Workstation PC", 10),
    ("PoE IP Camera Front", 20),
    ("PoE IP Camera Back", 20),
    ("VoIP Desk Phone", 10),
    ("Gaming Console", 10),
    ("Living Room Smart TV", 10),
    ("Zigbee PoE Coordinator", 20),
    ("Media Matrix Controller", 10),
    ("Studio Mac Mini", 10),
    ("Garage NVR", 20),
    ("Proxmox Node", 10),
    ("Solar Inverter Gateway", 20),
)


def _normalize_mac_clean(mac: str) -> str:
    return re.sub(r"[^0-9A-F]", "", str(mac).upper())


def _format_mac_colon_lower(clean_hex: str) -> str:
    return ":".join(clean_hex[i : i + 2].lower() for i in range(0, 12, 2))


def _allocate_synthetic_mac(
    oui_key: str, used_macs_clean: set[str], seed: str | None = None
) -> str:
    oui = SYNTHETIC_OUIS.get(oui_key, SYNTHETIC_OUIS["generic"])
    oui_clean = _normalize_mac_clean(oui)
    base_seed = seed or uuid.uuid4().hex
    for attempt in range(1000):
        digest = hashlib.md5(f"{base_seed}:{attempt}".encode()).hexdigest().upper()
        candidate = f"{oui_clean}{digest[:6]}"
        if candidate not in used_macs_clean:
            return _format_mac_colon_lower(candidate)
    raise RuntimeError("Unable to generate unique synthetic MAC address")


class OrchestratorServer:
    """Manages enabled protocol packs, cross-sim coupling, chaos engines, and persistence."""

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",
        port: int = 8099,
        network_mode: NetworkMode = "port_multiplex",
        bind_host: str = "0.0.0.0",
        enabled_packs: list[str] | tuple[str, ...] | None = None,
        persist_dir: str | None = None,
        snapshots_dir: str | None = None,
        manage_ping: bool | None = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.allocator = NetworkAllocator(mode=network_mode, bind_host=bind_host)
        self.persist_dir = Path(persist_dir) if persist_dir else None
        self.snapshots_dir = Path(snapshots_dir) if snapshots_dir else None
        self.ping_responder = PingResponderManager(
            enabled=(network_mode == "isolated_ipam") if manage_ping is None else bool(manage_ping)
        )
        self._packs: dict[str, BaseSimulatorPack] = {
            pid: cls() for pid, cls in PACK_REGISTRY.items()
        }
        self._initial_packs: list[str] = (
            [p.strip().lower() for p in enabled_packs if p.strip().lower() in PACK_REGISTRY]
            if enabled_packs is not None
            else list(DEFAULT_OPEN_PACKS)
        )
        self._server: asyncio.AbstractServer | None = None

        # Cross-simulator coupling state
        self._sync_lock = asyncio.Lock()
        self._in_reconcile = False
        self._pending_coupling: set[asyncio.Task[Any]] = set()
        self._event_log: collections.deque[dict[str, Any]] = collections.deque(maxlen=50)
        self._ap_switch_ports: dict[str, tuple[str | None, int]] = dict(_DEFAULT_AP_SWITCH_PORTS)
        self._switch_attachments: list[dict[str, Any]] = []
        self._switch_links: list[dict[str, Any]] = []
        self._port_dropped_clients: dict[tuple[str, int], set[str]] = {}

        # Attach event-bus callbacks to SNMP & UniFi packs
        snmp_pack = self._packs.get("snmp")
        if isinstance(snmp_pack, SnmpSimulatorPack):
            snmp_pack.set_port_change_callback(self._on_snmp_port_change_sync)
        unifi_pack = self._packs.get("unifi")
        if isinstance(unifi_pack, UniFiSimulatorPack):
            unifi_pack.set_state_change_callback(self._on_unifi_state_change_sync)

        # Auto-Roam scheduler (disabled by default)
        self.auto_roam_config: dict[str, Any] = {
            "enabled": False,
            "mode": "fixed",
            "interval_minutes": 60,
            "min_minutes": 15,
            "max_minutes": 90,
            "roaming_only": True,
            "clients_per_tick": 1,
        }
        self._auto_roam_last: dict[str, Any] | None = None
        self._auto_roam_next_at: float | None = None
        self._auto_roam_count: int = 0
        self._auto_roam_wakeup = asyncio.Event()
        self._auto_roam_task: asyncio.Task[None] | None = None

        # Auto-Outage scheduler (disabled by default)
        self.auto_outage_config: dict[str, Any] = {
            "enabled": False,
            "mode": "fixed",
            "interval_minutes": 60,
            "min_minutes": 15,
            "max_minutes": 90,
            "scope": "clients",
            "count": 1,
        }
        self._active_outages: list[dict[str, Any]] = []
        self._last_restored_outages: list[dict[str, Any]] = []
        self._outage_cycle_count: int = 0
        self._outage_next_at: float | None = None
        self._auto_outage_wakeup = asyncio.Event()
        self._auto_outage_task: asyncio.Task[None] | None = None

        # Telemetry Drift simulator (disabled by default)
        self.telemetry_sim_config: dict[str, Any] = {
            "enabled": False,
            "interval_seconds": 30,
        }
        self._telemetry_ticks: int = 0
        self._telemetry_wakeup = asyncio.Event()
        self._telemetry_task: asyncio.Task[None] | None = None

        # Port Error / Link-Flap Stress simulator (disabled by default)
        self.port_stress_config: dict[str, Any] = {
            "enabled": False,
            "device_id": "",
            "if_index": 3,
            "mode": "errors",
            "interval_seconds": 60,
            "error_burst": 25,
        }
        self._port_stress_ticks: int = 0
        self._port_stress_port_down: bool = False
        self._port_stress_target: tuple[str, int] | None = None
        self._port_stress_run_now: bool = False
        self._port_stress_wakeup = asyncio.Event()
        self._port_stress_task: asyncio.Task[None] | None = None

        self._load_engine_configs()

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------

    @property
    def _state_file(self) -> Path | None:
        return self.persist_dir / "orchestrator_state.json" if self.persist_dir else None

    def _engine_file(self, name: str) -> Path | None:
        return self.persist_dir / f"{name}.json" if self.persist_dir else None

    def _load_json_into(self, name: str, target: dict[str, Any]) -> None:
        path = self._engine_file(name)
        if path is None or not path.is_file():
            return
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                target.update({k: v for k, v in saved.items() if k in target})
        except Exception as err:
            _LOGGER.warning("Could not load %s: %s", path, err)

    def _save_json_file(self, name: str, data: dict[str, Any]) -> None:
        path = self._engine_file(name)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as err:
            _LOGGER.warning("Could not save %s: %s", path, err)

    def _load_topology_links(self) -> None:
        path = self._engine_file("topology_links")
        if path is None or not path.is_file():
            return
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(saved, dict):
                return
            ap_ports = saved.get("ap_switch_ports")
            if isinstance(ap_ports, dict):
                for ap_mac, binding in ap_ports.items():
                    if isinstance(binding, (list, tuple)) and len(binding) == 2:
                        sw_id = str(binding[0]) if binding[0] else None
                        self._ap_switch_ports[str(ap_mac).strip().lower()] = (sw_id, int(binding[1]))
            attachments = saved.get("switch_attachments")
            if isinstance(attachments, list):
                self._switch_attachments = [dict(a) for a in attachments if isinstance(a, dict)]
            links = saved.get("switch_links")
            if isinstance(links, list):
                self._switch_links = [dict(lk) for lk in links if isinstance(lk, dict)]
        except Exception as err:
            _LOGGER.warning("Could not load %s: %s", path, err)

    def _save_topology_links(self) -> None:
        self._save_json_file(
            "topology_links",
            {
                "ap_switch_ports": {
                    mac: [sw_id, int(port_idx)]
                    for mac, (sw_id, port_idx) in self._ap_switch_ports.items()
                },
                "switch_attachments": self._switch_attachments,
                "switch_links": self._switch_links,
            },
        )

    def _load_engine_configs(self) -> None:
        self._load_json_into("auto_roam", self.auto_roam_config)
        self._load_json_into("auto_outage", self.auto_outage_config)
        self._load_json_into("telemetry_sim", self.telemetry_sim_config)
        self._load_json_into("port_stress", self.port_stress_config)
        self._load_topology_links()

    def _save_state(self) -> None:
        path = self._state_file
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "network_mode": self.allocator.mode,
            "enabled_packs": [pid for pid, p in self._packs.items() if p.is_running],
            "devices": [
                {
                    "device_id": d["device_id"],
                    "pack_id": d["pack_id"],
                    "template_id": d["template_id"],
                    "name": d["name"],
                }
                for p in self._packs.values()
                for d in p.list_devices()
            ],
        }
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Start enabled packs, restore persisted devices, launch engines, and open HTTP API."""
        restore_devices: list[dict[str, Any]] = []
        packs_to_enable = list(self._initial_packs)
        state_file = self._state_file
        if state_file is not None and state_file.is_file():
            try:
                saved = json.loads(state_file.read_text(encoding="utf-8"))
                if isinstance(saved.get("devices"), list):
                    restore_devices = saved["devices"]
            except Exception as err:
                _LOGGER.warning("Could not read %s: %s", state_file, err)

        for pid in packs_to_enable:
            await self.enable_pack(pid, persist=False)

        for dev in restore_devices:
            pid = str(dev.get("pack_id") or "")
            if pid in self._packs and self._packs[pid].is_running:
                try:
                    await self._packs[pid].spawn_device(
                        str(dev["template_id"]),
                        str(dev.get("name") or ""),
                        {"device_id": dev.get("device_id")},
                    )
                except Exception as err:
                    _LOGGER.warning("Could not restore device %s: %s", dev.get("device_id"), err)

        self._auto_roam_task = asyncio.create_task(self._auto_roam_loop())
        self._auto_outage_task = asyncio.create_task(self._auto_outage_loop())
        self._telemetry_task = asyncio.create_task(self._telemetry_drift_loop())
        self._port_stress_task = asyncio.create_task(self._port_stress_loop())

        await self.reconcile_topology()

        self._server = await asyncio.start_server(self._handle_http, self.host, self.port)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])
        _LOGGER.info(
            "Orchestrator listening on %s:%d (mode=%s, enabled=%s, ping=%s)",
            self.host,
            self.port,
            self.allocator.mode,
            packs_to_enable,
            self.ping_responder.enabled,
        )

    async def stop(self) -> None:
        """Stop background tasks, coupling tasks, HTTP control plane, and packs."""
        tasks: list[asyncio.Task[Any]] = [
            t
            for t in (
                self._auto_roam_task,
                self._auto_outage_task,
                self._telemetry_task,
                self._port_stress_task,
                *list(self._pending_coupling),
            )
            if t is not None and not t.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._auto_roam_task = None
        self._auto_outage_task = None
        self._telemetry_task = None
        self._port_stress_task = None
        self._pending_coupling.clear()

        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None
        for pack in self._packs.values():
            if pack.is_running:
                await pack.stop()

    async def enable_pack(self, pack_id: str, *, persist: bool = True) -> dict[str, Any]:
        get_pack_class(pack_id)
        pack = self._packs[pack_id]
        if not pack.is_running:
            await pack.start(self.allocator, str(self.persist_dir) if self.persist_dir else None)
            if persist:
                self._save_state()
        return pack.get_status()

    async def disable_pack(self, pack_id: str) -> dict[str, Any]:
        get_pack_class(pack_id)
        pack = self._packs[pack_id]
        if pack.is_running:
            await pack.stop()
            self._save_state()
        return pack.get_status()

    # ------------------------------------------------------------------
    # Cross-simulator event bus & topology reconciliation
    # ------------------------------------------------------------------

    def _record_event(self, kind: str, details: dict[str, Any]) -> None:
        self._event_log.appendleft({"timestamp": int(time.time()), "kind": kind, **details})

    def _snmp_pack(self) -> SnmpSimulatorPack | None:
        pack = self._packs.get("snmp")
        return pack if isinstance(pack, SnmpSimulatorPack) else None

    def _unifi_pack(self) -> UniFiSimulatorPack | None:
        pack = self._packs.get("unifi")
        return pack if isinstance(pack, UniFiSimulatorPack) else None

    def _av_pack(self) -> AvMatrixSimulatorPack | None:
        pack = self._packs.get("av_matrix")
        return pack if isinstance(pack, AvMatrixSimulatorPack) else None

    def _get_snmp_switch_ids(self) -> list[str]:
        snmp = self._snmp_pack()
        if not snmp:
            return []
        return [
            d["device_id"]
            for d in snmp.list_devices()
            if d.get("template_id") != "network_gateway"
        ]

    def _get_snmp_gateway_ids(self) -> list[str]:
        snmp = self._snmp_pack()
        if not snmp:
            return []
        return [
            d["device_id"]
            for d in snmp.list_devices()
            if d.get("template_id") == "network_gateway"
        ]

    def _get_primary_snmp_switch_id(self) -> str | None:
        switches = self._get_snmp_switch_ids()
        if switches:
            return switches[0]
        snmp = self._snmp_pack()
        if snmp:
            all_devs = snmp.list_devices()
            if all_devs:
                return str(all_devs[0]["device_id"])
        return None

    def _resolve_ap_switch_port(
        self, ap_mac: str | None, aps_by_mac: dict[str, dict[str, Any]]
    ) -> tuple[str, int] | None:
        if not ap_mac:
            return None
        primary = self._get_primary_snmp_switch_id()
        cur = str(ap_mac).strip().lower()
        visited: set[str] = set()
        for _ in range(6):
            if not cur or cur in visited:
                break
            visited.add(cur)
            if cur in self._ap_switch_ports:
                sw_id, port_idx = self._ap_switch_ports[cur]
                resolved_sw = sw_id or primary
                if resolved_sw:
                    return resolved_sw, int(port_idx)
                return None
            ap_info = aps_by_mac.get(cur)
            if not ap_info:
                break
            uplink = ap_info.get("uplink") or {}
            if uplink.get("type") == "wireless" and uplink.get("uplink_mac"):
                cur = str(uplink["uplink_mac"]).strip().lower()
                continue
            break
        return None

    def _schedule_coupling(self, coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        task = loop.create_task(coro)
        self._pending_coupling.add(task)
        task.add_done_callback(self._pending_coupling.discard)

    async def flush_coupling(self) -> None:
        """Await all pending cross-simulator coupling tasks."""
        for _ in range(5):
            pending = [t for t in self._pending_coupling if not t.done()]
            if not pending:
                break
            await asyncio.gather(*pending, return_exceptions=True)

    def _on_snmp_port_change_sync(
        self, device_id: str, if_index: int, link_up: bool, poe_up: bool
    ) -> None:
        if self._in_reconcile:
            return
        self._schedule_coupling(
            self.handle_snmp_port_change(device_id, if_index, link_up, poe_up)
        )

    def _on_unifi_state_change_sync(self, action: str, payload: dict[str, Any]) -> None:
        if self._in_reconcile:
            return
        self._record_event("unifi_state_change", {"action": action, "mac": payload.get("mac", "")})
        self._schedule_coupling(self.reconcile_topology())

    async def handle_snmp_port_change(
        self, device_id: str, if_index: int, link_up: bool, poe_up: bool
    ) -> dict[str, Any]:
        """Cascade SNMP switch port/PoE changes into UniFi APs/clients, FDB/ARP, and ICMP."""
        effective_up = bool(link_up and poe_up)
        primary_sw = self._get_primary_snmp_switch_id()
        bound_ap_macs = [
            ap_mac
            for ap_mac, (sw_id, port_idx) in self._ap_switch_ports.items()
            if int(port_idx) == int(if_index)
            and (sw_id == device_id or (sw_id is None and device_id == primary_sw))
        ]
        bound_set = {m.lower() for m in bound_ap_macs}
        affected_clients: list[str] = []

        snmp = self._snmp_pack()
        unifi = self._unifi_pack()
        controllers = unifi.get_all_controllers() if unifi else {}

        if controllers:
            known_client_macs: set[str] = set()
            for ctrl in controllers.values():
                for c in ctrl.data.get("clients", []):
                    if c.get("mac"):
                        known_client_macs.add(str(c["mac"]).lower())
            mib = snmp.get_mib(device_id) if snmp else None
            port_key = (device_id, int(if_index))

            if not effective_up:
                if mib is not None:
                    attached_macs = {
                        str(a.get("mac") or "").lower()
                        for a in self._switch_attachments
                        if a.get("mac")
                    }
                    non_ap_macs = {
                        m.lower() for m in mib.get_port_macs(int(if_index)) if m.lower() not in bound_set
                    }
                    # Only track wired UniFi clients on this port (wireless clients drop via AP cascade)
                    wired_on_port: set[str] = set()
                    for ctrl in controllers.values():
                        for c in ctrl.data.get("clients", []):
                            cmac = str(c.get("mac") or "").lower()
                            if cmac in non_ap_macs and bool(c.get("is_wired")):
                                wired_on_port.add(cmac)
                    if wired_on_port:
                        self._port_dropped_clients[port_key] = wired_on_port
                        affected_clients.extend(sorted(wired_on_port))
                    # Purge any non-UniFi, non-persisted-attachment, non-bridge MACs
                    bridge_macs = {
                        str(m.endpoint.state.get("bridge_mac") or "").lower()
                        for m in (snmp.get_all_mibs().values() if snmp else ())
                    }
                    protected = known_client_macs | attached_macs | bridge_macs
                    for orphan in non_ap_macs - protected:
                        for m in (snmp.get_all_mibs().values() if snmp else ()):
                            m.remove_fdb_only(orphan)
            else:
                restored_clients = self._port_dropped_clients.pop(port_key, set())
                affected_clients.extend(sorted(restored_clients))

            for ctrl in controllers.values():
                for ap_mac in bound_ap_macs:
                    ctrl.apply_action(
                        "ap_state", {"mac": ap_mac, "online": effective_up}, notify=False
                    )
                for c_mac in affected_clients:
                    ctrl.apply_action(
                        "client_state", {"mac": c_mac, "online": effective_up}, notify=False
                    )

        self._record_event(
            "snmp_port_cascade",
            {
                "device_id": device_id,
                "if_index": int(if_index),
                "link_up": bool(link_up),
                "poe_up": bool(poe_up),
                "effective_up": effective_up,
                "affected_aps": sorted(bound_ap_macs),
                "affected_clients": affected_clients,
            },
        )
        recon = await self.reconcile_topology()
        return {
            "device_id": device_id,
            "if_index": int(if_index),
            "effective_up": effective_up,
            "affected_aps": sorted(bound_ap_macs),
            "affected_clients": affected_clients,
            "reconcile": recon,
        }

    def _is_switch_port_up(self, mib: Any, if_index: int) -> bool:
        if mib is None or not mib.endpoint.online:
            return False
        oper = mib.store.get((1, 3, 6, 1, 2, 1, 2, 2, 1, 8, int(if_index)))
        return oper is not None and int(oper[1]) == 1

    def _get_switch_port_name(self, mib: Any, if_index: int) -> str:
        pidx = int(if_index)
        val = mib.store.get((1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 1, pidx))
        if val is None:
            val = mib.store.get((1, 3, 6, 1, 2, 1, 2, 2, 1, 2, pidx))
        return str(val[1]) if val is not None else f"Port {pidx}"

    def _get_switch_sys_name(self, mib: Any) -> str:
        return str(mib.endpoint.state.get("sys_name") or mib.endpoint.name)

    def _get_switch_bridge_mac(self, mib: Any) -> str:
        mac = str(mib.endpoint.state.get("bridge_mac") or "").strip().lower()
        if mac:
            return mac
        raw = mib.store.get((1, 3, 6, 1, 2, 1, 17, 1, 1, 0))
        if raw and isinstance(raw[1], str) and len(raw[1]) == 12:
            return _format_mac_colon_lower(raw[1].upper())
        return ""

    def _normalize_mac_input(self, mac: str) -> str:
        clean = _normalize_mac_clean(mac)
        if len(clean) != 12:
            raise ValueError(f"Invalid MAC address: {mac}")
        return _format_mac_colon_lower(clean)

    async def attach_device(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Attach a virtual wired device to any SNMP switch port with auto IPAM/MAC."""
        snmp = self._snmp_pack()
        if not snmp:
            raise ValueError("SNMP pack is not running")
        switch_id = str(payload.get("switch_id") or self._get_primary_snmp_switch_id() or "").strip()
        if not switch_id or snmp.get_mib(switch_id) is None:
            raise ValueError(f"Unknown SNMP switch: {switch_id}")
        if_index = int(payload.get("if_index") or 1)
        if if_index < 1:
            raise ValueError("if_index must be >= 1")
        vlan = int(payload.get("vlan") or 10)
        name = str(payload.get("name") or "").strip() or f"Lab Device P{if_index}"

        raw_mac = str(payload.get("mac") or "").strip()
        raw_ip = str(payload.get("ip") or "").strip()
        preview = self.preview_ipam(
            {"pack_id": "unifi_client", "vlan": vlan, "is_guest": vlan == 20}
        )
        mac = self._normalize_mac_input(raw_mac) if raw_mac else str(preview["suggested_mac"]).lower()
        ip = raw_ip or str(preview["suggested_host"] or "")
        if not ip:
            raise ValueError("No IP available in pool; specify an IP explicitly")

        kind = str(payload.get("kind") or "wired").strip().lower()
        if kind not in ("wired", "ap"):
            kind = "wired"
        rec = {
            "id": str(payload.get("id") or f"att_{uuid.uuid4().hex[:8]}"),
            "name": name,
            "mac": mac,
            "ip": ip,
            "switch_id": switch_id,
            "if_index": if_index,
            "vlan": vlan,
            "kind": kind,
        }
        self._switch_attachments = [
            a for a in self._switch_attachments if str(a.get("mac") or "").lower() != mac
        ]
        self._switch_attachments.append(rec)

        if kind == "wired" and payload.get("add_to_unifi", False):
            unifi = self._unifi_pack()
            ctrl = unifi.get_controller_state() if unifi else None
            if ctrl is not None:
                ctrl.apply_action(
                    "add_client",
                    {
                        "name": name,
                        "hostname": re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-") or f"lab-dev-{if_index}",
                        "mac": mac,
                        "ip": ip,
                        "is_wired": True,
                        "sw_id": switch_id,
                        "sw_port": if_index,
                        "vlan": vlan,
                    },
                    notify=False,
                )

        self._save_topology_links()
        recon = await self.reconcile_topology()
        self._record_event(
            "topology_attach",
            {"name": name, "mac": mac, "ip": ip, "kind": kind, "switch_id": switch_id, "if_index": if_index},
        )
        return {"ok": True, "attachment": rec, "reconcile": recon}

    async def detach_device(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Detach a virtual wired device, standalone AP, or UniFi client from FDB/ARP/LLDP/ICMP."""
        target_id = str(payload.get("id") or "").strip()
        raw_mac = str(payload.get("mac") or "").strip()
        target_mac = self._normalize_mac_input(raw_mac) if raw_mac else ""

        matched_ip: str | None = None
        removed_atts: list[dict[str, Any]] = []
        remaining: list[dict[str, Any]] = []
        for att in self._switch_attachments:
            att_mac = str(att.get("mac") or "").lower()
            if (target_mac and att_mac == target_mac) or (target_id and att.get("id") == target_id):
                target_mac = att_mac or target_mac
                matched_ip = str(att.get("ip") or "") or matched_ip
                removed_atts.append(att)
                continue
            remaining.append(att)
        self._switch_attachments = remaining

        if not target_mac:
            raise ValueError("Provide mac or id to detach")

        unifi = self._unifi_pack()
        if unifi:
            for ctrl in unifi.get_all_controllers().values():
                for c in ctrl.data.get("clients", []):
                    if str(c.get("mac") or "").lower() == target_mac:
                        matched_ip = matched_ip or str(c.get("ip") or "")
                ctrl.apply_action("remove_client", {"mac": target_mac}, notify=False)

        snmp = self._snmp_pack()
        if snmp:
            for att in removed_atts:
                if att.get("kind") == "ap":
                    mib = snmp.get_mib(str(att.get("switch_id") or ""))
                    if mib is not None:
                        mib.remove_lldp_neighbor(int(att.get("if_index") or 1))
            for mib in snmp.get_all_mibs().values():
                mib.remove_arp_fdb(mac=target_mac, ip=matched_ip)

        self._save_topology_links()
        recon = await self.reconcile_topology()
        self._record_event("topology_detach", {"mac": target_mac})
        return {"ok": True, "mac": target_mac, "reconcile": recon}

    def _get_max_port_index(self, mib: Any) -> int:
        ports = mib.get_ports_summary(max_ports=256)
        if not ports:
            return 1
        return max(int(p["if_index"]) for p in ports)

    def _get_busy_ports(self, switch_id: str) -> set[int]:
        busy: set[int] = set()
        for lk in self._switch_links:
            if lk["device_a"] == switch_id:
                busy.add(int(lk["port_a"]))
            if lk["device_b"] == switch_id:
                busy.add(int(lk["port_b"]))
        primary_sw = self._get_primary_snmp_switch_id()
        for sw_id, port_idx in self._ap_switch_ports.values():
            if (sw_id or primary_sw) == switch_id:
                busy.add(int(port_idx))
        for att in self._switch_attachments:
            if att.get("switch_id") == switch_id:
                busy.add(int(att.get("if_index") or 1))
        return busy

    async def auto_wire_topology(self) -> dict[str, Any]:
        """Auto-link switches <-> gateway on uplink ports and bind wired UniFi APs."""
        snmp = self._snmp_pack()
        if not snmp:
            raise ValueError("SNMP pack is not running")
        sw_ids = self._get_snmp_switch_ids()
        gw_ids = self._get_snmp_gateway_ids()
        if not sw_ids:
            raise ValueError("No SNMP switches available to wire")

        primary_sw = sw_ids[0]
        primary_mib = snmp.get_mib(primary_sw)
        if primary_mib is None:
            raise ValueError("Primary SNMP switch MIB unavailable")
        next_uplink = self._get_max_port_index(primary_mib)
        uplink_ports_used: set[int] = set()

        created_links: list[dict[str, Any]] = []
        if gw_ids:
            gw_id = gw_ids[0]
            res = await self.link_switches(
                {
                    "device_a": primary_sw,
                    "port_a": next_uplink,
                    "device_b": gw_id,
                    "port_b": 1,
                }
            )
            created_links.append(res["link"])
            uplink_ports_used.add(next_uplink)
            next_uplink = max(1, next_uplink - 1)

        for sec_sw in sw_ids[1:]:
            sec_mib = snmp.get_mib(sec_sw)
            if sec_mib is None:
                continue
            sec_uplink = self._get_max_port_index(sec_mib)
            res = await self.link_switches(
                {
                    "device_a": primary_sw,
                    "port_a": next_uplink,
                    "device_b": sec_sw,
                    "port_b": sec_uplink,
                }
            )
            created_links.append(res["link"])
            uplink_ports_used.add(next_uplink)
            next_uplink = max(1, next_uplink - 1)

        # Ensure wired UniFi APs sit on open low-numbered ports on the primary switch
        unifi = self._unifi_pack()
        ap_port = 1
        if unifi:
            for ctrl in unifi.get_all_controllers().values():
                for ap in ctrl.get_devices():
                    ap_mac = str(ap.get("mac") or "").lower()
                    uplink = ap.get("uplink") or {}
                    if not ap_mac or uplink.get("type") == "wireless":
                        continue
                    while ap_port in uplink_ports_used:
                        ap_port += 1
                    self._ap_switch_ports[ap_mac] = (primary_sw, ap_port)
                    ap_port += 1

        self._save_topology_links()
        recon = await self.reconcile_topology()
        self._record_event(
            "topology_auto_wire",
            {"links": len(created_links), "primary_switch": primary_sw},
        )
        return {
            "ok": True,
            "links": created_links,
            "ap_bindings": {
                mac: {"switch_id": sw_id or primary_sw, "if_index": int(pidx)}
                for mac, (sw_id, pidx) in self._ap_switch_ports.items()
            },
            "reconcile": recon,
        }

    async def generate_random_wired_devices(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Populate random non-WiFi wired devices across SNMP switch ports (FDB/ARP/ICMP)."""
        snmp = self._snmp_pack()
        if not snmp:
            raise ValueError("SNMP pack is not running")
        sw_ids = self._get_snmp_switch_ids()
        if not sw_ids:
            raise ValueError("No SNMP switches available")

        target_sw = str(payload.get("switch_id") or "all").strip()
        if target_sw and target_sw.lower() != "all":
            if target_sw not in sw_ids:
                raise ValueError(f"Unknown SNMP switch: {target_sw}")
            targets = [target_sw]
        else:
            targets = list(sw_ids)

        count = max(1, min(24, int(payload.get("count") or 6)))
        vlan_mode = str(payload.get("vlan_mode") or "mixed").strip().lower()
        add_to_unifi = bool(payload.get("add_to_unifi", False))

        existing_names = {str(a.get("name") or "").lower() for a in self._switch_attachments}
        catalog = list(WIRED_DEVICE_CATALOG)
        random.shuffle(catalog)
        created: list[dict[str, Any]] = []

        for idx in range(count):
            sw_id = targets[idx % len(targets)]
            mib = snmp.get_mib(sw_id)
            if mib is None:
                continue
            ports = [int(p["if_index"]) for p in mib.get_ports_summary(max_ports=64)]
            if not ports:
                continue
            uplink_ports = {
                int(lk["port_a"]) if lk["device_a"] == sw_id else int(lk["port_b"])
                for lk in self._switch_links
                if lk["device_a"] == sw_id or lk["device_b"] == sw_id
            }
            busy = self._get_busy_ports(sw_id)
            free_ports = [p for p in ports if p not in busy]
            non_uplink = [p for p in ports if p not in uplink_ports]
            chosen_port = free_ports[0] if free_ports else (random.choice(non_uplink) if non_uplink else ports[0])

            base_name, default_vlan = catalog[idx % len(catalog)]
            name = base_name
            suffix = 2
            while name.lower() in existing_names:
                name = f"{base_name} #{suffix}"
                suffix += 1
            existing_names.add(name.lower())

            if vlan_mode == "10":
                vlan = 10
            elif vlan_mode == "20":
                vlan = 20
            else:
                vlan = default_vlan

            res = await self.attach_device(
                {
                    "switch_id": sw_id,
                    "if_index": chosen_port,
                    "name": name,
                    "vlan": vlan,
                    "kind": "wired",
                    "add_to_unifi": add_to_unifi,
                }
            )
            created.append(res["attachment"])

        return {
            "ok": True,
            "count": len(created),
            "created": created,
            "reconcile": await self.reconcile_topology(),
        }

    async def clear_wired_devices(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Remove persisted wired/standalone-AP switch attachments (all or by switch_id)."""
        target_sw = str(payload.get("switch_id") or "").strip()
        removed = 0
        to_remove: list[dict[str, Any]] = []
        kept: list[dict[str, Any]] = []
        for att in self._switch_attachments:
            if not target_sw or target_sw.lower() == "all" or att.get("switch_id") == target_sw:
                to_remove.append(att)
            else:
                kept.append(att)
        self._switch_attachments = kept
        snmp = self._snmp_pack()
        unifi = self._unifi_pack()
        for att in to_remove:
            removed += 1
            mac = str(att.get("mac") or "").lower()
            ip = str(att.get("ip") or "") or None
            if unifi and mac:
                for ctrl in unifi.get_all_controllers().values():
                    ctrl.apply_action("remove_client", {"mac": mac}, notify=False)
            if snmp:
                if att.get("kind") == "ap":
                    mib = snmp.get_mib(str(att.get("switch_id") or ""))
                    if mib is not None:
                        mib.remove_lldp_neighbor(int(att.get("if_index") or 1))
                for mib in snmp.get_all_mibs().values():
                    mib.remove_arp_fdb(mac=mac or None, ip=ip)
        self._save_topology_links()
        recon = await self.reconcile_topology()
        self._record_event("topology_clear_wired", {"removed": removed, "switch_id": target_sw or "all"})
        return {"ok": True, "removed": removed, "reconcile": recon}

    async def bind_ap_port(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Bind a UniFi AP MAC address to any SNMP switch and port index."""
        snmp = self._snmp_pack()
        if not snmp:
            raise ValueError("SNMP pack is not running")
        ap_mac = self._normalize_mac_input(str(payload.get("ap_mac") or ""))
        switch_id = str(payload.get("switch_id") or "").strip()
        if not switch_id or snmp.get_mib(switch_id) is None:
            raise ValueError(f"Unknown SNMP switch: {switch_id}")
        if_index = int(payload.get("if_index") or 1)
        if if_index < 1:
            raise ValueError("if_index must be >= 1")
        self._ap_switch_ports[ap_mac] = (switch_id, if_index)
        self._save_topology_links()
        recon = await self.reconcile_topology()
        self._record_event(
            "topology_bind_ap",
            {"ap_mac": ap_mac, "switch_id": switch_id, "if_index": if_index},
        )
        return {
            "ok": True,
            "ap_mac": ap_mac,
            "switch_id": switch_id,
            "if_index": if_index,
            "reconcile": recon,
        }

    async def link_switches(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a bidirectional LLDP + FDB uplink between two SNMP switches/gateways."""
        snmp = self._snmp_pack()
        if not snmp:
            raise ValueError("SNMP pack is not running")
        dev_a = str(payload.get("device_a") or "").strip()
        dev_b = str(payload.get("device_b") or "").strip()
        port_a = int(payload.get("port_a") or 1)
        port_b = int(payload.get("port_b") or 1)
        if not dev_a or not dev_b or dev_a == dev_b:
            raise ValueError("Select two distinct SNMP devices to link")
        if snmp.get_mib(dev_a) is None or snmp.get_mib(dev_b) is None:
            raise ValueError("Unknown SNMP device_id in link request")
        if port_a < 1 or port_b < 1:
            raise ValueError("Link ports must be >= 1")

        # Clean up any displaced links using either port
        kept: list[dict[str, Any]] = []
        for lk in self._switch_links:
            uses_a = (lk["device_a"] == dev_a and int(lk["port_a"]) == port_a) or (
                lk["device_b"] == dev_a and int(lk["port_b"]) == port_a
            )
            uses_b = (lk["device_a"] == dev_b and int(lk["port_a"]) == port_b) or (
                lk["device_b"] == dev_b and int(lk["port_b"]) == port_b
            )
            if uses_a or uses_b:
                ma = snmp.get_mib(lk["device_a"])
                mb = snmp.get_mib(lk["device_b"])
                if ma:
                    ma.remove_lldp_neighbor(int(lk["port_a"]))
                    if mb:
                        b_mac = self._get_switch_bridge_mac(mb)
                        if b_mac:
                            ma.remove_fdb_only(b_mac)
                if mb:
                    mb.remove_lldp_neighbor(int(lk["port_b"]))
                    if ma:
                        a_mac = self._get_switch_bridge_mac(ma)
                        if a_mac:
                            mb.remove_fdb_only(a_mac)
                continue
            kept.append(lk)

        link = {
            "id": str(payload.get("id") or f"lnk_{uuid.uuid4().hex[:8]}"),
            "device_a": dev_a,
            "port_a": port_a,
            "device_b": dev_b,
            "port_b": port_b,
        }
        kept.append(link)
        self._switch_links = kept
        self._save_topology_links()
        recon = await self.reconcile_topology()
        self._record_event("topology_link_switches", link)
        return {"ok": True, "link": link, "reconcile": recon}

    async def unlink_switches(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Remove a bidirectional LLDP + FDB uplink between two SNMP devices."""
        link_id = str(payload.get("id") or "").strip()
        dev_a = str(payload.get("device_a") or "").strip()
        port_a = int(payload["port_a"]) if payload.get("port_a") is not None else None
        snmp = self._snmp_pack()

        removed: list[dict[str, Any]] = []
        kept: list[dict[str, Any]] = []
        for lk in self._switch_links:
            match_id = bool(link_id and lk.get("id") == link_id)
            match_port = bool(
                dev_a
                and port_a is not None
                and (
                    (lk["device_a"] == dev_a and int(lk["port_a"]) == port_a)
                    or (lk["device_b"] == dev_a and int(lk["port_b"]) == port_a)
                )
            )
            if match_id or match_port:
                removed.append(lk)
                if snmp:
                    ma = snmp.get_mib(lk["device_a"])
                    mb = snmp.get_mib(lk["device_b"])
                    if ma:
                        ma.remove_lldp_neighbor(int(lk["port_a"]))
                        if mb:
                            b_mac = self._get_switch_bridge_mac(mb)
                            if b_mac:
                                ma.remove_fdb_only(b_mac)
                    if mb:
                        mb.remove_lldp_neighbor(int(lk["port_b"]))
                        if ma:
                            a_mac = self._get_switch_bridge_mac(ma)
                            if a_mac:
                                mb.remove_fdb_only(a_mac)
                continue
            kept.append(lk)

        self._switch_links = kept
        self._save_topology_links()
        recon = await self.reconcile_topology()
        self._record_event("topology_unlink_switches", {"removed_count": len(removed)})
        return {"ok": True, "removed": removed, "reconcile": recon}

    def get_topology_summary(self) -> dict[str, Any]:
        """Return resolved topology metadata for the Studio UI."""
        snmp = self._snmp_pack()
        unifi = self._unifi_pack()
        all_mibs = snmp.get_all_mibs() if snmp else {}
        primary_sw = self._get_primary_snmp_switch_id()

        mac_dir: dict[str, dict[str, Any]] = {}
        for mib in all_mibs.values():
            bmac = self._get_switch_bridge_mac(mib)
            if bmac:
                mac_dir[bmac] = {
                    "name": self._get_switch_sys_name(mib),
                    "ip": mib.endpoint.host,
                    "kind": "switch",
                    "detachable": False,
                }

        controllers = unifi.get_all_controllers() if unifi else {}
        for ctrl in controllers.values():
            for ap in ctrl.get_devices():
                ap_mac = str(ap.get("mac") or "").lower()
                if ap_mac:
                    mac_dir[ap_mac] = {
                        "name": str(ap.get("name") or ap_mac),
                        "ip": str(ap.get("ip") or ""),
                        "kind": "ap",
                        "detachable": False,
                    }
            for cli in ctrl.get_all_users():
                c_mac = str(cli.get("mac") or "").lower()
                if c_mac:
                    mac_dir[c_mac] = {
                        "name": str(cli.get("name") or cli.get("hostname") or c_mac),
                        "ip": str(cli.get("ip") or ""),
                        "kind": "wired" if cli.get("is_wired") else "wireless",
                        "detachable": True,
                    }

        attachments_out: list[dict[str, Any]] = []
        for att in self._switch_attachments:
            sw_id = str(att.get("switch_id") or "")
            pidx = int(att.get("if_index") or 1)
            mib = all_mibs.get(sw_id)
            is_on = self._is_switch_port_up(mib, pidx) if mib else False
            mac_l = str(att.get("mac") or "").lower()
            attachments_out.append({**att, "online": is_on})
            if mac_l:
                mac_dir[mac_l] = {
                    "name": str(att.get("name") or mac_l),
                    "ip": str(att.get("ip") or ""),
                    "kind": str(att.get("kind") or "wired"),
                    "detachable": True,
                }

        ap_bindings = {
            mac: {"switch_id": sw_id or primary_sw or "", "if_index": int(port_idx)}
            for mac, (sw_id, port_idx) in self._ap_switch_ports.items()
        }

        links_out: list[dict[str, Any]] = []
        for lk in self._switch_links:
            ma = all_mibs.get(lk["device_a"])
            mb = all_mibs.get(lk["device_b"])
            links_out.append(
                {
                    **lk,
                    "device_a_name": self._get_switch_sys_name(ma) if ma else lk["device_a"],
                    "device_b_name": self._get_switch_sys_name(mb) if mb else lk["device_b"],
                    "port_a_name": self._get_switch_port_name(ma, lk["port_a"]) if ma else f"P{lk['port_a']}",
                    "port_b_name": self._get_switch_port_name(mb, lk["port_b"]) if mb else f"P{lk['port_b']}",
                }
            )

        return {
            "attachments": attachments_out,
            "ap_bindings": ap_bindings,
            "switch_links": links_out,
            "mac_directory": mac_dir,
        }

    async def reconcile_topology(self) -> dict[str, Any]:
        """Reconcile UniFi AP/client state, switch attachments, and LLDP links into SNMP/ICMP."""
        async with self._sync_lock:
            self._in_reconcile = True
            try:
                snmp = self._snmp_pack()
                unifi = self._unifi_pack()
                all_mibs = snmp.get_all_mibs() if snmp else {}
                gw_ids = self._get_snmp_gateway_ids()
                sw_ids = self._get_snmp_switch_ids()
                arp_target_ids = gw_ids if gw_ids else sw_ids[:1]
                controllers = unifi.get_all_controllers() if unifi else {}

                if not all_mibs and not controllers:
                    return {
                        "ok": True,
                        "online_aps": 0,
                        "offline_aps": 0,
                        "online_clients": 0,
                        "offline_clients": 0,
                        "ping": self.ping_responder.get_status(),
                    }

                # Populate gateway ARP table with online SNMP switch management IP <-> bridge MAC
                for sid in sw_ids:
                    sw_mib = all_mibs.get(sid)
                    if sw_mib is None or not sw_mib.endpoint.online:
                        continue
                    bmac = self._get_switch_bridge_mac(sw_mib)
                    sw_ip = str(sw_mib.endpoint.host or "")
                    if bmac and sw_ip and sw_ip not in ("0.0.0.0", "127.0.0.1"):
                        for gid in gw_ids:
                            if gid in all_mibs:
                                all_mibs[gid].inject_arp_only(bmac, sw_ip, if_index=1)

                down_port_macs: set[str] = set()
                for mib in all_mibs.values():
                    down_port_macs.update(mib.get_down_port_macs())

                aps_by_mac: dict[str, dict[str, Any]] = {}
                all_aps: list[dict[str, Any]] = []
                all_clients: list[dict[str, Any]] = []
                for ctrl in controllers.values():
                    for dev in ctrl.get_devices():
                        mac = str(dev.get("mac") or "").lower()
                        if mac:
                            aps_by_mac[mac] = dev
                            all_aps.append(dev)
                    for cli in ctrl.get_all_users():
                        if cli.get("mac"):
                            all_clients.append(cli)

                online_ips: set[str] = set()
                online_aps = 0
                offline_aps = 0
                online_clients = 0
                offline_clients = 0
                seen_client_macs: set[str] = set()
                att_by_mac = {
                    str(a.get("mac") or "").lower(): a
                    for a in self._switch_attachments
                    if a.get("mac")
                }

                for ap in all_aps:
                    ap_mac = str(ap.get("mac") or "").lower()
                    ap_ip = str(ap.get("ip") or "")
                    ap_name = str(ap.get("name") or ap_mac)
                    ap_model = str(ap.get("model") or "WLAN AP")
                    is_on = int(ap.get("state", 0)) == 1
                    # Clear stale LLDP entries for this AP across all switches before updating
                    for mib in all_mibs.values():
                        for l_port, nb in list(mib.get_lldp_neighbors().items()):
                            if str(nb.get("chassis_mac") or "").lower() == ap_mac:
                                mib.remove_lldp_neighbor(l_port)
                    if is_on:
                        online_aps += 1
                        if ap_ip:
                            online_ips.add(ap_ip)
                        for gid in arp_target_ids:
                            if gid in all_mibs and ap_ip:
                                all_mibs[gid].inject_arp_only(ap_mac, ap_ip, if_index=1)
                        resolved = self._resolve_ap_switch_port(ap_mac, aps_by_mac)
                        if resolved:
                            sw_id, port_idx = resolved
                            for sid in sw_ids:
                                if sid in all_mibs:
                                    all_mibs[sid].remove_fdb_only(ap_mac)
                            if sw_id in all_mibs:
                                all_mibs[sw_id].inject_fdb_only(ap_mac, port_idx, vlan=10)
                                uplink = ap.get("uplink") or {}
                                if uplink.get("type") != "wireless" and self._is_switch_port_up(
                                    all_mibs[sw_id], port_idx
                                ):
                                    all_mibs[sw_id].set_lldp_neighbor(
                                        port_idx,
                                        ap_name,
                                        ap_mac,
                                        "eth0",
                                        ap_model,
                                        sys_cap_hex="3000",
                                    )
                    else:
                        offline_aps += 1
                        for mib in all_mibs.values():
                            mib.remove_arp_fdb(mac=ap_mac, ip=ap_ip or None)

                for cli in all_clients:
                    c_mac = str(cli.get("mac") or "").lower()
                    seen_client_macs.add(c_mac)
                    c_ip = str(cli.get("ip") or "")
                    is_wired = bool(cli.get("is_wired", False))
                    vlan = int(cli.get("vlan") or 10)
                    resolved: tuple[str, int] | None
                    if is_wired and cli.get("sw_port") is not None:
                        target_sw = str(cli.get("sw_id") or "")
                        if target_sw not in all_mibs:
                            target_sw = self._get_primary_snmp_switch_id() or ""
                        resolved = (target_sw, int(cli["sw_port"])) if target_sw else None
                    elif c_mac in att_by_mac:
                        att = att_by_mac[c_mac]
                        resolved = (str(att["switch_id"]), int(att["if_index"]))
                    else:
                        resolved = self._resolve_ap_switch_port(cli.get("ap_mac"), aps_by_mac)

                    port_up = True
                    if (is_wired or c_mac in att_by_mac) and resolved:
                        target_mib = all_mibs.get(resolved[0])
                        port_up = self._is_switch_port_up(target_mib, resolved[1])

                    is_on = (
                        bool(cli.get("online", True))
                        and port_up
                        and not (is_wired and c_mac not in att_by_mac and c_mac in down_port_macs)
                    )
                    if is_on:
                        online_clients += 1
                        if c_ip:
                            online_ips.add(c_ip)
                        for gid in arp_target_ids:
                            if gid in all_mibs and c_ip:
                                all_mibs[gid].inject_arp_only(c_mac, c_ip, if_index=1)
                        if resolved:
                            sw_id, port_idx = resolved
                            for sid in sw_ids:
                                if sid in all_mibs:
                                    all_mibs[sid].remove_fdb_only(c_mac)
                            if sw_id in all_mibs:
                                all_mibs[sw_id].inject_fdb_only(c_mac, port_idx, vlan=vlan)
                    else:
                        offline_clients += 1
                        for mib in all_mibs.values():
                            mib.remove_arp_fdb(mac=c_mac, ip=c_ip or None)

                # Reconcile standalone persisted switch attachments not already in UniFi clients
                for att in self._switch_attachments:
                    c_mac = str(att.get("mac") or "").lower()
                    if not c_mac or c_mac in seen_client_macs:
                        continue
                    c_ip = str(att.get("ip") or "")
                    sw_id = str(att.get("switch_id") or "")
                    pidx = int(att.get("if_index") or 1)
                    vlan = int(att.get("vlan") or 10)
                    att_kind = str(att.get("kind") or "wired")
                    target_mib = all_mibs.get(sw_id)
                    if self._is_switch_port_up(target_mib, pidx):
                        if att_kind == "ap":
                            online_aps += 1
                        else:
                            online_clients += 1
                        if c_ip:
                            online_ips.add(c_ip)
                        for sid in sw_ids:
                            if sid in all_mibs:
                                all_mibs[sid].remove_fdb_only(c_mac)
                        if target_mib is not None:
                            target_mib.inject_fdb_only(c_mac, pidx, vlan=vlan)
                            if att_kind == "ap":
                                target_mib.set_lldp_neighbor(
                                    pidx,
                                    str(att.get("name") or c_mac),
                                    c_mac,
                                    "eth0",
                                    "Lab AP",
                                    sys_cap_hex="3000",
                                )
                        for gid in arp_target_ids:
                            if gid in all_mibs and c_ip:
                                all_mibs[gid].inject_arp_only(c_mac, c_ip, if_index=1)
                    else:
                        if att_kind == "ap":
                            offline_aps += 1
                            if target_mib is not None:
                                target_mib.remove_lldp_neighbor(pidx)
                        else:
                            offline_clients += 1
                        for mib in all_mibs.values():
                            mib.remove_arp_fdb(mac=c_mac, ip=c_ip or None)

                # Reconcile bidirectional switch-to-switch / gateway LLDP + FDB links
                for lk in self._switch_links:
                    ma = all_mibs.get(lk["device_a"])
                    mb = all_mibs.get(lk["device_b"])
                    if ma is None or mb is None:
                        continue
                    pa, pb = int(lk["port_a"]), int(lk["port_b"])
                    mac_a = self._get_switch_bridge_mac(ma)
                    mac_b = self._get_switch_bridge_mac(mb)
                    if self._is_switch_port_up(ma, pa) and self._is_switch_port_up(mb, pb):
                        name_a = self._get_switch_sys_name(ma)
                        name_b = self._get_switch_sys_name(mb)
                        pname_a = self._get_switch_port_name(ma, pa)
                        pname_b = self._get_switch_port_name(mb, pb)
                        cap_a = "2800" if ma.endpoint.template_id == "network_gateway" else "2000"
                        cap_b = "2800" if mb.endpoint.template_id == "network_gateway" else "2000"
                        if mac_b:
                            ma.set_lldp_neighbor(pa, name_b, mac_b, pname_b, pname_b, sys_cap_hex=cap_b)
                            ma.inject_fdb_only(mac_b, pa, vlan=10)
                        if mac_a:
                            mb.set_lldp_neighbor(pb, name_a, mac_a, pname_a, pname_a, sys_cap_hex=cap_a)
                            mb.inject_fdb_only(mac_a, pb, vlan=10)
                    else:
                        ma.remove_lldp_neighbor(pa)
                        mb.remove_lldp_neighbor(pb)
                        if mac_b:
                            ma.remove_fdb_only(mac_b)
                        if mac_a:
                            mb.remove_fdb_only(mac_a)

                ping_res = self.ping_responder.reconcile(online_ips)
                return {
                    "ok": True,
                    "online_aps": online_aps,
                    "offline_aps": offline_aps,
                    "online_clients": online_clients,
                    "offline_clients": offline_clients,
                    "ping": ping_res,
                }
            finally:
                self._in_reconcile = False

    # ------------------------------------------------------------------
    # Background Chaos Engine 1: Auto-Roam
    # ------------------------------------------------------------------

    def get_auto_roam_status(self) -> dict[str, Any]:
        return {
            **self.auto_roam_config,
            "roam_count": self._auto_roam_count,
            "last_roam": self._auto_roam_last,
            "next_roam_at": int(self._auto_roam_next_at) if self._auto_roam_next_at else None,
        }

    def update_auto_roam_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "enabled" in payload:
            self.auto_roam_config["enabled"] = bool(payload["enabled"])
        if "mode" in payload and str(payload["mode"]) in ("fixed", "random"):
            self.auto_roam_config["mode"] = str(payload["mode"])
        for key in ("interval_minutes", "min_minutes", "max_minutes"):
            if key in payload:
                self.auto_roam_config[key] = max(1, min(1440, int(payload[key])))
        if self.auto_roam_config["max_minutes"] < self.auto_roam_config["min_minutes"]:
            self.auto_roam_config["max_minutes"] = self.auto_roam_config["min_minutes"]
        if "roaming_only" in payload:
            self.auto_roam_config["roaming_only"] = bool(payload["roaming_only"])
        if "clients_per_tick" in payload:
            self.auto_roam_config["clients_per_tick"] = max(1, min(5, int(payload["clients_per_tick"])))
        self._save_json_file("auto_roam", self.auto_roam_config)
        self._auto_roam_wakeup.set()
        return self.get_auto_roam_status()

    def _compute_delay_seconds(self, cfg: dict[str, Any]) -> float:
        if cfg.get("mode") == "random":
            lo = int(cfg.get("min_minutes", 15)) * 60
            hi = int(cfg.get("max_minutes", 90)) * 60
            return float(random.randint(lo, max(lo, hi)))
        return float(int(cfg.get("interval_minutes", 60)) * 60)

    async def trigger_auto_roam(self, count: int | None = None) -> dict[str, Any]:
        unifi = self._unifi_pack()
        ctrl = unifi.get_controller_state() if unifi else None
        if ctrl is None:
            return {"roamed": [], "reason": "No UniFi controller running", "status": self.get_auto_roam_status()}

        aps = [d for d in ctrl.get_devices() if int(d.get("state", 0)) == 1 and d.get("mac")]
        if len(aps) < 2:
            return {"roamed": [], "reason": "Need at least 2 online APs to roam", "status": self.get_auto_roam_status()}

        ap_names = {str(ap["mac"]).lower(): ap.get("name") or ap["mac"] for ap in aps}
        wireless = [
            c for c in ctrl.get_all_users() if c.get("online", True) and not c.get("is_wired", False) and c.get("mac")
        ]
        if not wireless:
            return {
                "roamed": [],
                "reason": "No online wireless clients available",
                "status": self.get_auto_roam_status(),
            }

        if self.auto_roam_config.get("roaming_only", True):
            filtered = [
                c
                for c in wireless
                if any(
                    kw in f"{c.get('name', '')} {c.get('hostname', '')}".lower()
                    for kw in ROAMING_DEVICE_KEYWORDS
                )
            ]
            candidates = filtered or wireless
        else:
            candidates = wireless

        num = max(1, min(5, int(count or self.auto_roam_config.get("clients_per_tick", 1))))
        chosen = random.sample(candidates, min(num, len(candidates)))
        roamed: list[dict[str, Any]] = []
        for client in chosen:
            cur_ap = str(client.get("ap_mac") or "").lower()
            other_aps = [ap for ap in aps if str(ap["mac"]).lower() != cur_ap]
            if not other_aps:
                continue
            target_ap = random.choice(other_aps)
            target_ap_mac = str(target_ap["mac"]).lower()
            essid = str(client.get("essid") or "LabWiFi")
            ctrl.apply_action(
                "roam",
                {"mac": client["mac"], "ap_mac": target_ap_mac, "essid": essid},
                notify=False,
            )
            evt = {
                "timestamp": int(time.time()),
                "client_name": client.get("name") or client.get("hostname") or client["mac"],
                "mac": client["mac"],
                "ip": client.get("ip", ""),
                "from_ap_mac": cur_ap,
                "from_ap_name": ap_names.get(cur_ap, cur_ap),
                "to_ap_mac": target_ap_mac,
                "to_ap_name": ap_names.get(target_ap_mac, target_ap_mac),
                "essid": essid,
            }
            roamed.append(evt)
            self._auto_roam_last = evt
            self._auto_roam_count += 1
            self._record_event("auto_roam", evt)

        await self.reconcile_topology()
        return {"roamed": roamed, "status": self.get_auto_roam_status()}

    async def _auto_roam_loop(self) -> None:
        while True:
            try:
                self._auto_roam_wakeup.clear()
                if not self.auto_roam_config.get("enabled", False):
                    self._auto_roam_next_at = None
                    await self._auto_roam_wakeup.wait()
                    continue
                delay = self._compute_delay_seconds(self.auto_roam_config)
                self._auto_roam_next_at = time.time() + delay
                try:
                    await asyncio.wait_for(self._auto_roam_wakeup.wait(), timeout=delay)
                    continue
                except (TimeoutError, asyncio.TimeoutError):  # noqa: UP041
                    pass
                if self.auto_roam_config.get("enabled", False):
                    await self.trigger_auto_roam()
            except asyncio.CancelledError:
                raise
            except Exception as err:
                _LOGGER.warning("Auto-roam loop error: %s", err)
                await asyncio.sleep(10.0)

    # ------------------------------------------------------------------
    # Background Chaos Engine 2: Auto-Outage
    # ------------------------------------------------------------------

    def get_auto_outage_status(self) -> dict[str, Any]:
        return {
            **self.auto_outage_config,
            "active_outages": list(self._active_outages),
            "last_restored": list(self._last_restored_outages),
            "cycle_count": self._outage_cycle_count,
            "next_outage_at": int(self._outage_next_at) if self._outage_next_at else None,
        }

    async def update_auto_outage_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        was_enabled = bool(self.auto_outage_config.get("enabled", False))
        if "enabled" in payload:
            self.auto_outage_config["enabled"] = bool(payload["enabled"])
        if "mode" in payload and str(payload["mode"]) in ("fixed", "random"):
            self.auto_outage_config["mode"] = str(payload["mode"])
        if "scope" in payload and str(payload["scope"]) in ("clients", "aps", "switch_ports", "all"):
            self.auto_outage_config["scope"] = str(payload["scope"])
        for key in ("interval_minutes", "min_minutes", "max_minutes"):
            if key in payload:
                self.auto_outage_config[key] = max(1, min(1440, int(payload[key])))
        if self.auto_outage_config["max_minutes"] < self.auto_outage_config["min_minutes"]:
            self.auto_outage_config["max_minutes"] = self.auto_outage_config["min_minutes"]
        if "count" in payload:
            self.auto_outage_config["count"] = max(1, min(5, int(payload["count"])))
        self._save_json_file("auto_outage", self.auto_outage_config)
        if was_enabled and not self.auto_outage_config["enabled"] and self._active_outages:
            await self._restore_active_outages()
        self._auto_outage_wakeup.set()
        return self.get_auto_outage_status()

    async def _restore_active_outages(self) -> list[dict[str, Any]]:
        restored: list[dict[str, Any]] = []
        unifi = self._unifi_pack()
        ctrl = unifi.get_controller_state() if unifi else None
        snmp = self._snmp_pack()
        for item in list(self._active_outages):
            try:
                kind = item.get("kind")
                if kind == "unifi_client" and ctrl is not None:
                    ctrl.apply_action("client_state", {"mac": item["mac"], "online": True}, notify=False)
                elif kind == "unifi_ap" and ctrl is not None:
                    ctrl.apply_action("ap_state", {"mac": item["mac"], "online": True}, notify=False)
                elif kind == "switch_port" and snmp is not None:
                    await snmp.update_device(
                        item["device_id"],
                        {"port": {"if_index": int(item["if_index"]), "oper_up": True}},
                    )
                restored.append(item)
            except Exception as err:
                _LOGGER.warning("Failed to restore outaged target %s: %s", item, err)
        self._active_outages.clear()
        if restored:
            self._last_restored_outages = restored
            await self.flush_coupling()
            await self.reconcile_topology()
        return restored

    async def trigger_auto_outage(self, count: int | None = None) -> dict[str, Any]:
        restored = await self._restore_active_outages()
        scope = str(self.auto_outage_config.get("scope", "clients"))
        num = max(1, min(5, int(count or self.auto_outage_config.get("count", 1))))
        candidates: list[dict[str, Any]] = []

        unifi = self._unifi_pack()
        ctrl = unifi.get_controller_state() if unifi else None
        if ctrl is not None and scope in ("clients", "aps", "all"):
            if scope in ("clients", "all"):
                for cl in ctrl.get_all_users():
                    if cl.get("online", True) and cl.get("mac"):
                        candidates.append(
                            {
                                "kind": "unifi_client",
                                "mac": cl["mac"],
                                "ip": cl.get("ip", ""),
                                "label": cl.get("name") or cl.get("hostname") or cl["mac"],
                            }
                        )
            if scope in ("aps", "all"):
                for ap in ctrl.get_devices():
                    if int(ap.get("state", 0)) == 1 and ap.get("mac"):
                        candidates.append(
                            {
                                "kind": "unifi_ap",
                                "mac": ap["mac"],
                                "ip": ap.get("ip", ""),
                                "label": ap.get("name") or ap["mac"],
                            }
                        )

        snmp = self._snmp_pack()
        if snmp is not None and scope in ("switch_ports", "all"):
            sw_id = self._get_primary_snmp_switch_id()
            mib = snmp.get_mib(sw_id) if sw_id else None
            if sw_id and mib is not None:
                for p in mib.get_ports_summary():
                    if p.get("oper_up") and int(p["if_index"]) >= 3:
                        p_label = p.get("name") or f"Port {p['if_index']}"
                        candidates.append(
                            {
                                "kind": "switch_port",
                                "device_id": sw_id,
                                "if_index": int(p["if_index"]),
                                "label": f"{sw_id} {p_label}",
                            }
                        )

        prev_keys = {(r.get("kind"), r.get("mac") or r.get("if_index")) for r in restored}
        fresh = [c for c in candidates if (c.get("kind"), c.get("mac") or c.get("if_index")) not in prev_keys]
        pool = fresh or candidates
        chosen = random.sample(pool, min(num, len(pool))) if pool else []
        taken_down: list[dict[str, Any]] = []
        for item in chosen:
            try:
                if item["kind"] == "unifi_client" and ctrl is not None:
                    ctrl.apply_action("client_state", {"mac": item["mac"], "online": False}, notify=False)
                elif item["kind"] == "unifi_ap" and ctrl is not None:
                    ctrl.apply_action("ap_state", {"mac": item["mac"], "online": False}, notify=False)
                elif item["kind"] == "switch_port" and snmp is not None:
                    await snmp.update_device(
                        item["device_id"],
                        {"port": {"if_index": int(item["if_index"]), "oper_up": False}},
                    )
                item["offline_since"] = int(time.time())
                taken_down.append(item)
            except Exception as err:
                _LOGGER.warning("Auto-outage failed for %s: %s", item, err)

        self._active_outages = taken_down
        self._outage_cycle_count += 1
        await self.flush_coupling()
        await self.reconcile_topology()
        self._record_event("auto_outage", {"outaged": len(taken_down), "restored": len(restored)})
        return {"restored": restored, "outaged": taken_down, "status": self.get_auto_outage_status()}

    async def _auto_outage_loop(self) -> None:
        while True:
            try:
                self._auto_outage_wakeup.clear()
                if not self.auto_outage_config.get("enabled", False):
                    self._outage_next_at = None
                    await self._auto_outage_wakeup.wait()
                    continue
                delay = self._compute_delay_seconds(self.auto_outage_config)
                self._outage_next_at = time.time() + delay
                try:
                    await asyncio.wait_for(self._auto_outage_wakeup.wait(), timeout=delay)
                    continue
                except (TimeoutError, asyncio.TimeoutError):  # noqa: UP041
                    pass
                if self.auto_outage_config.get("enabled", False):
                    await self.trigger_auto_outage()
            except asyncio.CancelledError:
                raise
            except Exception as err:
                _LOGGER.warning("Auto-outage loop error: %s", err)
                await asyncio.sleep(10.0)

    # ------------------------------------------------------------------
    # Background Chaos Engine 3: Telemetry Drift
    # ------------------------------------------------------------------

    def get_telemetry_sim_status(self) -> dict[str, Any]:
        return {**self.telemetry_sim_config, "ticks": self._telemetry_ticks}

    def update_telemetry_sim_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "enabled" in payload:
            self.telemetry_sim_config["enabled"] = bool(payload["enabled"])
        if "interval_seconds" in payload:
            self.telemetry_sim_config["interval_seconds"] = max(5, min(600, int(payload["interval_seconds"])))
        self._save_json_file("telemetry_sim", self.telemetry_sim_config)
        self._telemetry_wakeup.set()
        return self.get_telemetry_sim_status()

    async def trigger_telemetry_tick(self) -> dict[str, Any]:
        snmp = self._snmp_pack()
        updated: list[dict[str, Any]] = []
        if snmp is not None:
            for dev in snmp.list_devices():
                cpu = round(random.uniform(15.0, 55.0), 1)
                temp = random.randint(36, 56)
                await snmp.update_device(dev["device_id"], {"cpu_pct": cpu, "temp_c": temp})
                updated.append({"device_id": dev["device_id"], "cpu_pct": cpu, "temp_c": temp})
        self._telemetry_ticks += 1
        self._record_event("telemetry_drift", {"updated": len(updated)})
        return {"updated": updated, "status": self.get_telemetry_sim_status()}

    async def _telemetry_drift_loop(self) -> None:
        while True:
            try:
                self._telemetry_wakeup.clear()
                if not self.telemetry_sim_config.get("enabled", False):
                    await self._telemetry_wakeup.wait()
                    continue
                interval = float(self.telemetry_sim_config.get("interval_seconds", 30))
                try:
                    await asyncio.wait_for(self._telemetry_wakeup.wait(), timeout=interval)
                    continue
                except (TimeoutError, asyncio.TimeoutError):  # noqa: UP041
                    pass
                if self.telemetry_sim_config.get("enabled", False):
                    await self.trigger_telemetry_tick()
            except asyncio.CancelledError:
                raise
            except Exception as err:
                _LOGGER.debug("Telemetry drift tick error: %s", err)
                await asyncio.sleep(10.0)

    # ------------------------------------------------------------------
    # Background Chaos Engine 4: Port Error / Link-Flap Stress
    # ------------------------------------------------------------------

    def get_port_stress_status(self) -> dict[str, Any]:
        return {
            **self.port_stress_config,
            "device_id": self.port_stress_config.get("device_id") or self._get_primary_snmp_switch_id() or "",
            "ticks": self._port_stress_ticks,
            "port_currently_down": self._port_stress_port_down,
        }

    async def _restore_stressed_port_if_down(self) -> None:
        if self._port_stress_port_down and self._port_stress_target:
            t_dev, t_idx = self._port_stress_target
            self._port_stress_port_down = False
            self._port_stress_target = None
            snmp = self._snmp_pack()
            if snmp is not None:
                with contextlib.suppress(Exception):
                    await snmp.update_device(t_dev, {"port": {"if_index": t_idx, "oper_up": True}})
                    await self.flush_coupling()

    async def update_port_stress_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        was_enabled = bool(self.port_stress_config.get("enabled", False))
        prev_target = (
            str(self.port_stress_config.get("device_id") or ""),
            int(self.port_stress_config.get("if_index", 3)),
        )
        if "enabled" in payload:
            self.port_stress_config["enabled"] = bool(payload["enabled"])
        if "device_id" in payload:
            self.port_stress_config["device_id"] = str(payload["device_id"] or "")
        if "if_index" in payload:
            self.port_stress_config["if_index"] = max(1, min(256, int(payload["if_index"])))
        if "mode" in payload and str(payload["mode"]) in ("errors", "flap", "both"):
            self.port_stress_config["mode"] = str(payload["mode"])
        if "interval_seconds" in payload:
            self.port_stress_config["interval_seconds"] = max(10, min(3600, int(payload["interval_seconds"])))
        if "error_burst" in payload:
            self.port_stress_config["error_burst"] = max(1, min(5000, int(payload["error_burst"])))
        self._save_json_file("port_stress", self.port_stress_config)

        new_target = (
            str(self.port_stress_config.get("device_id") or ""),
            int(self.port_stress_config.get("if_index", 3)),
        )
        if not self.port_stress_config["enabled"] or new_target != prev_target:
            await self._restore_stressed_port_if_down()
        if not was_enabled and self.port_stress_config["enabled"]:
            self._port_stress_run_now = True
        self._port_stress_wakeup.set()
        return self.get_port_stress_status()

    async def trigger_port_stress_tick(self, down_window: float | None = None) -> dict[str, Any]:
        snmp = self._snmp_pack()
        dev_id = str(self.port_stress_config.get("device_id") or self._get_primary_snmp_switch_id() or "")
        if not snmp or not dev_id or dev_id not in snmp.get_all_mibs():
            return {"ok": False, "reason": "No target SNMP switch available", "status": self.get_port_stress_status()}
        if_idx = int(self.port_stress_config.get("if_index", 3))
        mode = str(self.port_stress_config.get("mode", "errors"))
        interval = float(self.port_stress_config.get("interval_seconds", 60))

        if mode in ("errors", "both"):
            await snmp.update_device(
                dev_id,
                {"port": {"if_index": if_idx, "inject_errors": int(self.port_stress_config.get("error_burst", 25))}},
            )
        if mode in ("flap", "both"):
            self._port_stress_target = (dev_id, if_idx)
            self._port_stress_port_down = True
            await snmp.update_device(dev_id, {"port": {"if_index": if_idx, "oper_up": False}})
            await self.flush_coupling()
            wait_s = (
                max(0.01, float(down_window))
                if down_window is not None
                else min(35.0, max(15.0, interval * 0.5))
            )
            self._port_stress_wakeup.clear()
            try:
                await asyncio.wait_for(self._port_stress_wakeup.wait(), timeout=wait_s)
            except (TimeoutError, asyncio.TimeoutError):  # noqa: UP041
                pass
            await self._restore_stressed_port_if_down()
        self._port_stress_ticks += 1
        self._record_event("port_stress", {"device_id": dev_id, "if_index": if_idx, "mode": mode})
        return {
            "ok": True,
            "device_id": dev_id,
            "if_index": if_idx,
            "mode": mode,
            "status": self.get_port_stress_status(),
        }

    async def _port_stress_loop(self) -> None:
        while True:
            try:
                self._port_stress_wakeup.clear()
                if not self.port_stress_config.get("enabled", False):
                    await self._restore_stressed_port_if_down()
                    await self._port_stress_wakeup.wait()
                    continue
                if self._port_stress_run_now:
                    self._port_stress_run_now = False
                    await self.trigger_port_stress_tick()
                    continue
                interval = float(self.port_stress_config.get("interval_seconds", 60))
                try:
                    await asyncio.wait_for(self._port_stress_wakeup.wait(), timeout=interval)
                    continue
                except (TimeoutError, asyncio.TimeoutError):  # noqa: UP041
                    pass
                if self.port_stress_config.get("enabled", False):
                    await self.trigger_port_stress_tick()
            except asyncio.CancelledError:
                await self._restore_stressed_port_if_down()
                raise
            except Exception as err:
                _LOGGER.debug("Port stress tick error: %s", err)
                await asyncio.sleep(10.0)

    # ------------------------------------------------------------------
    # IPAM preview & 1-click scenarios
    # ------------------------------------------------------------------

    def _collect_used_ips_and_macs(self) -> tuple[set[str], set[str]]:
        used_ips: set[str] = set()
        used_macs: set[str] = set()
        for alloc in self.allocator.list_allocations():
            if alloc.get("host"):
                used_ips.add(str(alloc["host"]))
        unifi = self._unifi_pack()
        if unifi is not None:
            for ctrl in unifi.get_all_controllers().values():
                for ap in ctrl.data.get("devices", []):
                    if ap.get("ip"):
                        used_ips.add(str(ap["ip"]))
                    if ap.get("mac"):
                        used_macs.add(_normalize_mac_clean(str(ap["mac"])))
                for cli in ctrl.data.get("clients", []):
                    if cli.get("ip"):
                        used_ips.add(str(cli["ip"]))
                    if cli.get("mac"):
                        used_macs.add(_normalize_mac_clean(str(cli["mac"])))
        for att in self._switch_attachments:
            if att.get("ip"):
                used_ips.add(str(att["ip"]))
            if att.get("mac"):
                used_macs.add(_normalize_mac_clean(str(att["mac"])))
        return used_ips, used_macs

    def preview_ipam(self, payload: dict[str, Any]) -> dict[str, Any]:
        pack_id = str(payload.get("pack_id") or "snmp").strip().lower()
        template_id = str(payload.get("template_id") or "")
        vlan = int(payload.get("vlan", 10))
        is_guest = bool(payload.get("is_guest", vlan == 20))
        used_ips, used_macs = self._collect_used_ips_and_macs()
        mac_addr = _allocate_synthetic_mac(pack_id, used_macs)

        if pack_id in ("unifi_ap", "unifi_client"):
            prefix = "10.250.2" if (pack_id == "unifi_client" and is_guest) else "10.250.1"
            suggested_ip = next(
                (f"{prefix}.{host_n}" for host_n in range(20, 241) if f"{prefix}.{host_n}" not in used_ips),
                None,
            )
            return {
                "network_mode": self.allocator.mode,
                "pack_id": pack_id,
                "template_id": template_id,
                "suggested_host": suggested_ip,
                "suggested_port": None,
                "suggested_mac": mac_addr,
                "subnet": f"{prefix}.0/24",
                "allocated_count": len(used_ips),
            }

        pack_cls = get_pack_class(pack_id)
        tx = "udp" if pack_id in ("snmp", "mdns_ssdp") else "tcp"
        if pack_id == "av_matrix" and template_id in pack_cls.templates:
            tx = str(pack_cls.templates[template_id].get("protocol", "udp"))
        nxt = self.allocator.preview_next(pack_id, transport=tx)
        return {
            "network_mode": nxt["network_mode"],
            "pack_id": pack_id,
            "template_id": template_id,
            "suggested_host": nxt["host"],
            "suggested_port": nxt["port"],
            "suggested_mac": mac_addr,
            "subnet": nxt["subnet"],
            "allocated_count": len(used_ips),
        }

    async def run_scenario(self, scenario_id: str) -> dict[str, Any]:
        sc_id = str(scenario_id or "").strip().lower()
        snmp = self._snmp_pack()
        unifi = self._unifi_pack()
        av = self._av_pack()
        primary_sw = self._get_primary_snmp_switch_id()

        if sc_id == "poe_cut_main_ap":
            if not snmp or not primary_sw:
                raise ValueError("No SNMP switch running for PoE cut scenario")
            await snmp.update_device(primary_sw, {"port": {"if_index": 1, "poe_enabled": False}})
            await self.flush_coupling()
            recon = await self.reconcile_topology()
            self._record_event("scenario", {"scenario_id": sc_id, "switch_id": primary_sw})
            return {"scenario": sc_id, "switch_id": primary_sw, "reconcile": recon}

        if sc_id == "restore_main_ap":
            if not snmp or not primary_sw:
                raise ValueError("No SNMP switch running for PoE restore scenario")
            await snmp.update_device(
                primary_sw,
                {"port": {"if_index": 1, "admin_up": True, "oper_up": True, "poe_enabled": True}},
            )
            await self.flush_coupling()
            recon = await self.reconcile_topology()
            self._record_event("scenario", {"scenario_id": sc_id, "switch_id": primary_sw})
            return {"scenario": sc_id, "switch_id": primary_sw, "reconcile": recon}

        if sc_id == "wan_gateway_outage":
            if not snmp:
                raise ValueError("SNMP pack is not running")
            gw_ids = self._get_snmp_gateway_ids()
            target_id = gw_ids[0] if gw_ids else primary_sw
            if not target_id:
                raise ValueError("No SNMP gateway or switch running")
            ep = await snmp.update_device(target_id, {"online": False})
            self.ping_responder.set_endpoint_icmp_drop(ep.host, True)
            self._record_event("scenario", {"scenario_id": sc_id, "device_id": target_id})
            return {"scenario": sc_id, "device_id": target_id, "online": False}

        if sc_id == "high_switch_thermal_load":
            if not snmp or not primary_sw:
                raise ValueError("No SNMP switch running for thermal spike scenario")
            ep = await snmp.update_device(primary_sw, {"cpu_pct": 94.5, "temp_c": 82})
            self._record_event("scenario", {"scenario_id": sc_id, "device_id": primary_sw})
            return {
                "scenario": sc_id,
                "device_id": primary_sw,
                "cpu_pct": ep.state["cpu_pct"],
                "temp_c": ep.state["temp_c"],
            }

        if sc_id in ("av_party_mode", "av_all_zones_off"):
            if not av or not av.list_devices():
                raise ValueError("No AV Matrix devices running")
            zones_updated = 0
            for dev in av.list_devices():
                zcount = int(dev.get("state", {}).get("zone_count", 8))
                zones_patch = {
                    str(ch): (
                        {"power": "on", "source": 1, "volume_pct": 40, "muted": False}
                        if sc_id == "av_party_mode"
                        else {"power": "off", "muted": False}
                    )
                    for ch in range(1, zcount + 1)
                }
                await av.update_device(dev["device_id"], {"zones": zones_patch})
                zones_updated += zcount
            self._record_event("scenario", {"scenario_id": sc_id, "zones_updated": zones_updated})
            return {"scenario": sc_id, "zones_updated": zones_updated}

        if sc_id == "reset_all":
            await self._restore_active_outages()
            await self._restore_stressed_port_if_down()
            if snmp:
                for dev in snmp.list_devices():
                    ep = await snmp.update_device(dev["device_id"], {"reset": True})
                    self.ping_responder.set_endpoint_icmp_drop(ep.host, False)
            if unifi:
                for dev in unifi.list_devices():
                    await unifi.update_device(dev["device_id"], {"reset": True})
            if av:
                for dev in av.list_devices():
                    await av.update_device(dev["device_id"], {"reset": True})
            self._port_dropped_clients.clear()
            await self.flush_coupling()
            recon = await self.reconcile_topology()
            self._record_event("scenario", {"scenario_id": sc_id})
            return {"scenario": "reset_all", "reset": True, "reconcile": recon}

        raise ValueError(f"Unknown scenario_id: {scenario_id}")

    # ------------------------------------------------------------------
    # State aggregation & HTTP API
    # ------------------------------------------------------------------

    def get_packs_list(self) -> list[dict[str, Any]]:
        return [p.get_status() for p in self._packs.values()]

    def get_state(self) -> dict[str, Any]:
        devices: list[dict[str, Any]] = []
        for pack in self._packs.values():
            devices.extend(pack.list_devices())
        used_ips, _ = self._collect_used_ips_and_macs()
        next_previews: dict[str, Any] = {}
        for pid in ("snmp", "unifi_ap", "unifi_client", "mqtt", "http_rest", "modbus", "av_matrix"):
            with contextlib.suppress(Exception):
                next_previews[pid] = self.preview_ipam({"pack_id": pid})["suggested_host"]
        return {
            "status": "ok",
            "network_mode": self.allocator.mode,
            "packs": self.get_packs_list(),
            "devices": devices,
            "allocations": self.allocator.list_allocations(),
            "scenarios": LAB_SCENARIOS,
            "auto_roam": self.get_auto_roam_status(),
            "auto_outage": self.get_auto_outage_status(),
            "telemetry_sim": self.get_telemetry_sim_status(),
            "port_stress": self.get_port_stress_status(),
            "ping_responder": self.ping_responder.get_status(),
            "topology": self.get_topology_summary(),
            "ipam": {
                "allocated_count": len(used_ips),
                "next_available_ips": next_previews,
            },
            "recent_events": list(self._event_log)[:20],
        }

    def _find_device_pack(self, device_id: str) -> BaseSimulatorPack | None:
        for pack in self._packs.values():
            for dev in pack.list_devices():
                if dev["device_id"] == device_id:
                    return pack
        return None

    async def _handle_http(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            req = await asyncio.wait_for(_read_http_request(reader), timeout=10)
            if req is None:
                return
            method, path, _headers, body = req
            parts = [urllib.parse.unquote(p) for p in path.strip("/").split("/") if p]
            payload = json.loads(body.decode("utf-8")) if body else {}

            if method == "GET" and parts == ["api", "health"]:
                _send_json_response(
                    writer, 200, {"status": "ok", "network_mode": self.allocator.mode}
                )
            elif method == "GET" and parts == ["api", "packs"]:
                _send_json_response(writer, 200, {"packs": self.get_packs_list()})
            elif method == "GET" and parts == ["api", "state"]:
                _send_json_response(writer, 200, self.get_state())
            elif method == "GET" and parts == ["api", "ping"]:
                _send_json_response(writer, 200, self.ping_responder.get_status())
            elif method == "POST" and parts == ["api", "ipam", "preview"]:
                _send_json_response(writer, 200, self.preview_ipam(payload))
            elif method == "POST" and parts == ["api", "scenarios", "run"]:
                sc_id = str(payload.get("scenario_id") or "")
                _send_json_response(writer, 200, await self.run_scenario(sc_id))
            elif method == "POST" and parts == ["api", "reconcile"]:
                _send_json_response(writer, 200, await self.reconcile_topology())
            elif method == "POST" and parts == ["api", "topology", "attach"]:
                _send_json_response(writer, 200, await self.attach_device(payload))
            elif method == "POST" and parts == ["api", "topology", "detach"]:
                _send_json_response(writer, 200, await self.detach_device(payload))
            elif method == "POST" and parts == ["api", "topology", "bind-ap"]:
                _send_json_response(writer, 200, await self.bind_ap_port(payload))
            elif method == "POST" and parts == ["api", "topology", "link-switches"]:
                _send_json_response(writer, 200, await self.link_switches(payload))
            elif method == "POST" and parts == ["api", "topology", "unlink-switches"]:
                _send_json_response(writer, 200, await self.unlink_switches(payload))
            elif method == "POST" and parts == ["api", "topology", "auto-wire"]:
                _send_json_response(writer, 200, await self.auto_wire_topology())
            elif method == "POST" and parts == ["api", "topology", "generate-wired"]:
                _send_json_response(writer, 200, await self.generate_random_wired_devices(payload))
            elif method == "POST" and parts == ["api", "topology", "clear-wired"]:
                _send_json_response(writer, 200, await self.clear_wired_devices(payload))
            elif method == "GET" and parts == ["api", "auto-roam"]:
                _send_json_response(writer, 200, self.get_auto_roam_status())
            elif method == "POST" and parts == ["api", "auto-roam"]:
                _send_json_response(writer, 200, self.update_auto_roam_config(payload))
            elif method == "POST" and parts == ["api", "auto-roam", "trigger"]:
                _send_json_response(writer, 200, await self.trigger_auto_roam(payload.get("count")))
            elif method == "GET" and parts == ["api", "auto-outage"]:
                _send_json_response(writer, 200, self.get_auto_outage_status())
            elif method == "POST" and parts == ["api", "auto-outage"]:
                _send_json_response(writer, 200, await self.update_auto_outage_config(payload))
            elif method == "POST" and parts == ["api", "auto-outage", "trigger"]:
                _send_json_response(writer, 200, await self.trigger_auto_outage(payload.get("count")))
            elif method == "GET" and parts == ["api", "telemetry-sim"]:
                _send_json_response(writer, 200, self.get_telemetry_sim_status())
            elif method == "POST" and parts == ["api", "telemetry-sim"]:
                _send_json_response(writer, 200, self.update_telemetry_sim_config(payload))
            elif method == "POST" and parts == ["api", "telemetry-sim", "trigger"]:
                _send_json_response(writer, 200, await self.trigger_telemetry_tick())
            elif method == "GET" and parts == ["api", "port-stress"]:
                _send_json_response(writer, 200, self.get_port_stress_status())
            elif method == "POST" and parts == ["api", "port-stress"]:
                _send_json_response(writer, 200, await self.update_port_stress_config(payload))
            elif method == "POST" and parts == ["api", "port-stress", "trigger"]:
                _send_json_response(
                    writer, 200, await self.trigger_port_stress_tick(payload.get("down_window"))
                )
            elif (
                method == "POST"
                and len(parts) == 4
                and parts[:2] == ["api", "packs"]
                and parts[3] in ("enable", "disable")
            ):
                pack_id, action = parts[2], parts[3]
                res = (
                    await self.enable_pack(pack_id)
                    if action == "enable"
                    else await self.disable_pack(pack_id)
                )
                _send_json_response(writer, 200, res)
            elif method == "POST" and parts == ["api", "devices"]:
                pack_id = str(payload.get("pack_id") or "")
                template_id = str(payload.get("template_id") or "")
                name = str(payload.get("name") or "")
                cfg = payload.get("config") if isinstance(payload.get("config"), dict) else None
                get_pack_class(pack_id)
                pack = self._packs[pack_id]
                if not pack.is_running:
                    _send_json_response(
                        writer, 409, {"error": f"Pack '{pack_id}' is disabled"}, reason="Conflict"
                    )
                else:
                    ep = await pack.spawn_device(template_id, name, cfg)
                    self._save_state()
                    await self.flush_coupling()
                    if pack_id in ("snmp", "unifi"):
                        await self.reconcile_topology()
                    _send_json_response(writer, 201, ep.to_dict(), reason="Created")
            elif method == "PATCH" and len(parts) == 3 and parts[:2] == ["api", "devices"]:
                dev_id = parts[2]
                pack = self._find_device_pack(dev_id)
                if pack is None:
                    _send_json_response(
                        writer, 404, {"error": f"Unknown device: {dev_id}"}, reason="Not Found"
                    )
                else:
                    ep = await pack.update_device(dev_id, payload)
                    if "online" in payload:
                        self.ping_responder.set_endpoint_icmp_drop(ep.host, not ep.online)
                    await self.flush_coupling()
                    _send_json_response(writer, 200, ep.to_dict())
            elif method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "devices"]:
                dev_id = parts[2]
                pack = self._find_device_pack(dev_id)
                if pack is None:
                    _send_json_response(
                        writer, 404, {"error": f"Unknown device: {dev_id}"}, reason="Not Found"
                    )
                else:
                    removed = await pack.remove_device(dev_id)
                    self._save_state()
                    await self.flush_coupling()
                    if pack.pack_id in ("snmp", "unifi"):
                        await self.reconcile_topology()
                    _send_json_response(writer, 200, {"deleted": dev_id, "removed": removed})
            elif method == "POST" and len(parts) == 3 and parts[:2] == ["api", "snapshots"]:
                pack_id = parts[2]
                get_pack_class(pack_id)
                pack = self._packs[pack_id]
                if not pack.is_running:
                    await self.enable_pack(pack_id)
                loaded = await pack.load_snapshot(payload)
                self._save_state()
                await self.flush_coupling()
                if pack_id in ("snmp", "unifi"):
                    await self.reconcile_topology()
                _send_json_response(writer, 200, {"pack_id": pack_id, "loaded_items": loaded})
            else:
                _send_json_response(writer, 404, {"error": "not_found"}, reason="Not Found")
            await writer.drain()
        except KeyError as err:
            _send_json_response(writer, 404, {"error": str(err)}, reason="Not Found")
            with contextlib.suppress(Exception):
                await writer.drain()
        except ValueError as err:
            _send_json_response(writer, 400, {"error": str(err)}, reason="Bad Request")
            with contextlib.suppress(Exception):
                await writer.drain()
        except Exception as err:
            _LOGGER.exception("Orchestrator request failed: %s", err)
            with contextlib.suppress(Exception):
                _send_json_response(
                    writer, 500, {"error": "internal_error"}, reason="Internal Server Error"
                )
                await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


async def _amain(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="HA Simulator Lab Protocol Orchestrator")
    parser.add_argument("--host", default=os.environ.get("SIM_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SIM_PORT", "8099")))
    parser.add_argument(
        "--network-mode",
        choices=("isolated_ipam", "port_multiplex"),
        default=os.environ.get("SIM_NETWORK_MODE", "port_multiplex"),
    )
    parser.add_argument("--bind-host", default=os.environ.get("SIM_BIND_HOST", "0.0.0.0"))
    parser.add_argument(
        "--packs",
        default=os.environ.get("SIM_PACKS", ",".join(DEFAULT_OPEN_PACKS)),
        help="Comma-separated list of simulator packs to enable at startup",
    )
    parser.add_argument("--persist-dir", default=os.environ.get("SIM_PERSIST_DIR", "/state"))
    parser.add_argument("--snapshots-dir", default=os.environ.get("SIM_SNAPSHOTS_DIR", "/snapshots"))
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    packs = [p.strip() for p in args.packs.split(",") if p.strip()]
    server = OrchestratorServer(
        host=args.host,
        port=args.port,
        network_mode=args.network_mode,
        bind_host=args.bind_host,
        enabled_packs=packs,
        persist_dir=args.persist_dir,
        snapshots_dir=args.snapshots_dir,
    )
    await server.start()
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)
    try:
        await stop_event.wait()
    finally:
        await server.stop()


if __name__ == "__main__":
    asyncio.run(_amain())
