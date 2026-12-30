"""Pure-Python asyncio mDNS/SSDP discovery responder simulator pack."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from simulators.base import BaseSimulatorPack, NetworkAllocator, SimulatedEndpoint


class _SsdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, endpoint: SimulatedEndpoint) -> None:
        self.endpoint = endpoint
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self.endpoint.online or self.transport is None:
            return
        text = data.decode("utf-8", errors="replace")
        if not text.upper().startswith("M-SEARCH"):
            return
        st_target = "ssdp:all"
        for line in text.split("\r\n"):
            if line.lower().startswith("st:"):
                st_target = line.split(":", 1)[1].strip()
                break
        st_value = self.endpoint.state.get("ssdp_st", "urn:schemas-upnp-org:device:Basic:1")
        if st_target.lower() not in ("ssdp:all", "upnp:rootdevice", st_value.lower()):
            return
        location = self.endpoint.state.get(
            "location", f"http://{self.endpoint.host}:{self.endpoint.port}/description.xml"
        )
        usn = self.endpoint.state.get("usn", f"uuid:{self.endpoint.device_id}::{st_value}")
        server_hdr = self.endpoint.state.get("server", "HA-Simulator-Lab/1.0 UPnP/1.1")
        resp = (
            "HTTP/1.1 200 OK\r\n"
            "CACHE-CONTROL: max-age=1800\r\n"
            "EXT:\r\n"
            f"LOCATION: {location}\r\n"
            f"SERVER: {server_hdr}\r\n"
            f"ST: {st_value}\r\n"
            f"USN: {usn}\r\n\r\n"
        ).encode("latin-1")
        self.transport.sendto(resp, addr)


class MdnsSsdpSimulatorPack(BaseSimulatorPack):
    """Open-standard SSDP UDP responder + virtual mDNS service registry pack."""

    pack_id = "mdns_ssdp"
    display_name = "mDNS / SSDP Discovery"
    category = "open_standard"
    default_enabled = True
    description = "Responds to SSDP M-SEARCH UDP discovery probes and exposes virtual mDNS/Zeroconf service records."
    templates: dict[str, dict[str, Any]] = {
        "ssdp_media_device": {
            "label": "SSDP Media Renderer",
            "protocol": "ssdp",
            "ssdp_st": "urn:schemas-upnp-org:device:MediaRenderer:1",
            "mdns_services": [
                {"type": "_http._tcp.local.", "name": "Lab Media Renderer", "port": 8008}
            ],
        },
        "mdns_iot_device": {
            "label": "mDNS Smart Controller",
            "protocol": "mdns_ssdp",
            "ssdp_st": "urn:schemas-upnp-org:device:Basic:1",
            "mdns_services": [
                {"type": "_esphome._tcp.local.", "name": "lab-node-01", "port": 6053}
            ],
        },
    }

    def __init__(self) -> None:
        super().__init__()
        self._transports: dict[str, asyncio.DatagramTransport] = {}

    async def start(self, allocator: NetworkAllocator, persist_dir: str | None = None) -> None:
        await super().start(allocator, persist_dir)

    async def stop(self) -> None:
        for dev_id in list(self._transports):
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
        tmpl = self.templates.get(template_id)
        if not tmpl:
            raise ValueError(f"Unknown mDNS/SSDP template: {template_id}")
        cfg = config or {}
        dev_id = str(cfg.get("device_id") or f"disc_{uuid.uuid4().hex[:8]}")
        alloc = self._allocator.allocate(
            dev_id,
            "mdns_ssdp",
            transport="udp",
            preferred_port=cfg.get("port"),
            preferred_host=cfg.get("host"),
        )
        ep = SimulatedEndpoint(
            device_id=dev_id,
            pack_id=self.pack_id,
            template_id=template_id,
            name=name or tmpl["label"],
            host=alloc.host,
            port=alloc.port,
            protocol=str(tmpl["protocol"]),
            network_mode=alloc.network_mode,
            online=True,
            state={
                "ssdp_st": str(cfg.get("ssdp_st") or tmpl["ssdp_st"]),
                "location": str(cfg.get("location") or f"http://{alloc.host}:{alloc.port}/description.xml"),
                "usn": f"uuid:{dev_id}::{cfg.get('ssdp_st') or tmpl['ssdp_st']}",
                "server": "HA-Simulator-Lab/1.0 UPnP/1.1",
                "mdns_services": list(cfg.get("services") or tmpl["mdns_services"]),
            },
        )
        loop = asyncio.get_running_loop()
        transport, _proto = await loop.create_datagram_endpoint(
            lambda: _SsdpProtocol(ep),
            local_addr=(ep.host, ep.port),
        )
        sock = transport.get_extra_info("socket")
        if sock is not None:
            ep.port = int(sock.getsockname()[1])
        self._transports[dev_id] = transport  # type: ignore[assignment]
        self._devices[dev_id] = ep
        return ep

    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        ep = self._devices.get(device_id)
        if not ep:
            raise KeyError(f"Unknown mDNS/SSDP device: {device_id}")
        if "online" in patch:
            ep.online = bool(patch["online"])
        if "ssdp_st" in patch:
            ep.state["ssdp_st"] = str(patch["ssdp_st"])
        if isinstance(patch.get("mdns_services"), list):
            ep.state["mdns_services"] = list(patch["mdns_services"])
        return ep

    async def remove_device(self, device_id: str) -> bool:
        transport = self._transports.pop(device_id, None)
        self._devices.pop(device_id, None)
        if transport is not None:
            transport.close()
        if self._allocator is not None:
            self._allocator.release(device_id)
        return transport is not None

    async def load_snapshot(self, payload: dict[str, Any]) -> int:
        services = payload.get("services") or payload.get("ssdp")
        if not isinstance(services, list) or not services:
            return 0
        if not self._devices:
            ep = await self.spawn_device("mdns_iot_device", "Snapshot Discovery Node")
        else:
            ep = next(iter(self._devices.values()))
        ep.state.setdefault("mdns_services", []).extend(services)
        return len(services)
