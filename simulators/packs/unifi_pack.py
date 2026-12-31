"""Opt-in vendor simulator pack: full HA-compatible UniFi Network Controller.

Provides both HTTP and self-signed HTTPS/TLS listeners, UniFi OS
``/proxy/network/...`` and Classic ``/api/...`` routes, RFC 6455 WebSocket
event streaming (``/wss/s/{site}/events``), live timestamp refreshes,
``stamgr``/``devmgr`` commands, wireless mesh parent->child offline cascading,
and dynamic AP/client roaming (100% synthetic defaults, zero personal data).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import copy
import datetime
import hashlib
import ipaddress
import json
import logging
import os
import shutil
import ssl
import struct
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from simulators.base import BaseSimulatorPack, NetworkAllocator, SimulatedEndpoint

_LOGGER = logging.getLogger(__name__)
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_SITE_ID = "000000000000000000000001"


def ensure_self_signed_cert(cert_path: str, key_path: str, bind_ip: str = "127.0.0.1") -> bool:
    """Generate a generic self-signed TLS cert & key if missing."""
    if os.path.isfile(cert_path) and os.path.isfile(key_path):
        return True
    os.makedirs(os.path.dirname(os.path.abspath(cert_path)), exist_ok=True)
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "HA Simulator Lab"),
                x509.NameAttribute(NameOID.COMMON_NAME, "sim-unifi.lab.local"),
            ]
        )
        sans: list[x509.GeneralName] = [
            x509.DNSName("sim-unifi.lab.local"),
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
        ]
        try:
            ip_obj = ipaddress.IPv4Address(bind_ip)
            if ip_obj not in (ipaddress.IPv4Address("0.0.0.0"), ipaddress.IPv4Address("127.0.0.1")):
                sans.append(x509.IPAddress(ip_obj))
        except ValueError:
            pass

        now = datetime.datetime.now(datetime.UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .sign(key, hashes.SHA256())
        )
        Path(key_path).write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        Path(cert_path).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return True
    except Exception:
        openssl = shutil.which("openssl")
        if not openssl:
            return False
        proc = subprocess.run(
            [
                openssl,
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                key_path,
                "-out",
                cert_path,
                "-days",
                "365",
                "-subj",
                "/CN=sim-unifi.lab.local/O=HA Simulator Lab",
            ],
            check=False,
            capture_output=True,
        )
        return proc.returncode == 0


def _default_unifi_data() -> dict[str, Any]:
    now = int(time.time())
    return {
        "sysinfo": [
            {
                "hostname": "sim-unifi-controller",
                "name": "Lab UniFi Controller",
                "version": "9.0.0-sim",
                "uptime": 86400,
                "timezone": "UTC",
            }
        ],
        "networks": [
            {
                "_id": "net_lan",
                "name": "Lab LAN",
                "purpose": "corporate",
                "ip_subnet": "10.250.1.1/24",
                "vlan": 10,
                "vlan_enabled": True,
            },
            {
                "_id": "net_iot",
                "name": "Lab IoT",
                "purpose": "corporate",
                "ip_subnet": "10.250.2.1/24",
                "vlan": 20,
                "vlan_enabled": True,
            },
        ],
        "wlans": [
            {
                "_id": "wlan_main",
                "name": "LabWiFi",
                "site_id": _SITE_ID,
                "enabled": True,
                "security": "wpapsk",
                "wpa_mode": "wpa2",
                "wpa_enc": "ccmp",
                "is_guest": False,
                "hide_ssid": False,
            },
            {
                "_id": "wlan_guest",
                "name": "LabWiFi-Guest",
                "site_id": _SITE_ID,
                "enabled": True,
                "security": "wpapsk",
                "wpa_mode": "wpa2",
                "wpa_enc": "ccmp",
                "is_guest": True,
                "hide_ssid": False,
            },
        ],
        "devices": [
            {
                "_id": "ap_main",
                "device_id": "ap_main",
                "site_id": _SITE_ID,
                "mac": "02:00:00:00:01:01",
                "name": "Lab AP Main",
                "model": "U6PRO",
                "type": "uap",
                "version": "6.6.77.15402",
                "board_rev": 12,
                "ip": "10.250.1.10",
                "state": 1,
                "adopted": True,
                "last_seen": now,
                "uptime": 86400,
                "uplink": {"type": "wire", "up": True},
                "vap_table": [{"wlanconf_id": "wlan_main", "essid": "LabWiFi", "is_guest": False}],
            },
            {
                "_id": "ap_upstairs",
                "device_id": "ap_upstairs",
                "site_id": _SITE_ID,
                "mac": "02:00:00:00:01:02",
                "name": "Lab AP Upstairs",
                "model": "U6LITE",
                "type": "uap",
                "version": "6.6.77.15402",
                "board_rev": 12,
                "ip": "10.250.1.11",
                "state": 1,
                "adopted": True,
                "last_seen": now,
                "uptime": 86400,
                "uplink": {"type": "wire", "up": True},
                "vap_table": [{"wlanconf_id": "wlan_main", "essid": "LabWiFi", "is_guest": False}],
            },
            {
                "_id": "ap_garage",
                "device_id": "ap_garage",
                "site_id": _SITE_ID,
                "mac": "02:00:00:00:01:03",
                "name": "Lab AP Garage",
                "model": "U6MESH",
                "type": "uap",
                "version": "6.6.77.15402",
                "board_rev": 12,
                "ip": "10.250.1.12",
                "state": 1,
                "adopted": True,
                "last_seen": now,
                "uptime": 86400,
                "uplink": {"type": "wireless", "uplink_mac": "02:00:00:00:01:01", "up": True},
                "vap_table": [{"wlanconf_id": "wlan_main", "essid": "LabWiFi", "is_guest": False}],
            },
        ],
        "clients": [
            {
                "mac": "02:00:00:00:02:01",
                "hostname": "lab-laptop-1",
                "name": "Lab Laptop",
                "ip": "10.250.1.50",
                "ap_mac": "02:00:00:00:01:01",
                "essid": "LabWiFi",
                "is_wired": False,
                "signal": -52,
                "vlan": 10,
            },
            {
                "mac": "02:00:00:00:02:02",
                "hostname": "lab-phone-1",
                "name": "Lab Phone",
                "ip": "10.250.1.51",
                "ap_mac": "02:00:00:00:01:01",
                "essid": "LabWiFi",
                "is_wired": False,
                "signal": -57,
                "vlan": 10,
            },
            {
                "mac": "02:00:00:00:02:03",
                "hostname": "lab-tablet-1",
                "name": "Lab Tablet",
                "ip": "10.250.1.52",
                "ap_mac": "02:00:00:00:01:02",
                "essid": "LabWiFi",
                "is_wired": False,
                "signal": -59,
                "vlan": 10,
            },
            {
                "mac": "02:00:00:00:02:04",
                "hostname": "lab-door-lock-1",
                "name": "Lab Door Lock",
                "ip": "10.250.2.53",
                "ap_mac": "02:00:00:00:01:02",
                "essid": "LabWiFi",
                "is_wired": False,
                "signal": -63,
                "vlan": 20,
            },
            {
                "mac": "02:00:00:00:02:05",
                "hostname": "lab-robovac-1",
                "name": "Lab Vacuum",
                "ip": "10.250.2.54",
                "ap_mac": "02:00:00:00:01:03",
                "essid": "LabWiFi",
                "is_wired": False,
                "signal": -65,
                "vlan": 20,
            },
            {
                "mac": "02:00:00:00:02:06",
                "hostname": "lab-streamer-1",
                "name": "Lab Streamer",
                "ip": "10.250.1.55",
                "ap_mac": "02:00:00:00:01:03",
                "essid": "LabWiFi",
                "is_wired": False,
                "signal": -55,
                "vlan": 10,
            },
        ],
    }


class _UniFiControllerState:
    def __init__(
        self,
        endpoint: SimulatedEndpoint,
        data: dict[str, Any],
        *,
        on_state_change: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.data = data
        self.on_state_change = on_state_change
        self.boot_time = time.time()
        self.site_id = _SITE_ID
        self.offline_aps: set[str] = set()
        self.offline_clients: set[str] = set()
        self.blocked_macs: set[str] = set()
        self.disabled_wlans: set[str] = set()
        self.poe_overrides: dict[str, dict[int, str]] = {}
        self.ws_queues: set[asyncio.Queue[str]] = set()
        self.sync_state()

    def get_effective_offline_aps(self) -> set[str]:
        """Compute offline APs including wireless mesh children whose parent is offline."""
        offline = {m.lower() for m in self.offline_aps}
        changed = True
        while changed:
            changed = False
            for dev in self.data.get("devices", []):
                mac = str(dev.get("mac") or "").lower()
                if not mac or mac in offline:
                    continue
                uplink = dev.get("uplink") or {}
                parent = str(uplink.get("uplink_mac") or "").lower()
                if uplink.get("type") == "wireless" and parent and parent in offline:
                    offline.add(mac)
                    changed = True
        return offline

    def get_sysinfo(self) -> list[dict[str, Any]]:
        uptime = int(time.time() - self.boot_time) + 86400
        raw_list = self.data.get("sysinfo") or [{}]
        out: list[dict[str, Any]] = []
        for raw in raw_list:
            info = copy.deepcopy(raw) if isinstance(raw, dict) else {}
            info.setdefault("anonymous_controller_id", "00000000-0000-0000-0000-000000000001")
            info.setdefault("hostname", "sim-unifi-controller")
            info.setdefault("name", "Lab UniFi Controller")
            info.setdefault("version", "9.0.0-sim")
            info.setdefault("previous_version", "8.6.9-sim")
            info.setdefault("ubnt_device_type", "UDMPRO")
            info.setdefault("ip_addrs", [self.endpoint.host])
            info.setdefault("is_cloud_console", False)
            info.setdefault("update_available", False)
            info["uptime"] = int(info.get("uptime", uptime)) if info.get("uptime") is not None else uptime
            info.setdefault("timezone", "UTC")
            out.append(info)
        return out

    def get_devices(self) -> list[dict[str, Any]]:
        now = int(time.time())
        uptime = int(time.time() - self.boot_time) + 86400
        offline = self.get_effective_offline_aps()
        sta_counts: dict[str, int] = {}
        for sta in self.get_active_clients():
            ap_mac = str(sta.get("ap_mac") or "").lower()
            if ap_mac:
                sta_counts[ap_mac] = sta_counts.get(ap_mac, 0) + 1
        out: list[dict[str, Any]] = []
        for raw in self.data.get("devices", []):
            dev = copy.deepcopy(raw)
            mac = str(dev.get("mac") or "").lower()
            is_online = mac not in offline
            dev_id = str(dev.get("_id") or dev.get("device_id") or f"ap_{mac.replace(':', '')}")
            version = str(dev.get("version") or "6.6.77.15402")
            dev_uptime = uptime if is_online else 0
            num_sta = sta_counts.get(mac, 0) if is_online else 0
            dev["_id"] = dev_id
            dev["device_id"] = str(dev.get("device_id") or dev_id)
            dev["site_id"] = str(dev.get("site_id") or self.site_id)
            dev["mac"] = mac
            dev["name"] = str(dev.get("name") or f"Lab AP {mac[-2:]}")
            dev["model"] = str(dev.get("model") or "U6PRO")
            dev["type"] = str(dev.get("type") or "uap")
            dev["version"] = version
            dev["displayable_version"] = str(dev.get("displayable_version") or version)
            dev["board_rev"] = int(dev.get("board_rev", 12))
            dev["state"] = 1 if is_online else 0
            dev["adopted"] = bool(dev.get("adopted", True))
            dev["disabled"] = bool(dev.get("disabled", False))
            dev["upgradable"] = bool(dev.get("upgradable", False))
            dev["upgrade_to_firmware"] = str(dev.get("upgrade_to_firmware") or "")
            dev["last_seen"] = now if is_online else now - 900
            dev["considered_lost_at"] = (now + 300) if is_online else (now - 600)
            dev["next_interval"] = int(dev.get("next_interval", 30))
            dev["uptime"] = dev_uptime
            dev["num_sta"] = num_sta
            dev["user-num_sta"] = num_sta
            if not isinstance(dev.get("sys_stats"), dict):
                dev["sys_stats"] = {
                    "loadavg_1": "0.14",
                    "loadavg_5": "0.11",
                    "loadavg_15": "0.09",
                    "mem_buffer": 0,
                    "mem_total": 536870912,
                    "mem_used": 167772160,
                }
            if not isinstance(dev.get("system-stats"), dict):
                dev["system-stats"] = {
                    "cpu": "4.2" if is_online else "0.0",
                    "mem": "31.2" if is_online else "0.0",
                    "uptime": str(dev_uptime),
                }
            uplink = dev.get("uplink")
            if not isinstance(uplink, dict):
                uplink = {"type": "wire", "up": is_online}
            else:
                uplink["up"] = is_online
            dev["uplink"] = uplink
            if mac in self.poe_overrides:
                dev["port_overrides"] = [
                    {"port_idx": p, "poe_mode": m} for p, m in self.poe_overrides[mac].items()
                ]
            out.append(dev)
        return out

    def _enrich_client(self, client: dict[str, Any], now: int, uptime: int) -> None:
        boot_ts = int(self.boot_time)
        client["site_id"] = self.site_id
        client.setdefault("first_seen", boot_ts)
        client.setdefault("assoc_time", boot_ts)
        client.setdefault("latest_assoc_time", boot_ts)
        client.setdefault("oui", "Simulator Lab")
        client.setdefault("rx_bytes-r", 1280.0)
        client.setdefault("tx_bytes-r", 640.0)
        if client.get("is_wired"):
            client.setdefault("wired-rx_bytes", int(client.get("rx_bytes", 1000000)))
            client.setdefault("wired-tx_bytes", int(client.get("tx_bytes", 2000000)))
            client.setdefault("wired-rx_bytes-r", 1280.0)
            client.setdefault("wired-tx_bytes-r", 640.0)
            client.setdefault("wired_rate_mbps", 1000)

    def get_active_clients(self) -> list[dict[str, Any]]:
        now = int(time.time())
        uptime = int(time.time() - self.boot_time) + 3600
        offline_aps = self.get_effective_offline_aps()
        out: list[dict[str, Any]] = []
        for raw in self.data.get("clients", []):
            mac = str(raw.get("mac") or "").lower()
            if mac in self.offline_clients or mac in self.blocked_macs:
                continue
            ap_mac = str(raw.get("ap_mac") or "").lower()
            if not raw.get("is_wired") and ap_mac in offline_aps:
                continue
            sta = copy.deepcopy(raw)
            sta["last_seen"] = now
            sta["_last_seen_by_uap"] = now
            sta["uptime"] = uptime
            sta["tx_bytes"] = int(sta.get("tx_bytes", 1000000)) + (now % 10000) * 128
            sta["rx_bytes"] = int(sta.get("rx_bytes", 2000000)) + (now % 10000) * 256
            self._enrich_client(sta, now, uptime)
            out.append(sta)
        return out

    def get_all_users(self) -> list[dict[str, Any]]:
        now = int(time.time())
        uptime = int(time.time() - self.boot_time) + 3600
        offline_aps = self.get_effective_offline_aps()
        out: list[dict[str, Any]] = []
        for raw in self.data.get("clients", []):
            mac = str(raw.get("mac") or "").lower()
            ap_mac = str(raw.get("ap_mac") or "").lower()
            user = copy.deepcopy(raw)
            user["blocked"] = mac in self.blocked_macs
            user["online"] = (
                mac not in self.offline_clients
                and mac not in self.blocked_macs
                and (bool(raw.get("is_wired")) or ap_mac not in offline_aps)
            )
            self._enrich_client(user, now, uptime)
            out.append(user)
        return out

    def get_wlanconf(self) -> list[dict[str, Any]]:
        out = []
        for w in self.data.get("wlans", []):
            item = copy.deepcopy(w)
            item["enabled"] = item["_id"] not in self.disabled_wlans
            item.setdefault("site_id", self.site_id)
            item.setdefault("security", "wpapsk")
            item.setdefault("wpa_mode", "wpa2")
            item.setdefault("wpa_enc", "ccmp")
            item.setdefault("is_guest", False)
            item.setdefault("hide_ssid", False)
            item.setdefault("bc_filter_enabled", False)
            item.setdefault("bc_filter_list", [])
            item.setdefault("dtim_mode", "default")
            item.setdefault("dtim_na", 3)
            item.setdefault("dtim_ng", 1)
            item.setdefault("group_rekey", 3600)
            item.setdefault("mac_filter_enabled", False)
            item.setdefault("mac_filter_list", [])
            item.setdefault("mac_filter_policy", "allow")
            item.setdefault("minrate_na_advertising_rates", False)
            item.setdefault("minrate_na_beacon_rate_kbps", 6000)
            item.setdefault("minrate_na_data_rate_kbps", 6000)
            item.setdefault("minrate_na_enabled", False)
            item.setdefault("minrate_na_mgmt_rate_kbps", 6000)
            item.setdefault("minrate_ng_advertising_rates", False)
            item.setdefault("minrate_ng_beacon_rate_kbps", 1000)
            item.setdefault("minrate_ng_cck_rates_enabled", True)
            item.setdefault("minrate_ng_data_rate_kbps", 1000)
            item.setdefault("minrate_ng_enabled", False)
            item.setdefault("minrate_ng_mgmt_rate_kbps", 1000)
            item.setdefault("no2ghz_oui", False)
            item.setdefault("schedule", [])
            item.setdefault("usergroup_id", "000000000000000000000002")
            item.setdefault("wep_idx", 1)
            item.setdefault("wlangroup_id", "000000000000000000000003")
            item.setdefault("x_iapp_key", "00000000000000000000000000000000")
            item.setdefault("x_passphrase", "simwifi-passphrase")
            out.append(item)
        return out

    def get_sites(self) -> list[dict[str, Any]]:
        return [
            {
                "_id": self.site_id,
                "name": "default",
                "desc": "Default",
                "role": "admin",
                "attr_hidden_id": "default",
                "attr_no_delete": True,
            }
        ]

    def get_health(self) -> list[dict[str, Any]]:
        offline = self.get_effective_offline_aps()
        total_aps = len(self.data.get("devices", []))
        return [
            {
                "subsystem": "wlan",
                "status": "ok" if len(offline) < total_aps else "error",
                "num_ap": total_aps,
                "num_adopted": total_aps - len(offline),
                "num_disconnected": len(offline),
                "num_user": len(self.get_active_clients()),
            },
            {"subsystem": "www", "status": "ok", "latency": 8, "xput_up": 920.0, "xput_down": 940.0},
        ]

    def broadcast_ws_event(self, event_type: str, data: list[dict[str, Any]]) -> None:
        if not self.ws_queues:
            return
        msg = json.dumps({"meta": {"rc": "ok", "message": event_type}, "data": data})
        for q in list(self.ws_queues):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(msg)

    def sync_state(self) -> None:
        offline_aps = self.get_effective_offline_aps()
        active_clients = self.get_active_clients()
        self.endpoint.state.update(
            {
                "site": "default",
                "username": "admin",
                "password": "simpass (any accepted)",
                "verify_ssl": False,
                "ap_count": len(self.data.get("devices", [])),
                "ap_online_count": len(self.data.get("devices", [])) - len(offline_aps),
                "client_count": len(self.data.get("clients", [])),
                "client_online_count": len(active_clients),
                "offline_aps": sorted(offline_aps),
                "offline_clients": sorted(self.offline_clients),
                "blocked_macs": sorted(self.blocked_macs),
                "devices": self.get_devices(),
                "clients": self.get_all_users(),
            }
        )

    def _emit_state_change(self, action: str, payload: dict[str, Any], *, notify: bool = True) -> None:
        if notify and self.on_state_change is not None:
            self.on_state_change(action, payload)

    def handle_stamgr_cmd(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        cmd = str(payload.get("cmd") or "")
        mac = str(payload.get("mac") or "").lower()
        if cmd == "block-sta" and mac:
            self.blocked_macs.add(mac)
            self.sync_state()
            self.broadcast_ws_event("sta:sync", [{"mac": mac, "blocked": True}])
            self._emit_state_change("client_state", {"mac": mac, "online": False})
        elif cmd == "unblock-sta" and mac:
            self.blocked_macs.discard(mac)
            self.sync_state()
            self.broadcast_ws_event("sta:sync", [{"mac": mac, "blocked": False}])
            self._emit_state_change("client_state", {"mac": mac, "online": mac not in self.offline_clients})
        elif cmd == "kick-sta" and mac:
            self.broadcast_ws_event("sta:sync", [{"mac": mac, "kicked": True}])
        return []

    def handle_devmgr_cmd(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        cmd = str(payload.get("cmd") or "")
        mac = str(payload.get("mac") or "").lower()
        if cmd in ("restart", "power-cycle") and mac:
            self.broadcast_ws_event("device:sync", [{"mac": mac, "cmd": cmd}])
        return []

    def apply_action(
        self, action: str, payload: dict[str, Any], *, notify: bool = True
    ) -> dict[str, Any]:
        if action == "roam":
            mac = str(payload.get("mac") or "").lower()
            ap_mac = str(payload.get("ap_mac") or "").lower()
            essid = payload.get("essid")
            updated = False
            for sta in self.data.get("clients", []):
                if str(sta.get("mac") or "").lower() == mac:
                    if ap_mac:
                        sta["ap_mac"] = ap_mac
                    if essid:
                        sta["essid"] = str(essid)
                    updated = True
                    self.broadcast_ws_event("sta:sync", [copy.deepcopy(sta)])
                    break
            self.sync_state()
            if updated:
                self._emit_state_change("roam", payload, notify=notify)
            return {"updated": updated}
        if action in ("client-state", "client_state"):
            mac = str(payload.get("mac") or "").lower()
            if "online" in payload:
                if payload["online"]:
                    self.offline_clients.discard(mac)
                else:
                    self.offline_clients.add(mac)
            if (
                "is_wired" in payload
                or "sw_port" in payload
                or "sw_id" in payload
                or "ap_mac" in payload
                or "vlan" in payload
            ):
                for sta in self.data.get("clients", []):
                    if str(sta.get("mac") or "").lower() == mac:
                        if "is_wired" in payload:
                            sta["is_wired"] = bool(payload["is_wired"])
                        if "sw_port" in payload:
                            sta["sw_port"] = int(payload["sw_port"])
                        if "sw_id" in payload and payload["sw_id"]:
                            sta["sw_id"] = str(payload["sw_id"])
                        if "ap_mac" in payload:
                            sta["ap_mac"] = str(payload["ap_mac"]).lower()
                        if "vlan" in payload:
                            sta["vlan"] = int(payload["vlan"])
                        break
            self.sync_state()
            self.broadcast_ws_event("sta:sync", [{"mac": mac, "online": mac not in self.offline_clients}])
            self._emit_state_change("client_state", payload, notify=notify)
            return {"ok": True, "mac": mac, "online": mac not in self.offline_clients}
        if action in ("ap-state", "ap_state"):
            mac = str(payload.get("mac") or "").lower()
            if payload.get("online", True):
                self.offline_aps.discard(mac)
            else:
                self.offline_aps.add(mac)
            self.sync_state()
            self.broadcast_ws_event("device:sync", [{"mac": mac, "online": mac not in self.offline_aps}])
            self._emit_state_change("ap_state", payload, notify=notify)
            return {"ok": True, "mac": mac, "offline_aps": sorted(self.get_effective_offline_aps())}
        if action in ("update-ap", "update_ap"):
            mac = str(payload.get("mac") or "").lower()
            for dev in self.data.get("devices", []):
                if str(dev.get("mac") or "").lower() == mac:
                    if payload.get("name"):
                        dev["name"] = str(payload["name"])
                    if payload.get("ip"):
                        dev["ip"] = str(payload["ip"])
                    if isinstance(payload.get("uplink"), dict):
                        dev["uplink"] = copy.deepcopy(payload["uplink"])
                    break
            if "online" in payload:
                if payload["online"]:
                    self.offline_aps.discard(mac)
                else:
                    self.offline_aps.add(mac)
            self.sync_state()
            self.broadcast_ws_event("device:sync", [{"mac": mac, "online": mac not in self.offline_aps}])
            self._emit_state_change("update_ap", payload, notify=notify)
            return {"ok": True, "mac": mac, "offline_aps": sorted(self.get_effective_offline_aps())}
        if action in ("add-client", "add_client"):
            mac = str(payload.get("mac") or f"02:00:00:00:02:{len(self.data['clients']) + 1:02x}").lower()
            rec = {
                "mac": mac,
                "hostname": str(payload.get("hostname") or payload.get("name") or f"lab-client-{mac[-2:]}"),
                "name": str(payload.get("name") or payload.get("hostname") or f"Lab Client {mac[-2:]}"),
                "ip": str(payload.get("ip") or f"10.250.1.{60 + len(self.data['clients'])}"),
                "ap_mac": str(payload.get("ap_mac") or "02:00:00:00:01:01").lower(),
                "essid": str(payload.get("essid") or "LabWiFi"),
                "is_wired": bool(payload.get("is_wired", False)),
                "signal": int(payload.get("signal", -58)),
                "vlan": int(payload.get("vlan", 10)),
            }
            if payload.get("sw_port") is not None:
                rec["sw_port"] = int(payload["sw_port"])
            if payload.get("sw_id"):
                rec["sw_id"] = str(payload["sw_id"])
            self.data["clients"] = [c for c in self.data["clients"] if c["mac"].lower() != mac]
            self.data["clients"].append(rec)
            self.sync_state()
            self._emit_state_change("add_client", rec, notify=notify)
            return {"ok": True, "client": rec}
        if action in ("remove-client", "remove_client"):
            mac = str(payload.get("mac") or "").lower()
            self.data["clients"] = [c for c in self.data["clients"] if c["mac"].lower() != mac]
            self.offline_clients.discard(mac)
            self.blocked_macs.discard(mac)
            self.sync_state()
            self._emit_state_change("remove_client", {"mac": mac}, notify=notify)
            return {"ok": True, "removed": mac}
        if action in ("add-ap", "add_ap"):
            mac = str(payload.get("mac") or f"02:00:00:00:01:{len(self.data['devices']) + 1:02x}").lower()
            rec = {
                "_id": f"ap_{mac.replace(':', '')}",
                "device_id": f"ap_{mac.replace(':', '')}",
                "site_id": self.site_id,
                "mac": mac,
                "name": str(payload.get("name") or f"Lab AP {mac[-2:]}"),
                "model": str(payload.get("model") or "U6PRO"),
                "type": "uap",
                "version": "6.6.77.15402",
                "board_rev": 12,
                "ip": str(payload.get("ip") or f"10.250.1.{20 + len(self.data['devices'])}"),
                "state": 1,
                "adopted": True,
                "uplink": payload.get("uplink") or {"type": "wire", "up": True},
                "vap_table": [{"wlanconf_id": "wlan_main", "essid": "LabWiFi", "is_guest": False}],
            }
            self.data["devices"].append(rec)
            self.sync_state()
            self._emit_state_change("add_ap", rec, notify=notify)
            return {"ok": True, "ap": rec}
        if action in ("remove-ap", "remove_ap"):
            mac = str(payload.get("mac") or "").lower()
            self.data["devices"] = [d for d in self.data["devices"] if d["mac"].lower() != mac]
            self.offline_aps.discard(mac)
            self.sync_state()
            self._emit_state_change("remove_ap", {"mac": mac}, notify=notify)
            return {"ok": True, "removed": mac}
        if action == "reset":
            self.offline_aps.clear()
            self.offline_clients.clear()
            self.blocked_macs.clear()
            self.disabled_wlans.clear()
            self.poe_overrides.clear()
            self.endpoint.online = True
            self.sync_state()
            self._emit_state_change("reset", {}, notify=notify)
            return {"ok": True, "reset": True}
        return {"ok": False, "error": f"Unknown action: {action}"}


class _UniFiServer:
    def __init__(self, state: _UniFiControllerState, https_port: int = 0) -> None:
        self.state = state
        self.https_port_pref = https_port
        self.http_server: asyncio.AbstractServer | None = None
        self.https_server: asyncio.AbstractServer | None = None
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None

    async def start(self) -> None:
        self.http_server = await asyncio.start_server(
            self._handle, self.state.endpoint.host, self.state.endpoint.port
        )
        self.state.endpoint.port = int(self.http_server.sockets[0].getsockname()[1])

        self._tmpdir = tempfile.TemporaryDirectory(prefix="ha_sim_unifi_tls_")
        cert_path = os.path.join(self._tmpdir.name, "cert.pem")
        key_path = os.path.join(self._tmpdir.name, "key.pem")
        if ensure_self_signed_cert(cert_path, key_path, self.state.endpoint.host):
            ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ssl_ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
            self.https_server = await asyncio.start_server(
                self._handle,
                self.state.endpoint.host,
                self.https_port_pref,
                ssl=ssl_ctx,
            )
            self.state.endpoint.state["https_port"] = int(self.https_server.sockets[0].getsockname()[1])
            self.state.endpoint.state["tls_enabled"] = True
        else:
            self.state.endpoint.state["tls_enabled"] = False

    async def stop(self) -> None:
        for srv in (self.http_server, self.https_server):
            if srv is not None:
                srv.close()
                with contextlib.suppress(Exception):
                    await srv.wait_closed()
        self.http_server = None
        self.https_server = None
        if self._tmpdir is not None:
            with contextlib.suppress(Exception):
                self._tmpdir.cleanup()
            self._tmpdir = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while not reader.at_eof():
                header_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30.0)
                lines = header_bytes.decode("latin-1", errors="replace").split("\r\n")
                if not lines or not lines[0]:
                    break
                parts = lines[0].split(" ")
                if len(parts) < 2:
                    break
                method = parts[0].upper()
                path = unquote(urlparse(parts[1]).path)
                headers: dict[str, str] = {}
                for line in lines[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                clen = int(headers.get("content-length", "0"))
                body = await asyncio.wait_for(reader.readexactly(clen), timeout=15.0) if clen > 0 else b""

                if headers.get("upgrade", "").lower() == "websocket":
                    await self._handle_websocket(reader, writer, path, headers)
                    return

                status, extra, resp_body = self._route(method, path, body)
                reasons = {200: "OK", 400: "Bad Request", 404: "Not Found", 503: "Service Unavailable"}
                hdr_lines = [
                    f"HTTP/1.1 {status} {reasons.get(status, 'OK')}",
                    "Content-Type: application/json; charset=utf-8",
                    f"Content-Length: {len(resp_body)}",
                    "Connection: close",
                ]
                for k, v in extra.items():
                    hdr_lines.append(f"{k}: {v}")
                writer.write(("\r\n".join(hdr_lines) + "\r\n\r\n").encode("latin-1"))
                if method != "HEAD" and resp_body:
                    writer.write(resp_body)
                await writer.drain()
                break
        except Exception:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    def _route(self, method: str, path: str, body: bytes) -> tuple[int, dict[str, str], bytes]:
        if not self.state.endpoint.online:
            return 503, {}, json.dumps({"meta": {"rc": "error", "msg": "offline"}}).encode("utf-8")

        norm = path[len("/proxy/network") :] if path.startswith("/proxy/network") else path
        norm = norm or "/"
        payload: dict[str, Any] = {}
        if body:
            with contextlib.suppress(Exception):
                payload = json.loads(body.decode("utf-8", errors="replace"))

        cookie_hdrs = {
            "Set-Cookie": "unifises=simulatedsession; Path=/; HttpOnly; SameSite=Strict",
            "X-CSRF-Token": "simulated-csrf-token",
        }

        if norm in ("/api/login", "/api/auth/login"):
            return 200, cookie_hdrs, json.dumps(
                {
                    "meta": {"rc": "ok"},
                    "data": [],
                    "unique_id": "00000000-0000-0000-0000-000000000001",
                    "username": payload.get("username", "admin"),
                    "isSuperAdmin": True,
                }
            ).encode("utf-8")
        if norm in ("/api/logout", "/api/auth/logout"):
            return 200, {}, json.dumps({"meta": {"rc": "ok"}, "data": []}).encode("utf-8")
        if norm in ("/status", "/api/system"):
            return 200, {}, json.dumps(
                {"meta": {"rc": "ok", "up": True, "server_version": "9.0.0-sim"}, "data": []}
            ).encode("utf-8")
        if norm in ("/api/users/self", "/api/self"):
            return 200, {}, json.dumps(
                {"meta": {"rc": "ok"}, "data": [{"name": "admin", "username": "admin", "isSuperAdmin": True}]}
            ).encode("utf-8")
        if norm in ("/api/self/sites", "/api/stat/sites"):
            return 200, {}, json.dumps({"meta": {"rc": "ok"}, "data": self.state.get_sites()}).encode("utf-8")
        if norm.startswith("/api/sim/"):
            action = norm[len("/api/sim/") :].strip("/")
            res = self.state.apply_action(action, payload)
            return 200, {}, json.dumps({"meta": {"rc": "ok"}, "data": [res], **res}).encode("utf-8")
        if norm.startswith("/api/s/"):
            parts = norm[len("/api/s/") :].split("/", 1)
            sub = ("/" + parts[1] if len(parts) > 1 else "/").rstrip("/")
            if sub == "/stat/sysinfo":
                data: Any = self.state.get_sysinfo()
            elif sub == "/stat/device":
                data = self.state.get_devices()
            elif sub == "/stat/sta":
                data = self.state.get_active_clients()
            elif sub in ("/stat/alluser", "/rest/user"):
                data = self.state.get_all_users()
            elif sub == "/rest/networkconf":
                data = self.state.data["networks"]
            elif sub == "/rest/wlanconf":
                data = self.state.get_wlanconf()
            elif sub.startswith("/rest/wlanconf/") and method in ("PUT", "POST"):
                wid = sub.split("/rest/wlanconf/", 1)[1]
                if payload.get("enabled") is False:
                    self.state.disabled_wlans.add(wid)
                elif payload.get("enabled") is True:
                    self.state.disabled_wlans.discard(wid)
                data = [w for w in self.state.get_wlanconf() if w["_id"] == wid]
            elif sub.startswith("/rest/device/") and method in ("PUT", "POST"):
                did = sub.split("/rest/device/", 1)[1]
                for dev in self.state.data["devices"]:
                    if dev.get("_id") == did or dev.get("device_id") == did:
                        mac = str(dev.get("mac") or "").lower()
                        for po in payload.get("port_overrides") or []:
                            if "port_idx" in po and "poe_mode" in po:
                                self.state.poe_overrides.setdefault(mac, {})[int(po["port_idx"])] = str(po["poe_mode"])
                self.state.sync_state()
                data = [d for d in self.state.get_devices() if d.get("_id") == did]
            elif sub == "/cmd/stamgr" and method == "POST":
                data = self.state.handle_stamgr_cmd(payload)
            elif sub == "/cmd/devmgr" and method == "POST":
                data = self.state.handle_devmgr_cmd(payload)
            elif sub == "/stat/health":
                data = self.state.get_health()
            else:
                data = []
            return 200, {}, json.dumps({"meta": {"rc": "ok"}, "data": data}).encode("utf-8")
        if norm.startswith("/v2/api/site/"):
            return 200, {}, b"[]"
        if norm == "/":
            body_out = json.dumps({"meta": {"rc": "ok", "server_version": "9.0.0-sim"}, "data": []}).encode("utf-8")
            return 200, {}, body_out
        return 404, {}, json.dumps({"meta": {"rc": "error", "msg": "not_found"}}).encode("utf-8")

    async def _handle_websocket(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        path: str,
        headers: dict[str, str],
    ) -> None:
        ws_key = headers.get("sec-websocket-key", "")
        accept = base64.b64encode(hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        writer.write(
            (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("latin-1")
        )
        await writer.drain()
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=100)
        self.state.ws_queues.add(queue)

        async def _reader() -> None:
            while not reader.at_eof():
                b1, b2 = await reader.readexactly(2)
                opcode = b1 & 0x0F
                masked = (b2 & 0x80) != 0
                length = b2 & 0x7F
                if length == 126:
                    (length,) = struct.unpack("!H", await reader.readexactly(2))
                elif length == 127:
                    (length,) = struct.unpack("!Q", await reader.readexactly(8))
                mask = await reader.readexactly(4) if masked else b""
                data = await reader.readexactly(length) if length else b""
                if masked and data:
                    data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
                if opcode == 0x8:
                    await self._send_ws(writer, 0x8, b"")
                    break
                if opcode == 0x9:
                    await self._send_ws(writer, 0xA, data)

        async def _writer() -> None:
            while True:
                msg = await queue.get()
                await self._send_ws(writer, 0x1, msg.encode("utf-8"))

        t_read = asyncio.create_task(_reader())
        t_write = asyncio.create_task(_writer())
        try:
            await asyncio.wait([t_read, t_write], return_when=asyncio.FIRST_COMPLETED)
        finally:
            t_read.cancel()
            t_write.cancel()
            self.state.ws_queues.discard(queue)

    @staticmethod
    async def _send_ws(writer: asyncio.StreamWriter, opcode: int, payload: bytes) -> None:
        hdr = bytearray([0x80 | (opcode & 0x0F)])
        n = len(payload)
        if n < 126:
            hdr.append(n)
        elif n < 65536:
            hdr.append(126)
            hdr.extend(struct.pack("!H", n))
        else:
            hdr.append(127)
            hdr.extend(struct.pack("!Q", n))
        writer.write(bytes(hdr) + payload)
        await writer.drain()


class UniFiSimulatorPack(BaseSimulatorPack):
    """Opt-in HA-compatible mock UniFi Network Controller pack (off by default)."""

    pack_id = "unifi"
    display_name = "UniFi Controller (Opt-In)"
    category = "vendor_opt_in"
    default_enabled = False
    description = (
        "Opt-in HTTPS/TLS + WSS mock UniFi Network Application controller with "
        "/proxy/network routes, stamgr/devmgr, roaming, and wireless mesh cascading."
    )
    templates: dict[str, dict[str, Any]] = {
        "unifi_controller": {
            "label": "Mock UniFi Network Controller",
            "protocol": "http",
        }
    }

    def __init__(self, on_state_change: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        super().__init__()
        self._on_state_change = on_state_change
        self._servers: dict[str, _UniFiServer] = {}

    def set_state_change_callback(
        self, cb: Callable[[str, dict[str, Any]], None] | None
    ) -> None:
        self._on_state_change = cb
        for srv in self._servers.values():
            srv.state.on_state_change = cb

    def get_all_controllers(self) -> dict[str, _UniFiControllerState]:
        return {dev_id: srv.state for dev_id, srv in self._servers.items()}

    async def start(self, allocator: NetworkAllocator, persist_dir: str | None = None) -> None:
        await super().start(allocator, persist_dir)

    async def stop(self) -> None:
        for dev_id in list(self._servers):
            await self.remove_device(dev_id)
        self._running = False

    def get_controller_state(self, device_id: str | None = None) -> _UniFiControllerState | None:
        if device_id and device_id in self._servers:
            return self._servers[device_id].state
        if self._servers:
            return next(iter(self._servers.values())).state
        return None

    async def spawn_device(
        self,
        template_id: str,
        name: str,
        config: dict[str, Any] | None = None,
    ) -> SimulatedEndpoint:
        if self._allocator is None:
            raise RuntimeError("Pack is not started")
        if template_id not in self.templates:
            raise ValueError(f"Unknown UniFi template: {template_id}")
        cfg = config or {}
        dev_id = str(cfg.get("device_id") or f"unifi_{uuid.uuid4().hex[:8]}")
        alloc = self._allocator.allocate(
            dev_id,
            "unifi",
            transport="tcp",
            preferred_port=cfg.get("port"),
            preferred_host=cfg.get("host"),
        )
        https_port = int(cfg.get("https_port", 443 if alloc.network_mode == "isolated_ipam" else 0))
        data = _default_unifi_data()
        ep = SimulatedEndpoint(
            device_id=dev_id,
            pack_id=self.pack_id,
            template_id=template_id,
            name=name or "Lab UniFi Controller",
            host=alloc.host,
            port=alloc.port,
            protocol="http",
            network_mode=alloc.network_mode,
            online=True,
        )
        state = _UniFiControllerState(ep, data, on_state_change=self._on_state_change)
        srv = _UniFiServer(state, https_port=https_port)
        await srv.start()
        self._servers[dev_id] = srv
        self._devices[dev_id] = ep
        return ep

    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        srv = self._servers.get(device_id)
        if not srv:
            raise KeyError(f"Unknown UniFi device: {device_id}")
        if "online" in patch:
            srv.state.endpoint.online = bool(patch["online"])
        for action_key in (
            "roam",
            "ap_state",
            "update_ap",
            "client_state",
            "add_client",
            "remove_client",
            "add_ap",
            "remove_ap",
        ):
            if isinstance(patch.get(action_key), dict):
                srv.state.apply_action(action_key, patch[action_key])
        if patch.get("reset"):
            srv.state.apply_action("reset", {})
        return srv.state.endpoint

    async def remove_device(self, device_id: str) -> bool:
        srv = self._servers.pop(device_id, None)
        self._devices.pop(device_id, None)
        if srv is not None:
            await srv.stop()
        if self._allocator is not None:
            self._allocator.release(device_id)
        return srv is not None

    async def load_snapshot(self, payload: dict[str, Any]) -> int:
        if not isinstance(payload, dict):
            return 0
        if not self._servers:
            ep = await self.spawn_device("unifi_controller", "Snapshot UniFi Controller")
            srv = self._servers[ep.device_id]
        else:
            srv = next(iter(self._servers.values()))
        count = 0
        for key in ("devices", "clients", "networks", "wlans"):
            items = payload.get(key)
            if isinstance(items, list):
                srv.state.data[key] = list(items)
                count += len(items)
        srv.state.sync_state()
        return count
