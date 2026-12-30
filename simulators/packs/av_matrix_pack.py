"""Opt-in vendor simulator pack: generalized AV matrix & DSP amplifiers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import uuid
from typing import Any

from simulators.base import BaseSimulatorPack, NetworkAllocator, SimulatedEndpoint

_C4_SEQ_RE = re.compile(r"^0s2a([0-9a-fA-F]+)\s+(.*)$")


def _build_zones(count: int) -> dict[str, dict[str, Any]]:
    zones: dict[str, dict[str, Any]] = {}
    for idx in range(1, count + 1):
        zones[str(idx)] = {
            "name": f"Zone {idx}",
            "power": False,
            "volume": 35,
            "mute": False,
            "input": 1,
        }
    return zones


class _UdpMatrixProtocol(asyncio.DatagramProtocol):
    """Generic UDP multi-zone matrix emulator supporting framed & plain commands."""

    def __init__(self, endpoint: SimulatedEndpoint) -> None:
        self.endpoint = endpoint
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self.endpoint.online or self.transport is None:
            return
        text = data.decode("utf-8", errors="replace").strip()
        match = _C4_SEQ_RE.match(text)
        seq = match.group(1) if match else ""
        cmd = match.group(2).strip() if match else text
        zones: dict[str, dict[str, Any]] = self.endpoint.state["zones"]
        reply_body = "ok"

        parts = cmd.split()
        if parts:
            verb = parts[0].lower()
            if verb == "c4.amp.outvol" and len(parts) >= 3:
                zkey = str(int(parts[1])) if parts[1].isdigit() else "1"
                if zkey in zones:
                    zones[zkey]["volume"] = max(0, min(100, int(parts[2])))
                reply_body = f"{zkey} {zones.get(zkey, {}).get('volume', 0)}"
            elif verb == "c4.amp.outmute" and len(parts) >= 3:
                zkey = str(int(parts[1])) if parts[1].isdigit() else "1"
                if zkey in zones:
                    zones[zkey]["mute"] = parts[2] in ("1", "true", "on")
                reply_body = f"{zkey} {1 if zones.get(zkey, {}).get('mute') else 0}"
            elif verb == "c4.amp.outsrc" and len(parts) >= 3:
                zkey = str(int(parts[1])) if parts[1].isdigit() else "1"
                if zkey in zones:
                    zones[zkey]["input"] = max(1, int(parts[2]))
                    zones[zkey]["power"] = True
                reply_body = f"{zkey} {zones.get(zkey, {}).get('input', 1)}"
            elif verb == "c4.sy.info":
                reply_body = json.dumps(
                    {
                        "name": self.endpoint.name,
                        "model": self.endpoint.template_id,
                        "zones": len(zones),
                    }
                )
            elif verb.upper() == "VOL" and len(parts) >= 3 and parts[1].isdigit():
                zkey = str(int(parts[1]))
                if zkey in zones:
                    zones[zkey]["volume"] = max(0, min(100, int(parts[2])))
                reply_body = f"VOL {zkey} {zones.get(zkey, {}).get('volume', 0)}"
            elif verb.upper() == "STATE":
                reply_body = json.dumps(zones)

        resp = f"0r2a{seq} e00 {reply_body}\r\n" if seq else f"{reply_body}\r\n"
        self.transport.sendto(resp.encode("utf-8"), addr)


class _TcpDspAmpServer:
    """Generic TCP JSON DSP amplifier emulator."""

    def __init__(self, endpoint: SimulatedEndpoint) -> None:
        self.endpoint = endpoint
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

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while self.endpoint.online:
                line = await reader.readline()
                if not line:
                    break
                req = json.loads(line.decode("utf-8"))
                cmd = str(req.get("cmd") or "").lower()
                zones: dict[str, dict[str, Any]] = self.endpoint.state["zones"]
                if cmd == "get_state":
                    resp = {"ok": True, "name": self.endpoint.name, "zones": zones}
                elif cmd == "set_zone":
                    zkey = str(req.get("zone") or "1")
                    if zkey not in zones:
                        resp = {"ok": False, "error": "unknown_zone"}
                    else:
                        zone = zones[zkey]
                        if "power" in req:
                            zone["power"] = bool(req["power"])
                        if "volume" in req:
                            zone["volume"] = max(0, min(100, int(req["volume"])))
                        if "mute" in req:
                            zone["mute"] = bool(req["mute"])
                        if "input" in req:
                            zone["input"] = max(1, int(req["input"]))
                        resp = {"ok": True, "zone": zkey, "state": zone}
                else:
                    resp = {"ok": False, "error": "unknown_cmd"}
                writer.write((json.dumps(resp) + "\n").encode("utf-8"))
                await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


class AvMatrixSimulatorPack(BaseSimulatorPack):
    """Opt-in multi-zone AV Matrix & DSP Amplifier pack (disabled by default)."""

    pack_id = "av_matrix"
    display_name = "AV Matrix / DSP Amp (Opt-In)"
    category = "vendor_opt_in"
    default_enabled = False
    description = "Opt-in generic UDP matrix switch and TCP JSON DSP multi-zone amplifier emulators."
    templates: dict[str, dict[str, Any]] = {
        "udp_matrix_8zone": {
            "label": "UDP 8-Zone Matrix Amp",
            "protocol": "udp",
            "zones": 8,
            "inputs": [f"Input {i}" for i in range(1, 5)],
        },
        "tcp_dsp_amp_12zone": {
            "label": "TCP JSON 12-Zone DSP Amp",
            "protocol": "tcp",
            "zones": 12,
            "inputs": [f"Source {i}" for i in range(1, 7)],
        },
    }

    def __init__(self) -> None:
        super().__init__()
        self._udp_transports: dict[str, asyncio.DatagramTransport] = {}
        self._tcp_servers: dict[str, _TcpDspAmpServer] = {}

    async def start(self, allocator: NetworkAllocator, persist_dir: str | None = None) -> None:
        await super().start(allocator, persist_dir)

    async def stop(self) -> None:
        for dev_id in list(self._devices):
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
            raise ValueError(f"Unknown AV matrix template: {template_id}")
        cfg = config or {}
        dev_id = str(cfg.get("device_id") or f"av_{uuid.uuid4().hex[:8]}")
        tx = str(tmpl["protocol"])
        alloc = self._allocator.allocate(
            dev_id,
            "av_matrix",
            transport=tx,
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
            protocol=tx,
            network_mode=alloc.network_mode,
            online=True,
            state={
                "inputs": list(cfg.get("inputs") or tmpl["inputs"]),
                "zones": _build_zones(int(tmpl["zones"])),
            },
        )
        if tx == "udp":
            loop = asyncio.get_running_loop()
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _UdpMatrixProtocol(ep),
                local_addr=(ep.host, ep.port),
            )
            sock = transport.get_extra_info("socket")
            if sock is not None:
                ep.port = int(sock.getsockname()[1])
            self._udp_transports[dev_id] = transport  # type: ignore[assignment]
        else:
            srv = _TcpDspAmpServer(ep)
            await srv.start()
            self._tcp_servers[dev_id] = srv

        self._devices[dev_id] = ep
        return ep

    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        ep = self._devices.get(device_id)
        if not ep:
            raise KeyError(f"Unknown AV matrix device: {device_id}")
        if "online" in patch:
            ep.online = bool(patch["online"])
        if isinstance(patch.get("zones"), dict):
            for zkey, zpatch in patch["zones"].items():
                if zkey in ep.state["zones"] and isinstance(zpatch, dict):
                    ep.state["zones"][zkey].update(zpatch)
        return ep

    async def remove_device(self, device_id: str) -> bool:
        existed = device_id in self._devices
        self._devices.pop(device_id, None)
        tr = self._udp_transports.pop(device_id, None)
        if tr is not None:
            tr.close()
        srv = self._tcp_servers.pop(device_id, None)
        if srv is not None:
            await srv.stop()
        if self._allocator is not None:
            self._allocator.release(device_id)
        return existed

    async def load_snapshot(self, payload: dict[str, Any]) -> int:
        if not isinstance(payload, dict):
            return 0
        if not self._devices:
            ep = await self.spawn_device("udp_matrix_8zone", "Snapshot AV Matrix")
        else:
            ep = next(iter(self._devices.values()))
        count = 0
        if isinstance(payload.get("inputs"), list):
            ep.state["inputs"] = [str(i) for i in payload["inputs"]]
            count += len(payload["inputs"])
        outputs = payload.get("outputs") or payload.get("zones")
        if isinstance(outputs, list):
            zones: dict[str, dict[str, Any]] = {}
            for idx, item in enumerate(outputs, start=1):
                name = item.get("name", f"Zone {idx}") if isinstance(item, dict) else str(item)
                zones[str(idx)] = {"name": str(name), "power": False, "volume": 35, "mute": False, "input": 1}
            ep.state["zones"] = zones
            count += len(zones)
        return count
