"""Opt-in vendor simulator pack: generalized UniFi Network Controller."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from typing import Any

from simulators.base import BaseSimulatorPack, NetworkAllocator, SimulatedEndpoint
from simulators.packs.http_rest_pack import _read_http_request, _send_json_response


def _default_unifi_data() -> dict[str, Any]:
    return {
        "sysinfo": [
            {
                "hostname": "sim-unifi-controller",
                "name": "Lab UniFi Controller",
                "version": "9.0.0-sim",
                "uptime": 86400,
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
        "devices": [
            {
                "mac": "02:00:00:00:01:01",
                "name": "Lab AP Main",
                "model": "U6-Pro",
                "type": "uap",
                "ip": "10.250.1.10",
                "state": 1,
                "adopted": True,
                "num_sta": 1,
            },
            {
                "mac": "02:00:00:00:01:02",
                "name": "Lab AP Upstairs",
                "model": "U6-Lite",
                "type": "uap",
                "ip": "10.250.1.11",
                "state": 1,
                "adopted": True,
                "num_sta": 1,
            },
        ],
        "clients": [
            {
                "mac": "02:00:00:00:02:01",
                "hostname": "lab-laptop-1",
                "ip": "10.250.1.50",
                "ap_mac": "02:00:00:00:01:01",
                "essid": "LabWiFi",
                "is_wired": False,
                "signal": -54,
            },
            {
                "mac": "02:00:00:00:02:02",
                "hostname": "lab-sensor-1",
                "ip": "10.250.2.51",
                "ap_mac": "02:00:00:00:01:02",
                "essid": "LabWiFi",
                "is_wired": False,
                "signal": -61,
            },
        ],
    }


class _UniFiHttpServer:
    def __init__(self, endpoint: SimulatedEndpoint, data: dict[str, Any]) -> None:
        self.endpoint = endpoint
        self.data = data
        self.server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self.server = await asyncio.start_server(
            self._handle, self.endpoint.host, self.endpoint.port
        )
        sock = self.server.sockets[0]
        self.endpoint.port = int(sock.getsockname()[1])

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            with contextlib.suppress(Exception):
                await self.server.wait_closed()
            self.server = None

    def _recompute_ap_counts(self) -> None:
        counts: dict[str, int] = {}
        for sta in self.data.get("clients", []):
            ap_mac = str(sta.get("ap_mac") or "").lower()
            if ap_mac:
                counts[ap_mac] = counts.get(ap_mac, 0) + 1
        for dev in self.data.get("devices", []):
            dev["num_sta"] = counts.get(str(dev.get("mac") or "").lower(), 0)
        self.endpoint.state["ap_count"] = len(self.data.get("devices", []))
        self.endpoint.state["client_count"] = len(self.data.get("clients", []))

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            req = await asyncio.wait_for(_read_http_request(reader), timeout=5)
            if req is None:
                return
            method, path, _headers, body = req
            if not self.endpoint.online:
                _send_json_response(
                    writer, 503, {"meta": {"rc": "error", "msg": "offline"}}, reason="Service Unavailable"
                )
                await writer.drain()
                return

            if method == "POST" and path in ("/api/login", "/api/auth/login"):
                _send_json_response(writer, 200, {"meta": {"rc": "ok"}, "data": []})
            elif path == "/api/s/default/stat/device":
                _send_json_response(writer, 200, {"meta": {"rc": "ok"}, "data": self.data["devices"]})
            elif path == "/api/s/default/stat/sta":
                _send_json_response(writer, 200, {"meta": {"rc": "ok"}, "data": self.data["clients"]})
            elif path == "/api/s/default/rest/networkconf":
                _send_json_response(writer, 200, {"meta": {"rc": "ok"}, "data": self.data["networks"]})
            elif path == "/api/s/default/stat/sysinfo":
                _send_json_response(writer, 200, {"meta": {"rc": "ok"}, "data": self.data["sysinfo"]})
            elif method == "POST" and path == "/api/sim/roam":
                payload = json.loads(body.decode("utf-8")) if body else {}
                mac = str(payload.get("mac") or "").lower()
                ap_mac = str(payload.get("ap_mac") or "").lower()
                essid = payload.get("essid")
                updated = False
                for sta in self.data["clients"]:
                    if str(sta.get("mac") or "").lower() == mac:
                        if ap_mac:
                            sta["ap_mac"] = ap_mac
                        if essid:
                            sta["essid"] = str(essid)
                        updated = True
                        break
                self._recompute_ap_counts()
                _send_json_response(writer, 200 if updated else 404, {"updated": updated})
            else:
                _send_json_response(writer, 404, {"meta": {"rc": "error", "msg": "not_found"}}, reason="Not Found")
            await writer.drain()
        except Exception:
            with contextlib.suppress(Exception):
                _send_json_response(writer, 400, {"meta": {"rc": "error", "msg": "bad_request"}}, reason="Bad Request")
                await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


class UniFiSimulatorPack(BaseSimulatorPack):
    """Opt-in mock UniFi Network Controller pack (disabled by default)."""

    pack_id = "unifi"
    display_name = "UniFi Controller (Opt-In)"
    category = "vendor_opt_in"
    default_enabled = False
    description = "Opt-in mock UniFi Network Application JSON API with synthetic APs, clients, and client roaming."
    templates: dict[str, dict[str, Any]] = {
        "unifi_controller": {
            "label": "Mock UniFi Network Controller",
            "protocol": "http",
        }
    }

    def __init__(self) -> None:
        super().__init__()
        self._servers: dict[str, _UniFiHttpServer] = {}

    async def start(self, allocator: NetworkAllocator, persist_dir: str | None = None) -> None:
        await super().start(allocator, persist_dir)

    async def stop(self) -> None:
        for dev_id in list(self._servers):
            await self.remove_device(dev_id)
        self._running = False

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
            state={
                "ap_count": len(data["devices"]),
                "client_count": len(data["clients"]),
            },
        )
        srv = _UniFiHttpServer(ep, data)
        await srv.start()
        self._servers[dev_id] = srv
        self._devices[dev_id] = ep
        return ep

    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        srv = self._servers.get(device_id)
        if not srv:
            raise KeyError(f"Unknown UniFi device: {device_id}")
        if "online" in patch:
            srv.endpoint.online = bool(patch["online"])
        if isinstance(patch.get("roam"), dict):
            mac = str(patch["roam"].get("mac") or "").lower()
            ap_mac = str(patch["roam"].get("ap_mac") or "").lower()
            for sta in srv.data["clients"]:
                if str(sta.get("mac") or "").lower() == mac and ap_mac:
                    sta["ap_mac"] = ap_mac
            srv._recompute_ap_counts()
        if isinstance(patch.get("ap_state"), dict):
            target = str(patch["ap_state"].get("mac") or "").lower()
            online = bool(patch["ap_state"].get("online", True))
            for dev in srv.data["devices"]:
                if str(dev.get("mac") or "").lower() == target:
                    dev["state"] = 1 if online else 0
        return srv.endpoint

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
        for key in ("devices", "clients", "networks"):
            items = payload.get(key)
            if isinstance(items, list):
                srv.data[key] = list(items)
                count += len(items)
        srv._recompute_ap_counts()
        return count
