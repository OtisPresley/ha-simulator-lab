"""Pure-Python asyncio HTTP/REST JSON device simulator pack."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from typing import Any

from simulators.base import BaseSimulatorPack, NetworkAllocator, SimulatedEndpoint


async def _read_http_request(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, str], bytes] | None:
    header_bytes = await reader.readuntil(b"\r\n\r\n")
    head_text = header_bytes.decode("latin-1")
    lines = head_text.split("\r\n")
    if not lines or not lines[0]:
        return None
    parts = lines[0].split(" ", 2)
    if len(parts) < 2:
        return None
    method, raw_path = parts[0].upper(), parts[1]
    path = raw_path.split("?", 1)[0]
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    content_length = int(headers.get("content-length") or 0)
    body = await reader.readexactly(content_length) if content_length > 0 else b""
    return method, path, headers, body


def _send_json_response(
    writer: asyncio.StreamWriter, status_code: int, payload: Any, *, reason: str = "OK"
) -> None:
    raw = json.dumps(payload).encode("utf-8")
    head = (
        f"HTTP/1.1 {status_code} {reason}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(raw)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("latin-1")
    writer.write(head + raw)


class _HttpDeviceServer:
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
            req = await asyncio.wait_for(_read_http_request(reader), timeout=5)
            if req is None:
                return
            method, path, _headers, body = req
            if not self.endpoint.online:
                _send_json_response(writer, 503, {"error": "device_offline"}, reason="Service Unavailable")
                await writer.drain()
                return

            latency_ms = int(self.endpoint.state.get("latency_ms") or 0)
            if latency_ms > 0:
                await asyncio.sleep(min(latency_ms, 5000) / 1000.0)

            fault_status = self.endpoint.state.get("fault_status")
            if isinstance(fault_status, int) and fault_status >= 400:
                _send_json_response(
                    writer,
                    fault_status,
                    {"error": "injected_fault", "status": fault_status},
                    reason="Error",
                )
                await writer.drain()
                return

            routes: dict[str, Any] = self.endpoint.state.setdefault("routes", {})
            if method == "GET":
                if path == "/api/status":
                    _send_json_response(
                        writer,
                        200,
                        {
                            "device_id": self.endpoint.device_id,
                            "name": self.endpoint.name,
                            "template_id": self.endpoint.template_id,
                            "online": self.endpoint.online,
                            "relay": self.endpoint.state.get("relay", False),
                        },
                    )
                elif path == "/api/sensors":
                    _send_json_response(writer, 200, self.endpoint.state.get("sensors", {}))
                elif path == "/api/relay":
                    _send_json_response(writer, 200, {"on": bool(self.endpoint.state.get("relay", False))})
                elif path in routes:
                    _send_json_response(writer, 200, routes[path])
                else:
                    _send_json_response(writer, 404, {"error": "not_found", "path": path}, reason="Not Found")
            elif method in ("POST", "PUT"):
                data = json.loads(body.decode("utf-8")) if body else {}
                if path == "/api/relay" and isinstance(data, dict):
                    self.endpoint.state["relay"] = bool(data.get("on", self.endpoint.state.get("relay", False)))
                    _send_json_response(writer, 200, {"on": self.endpoint.state["relay"]})
                elif path == "/api/sensors" and isinstance(data, dict):
                    self.endpoint.state.setdefault("sensors", {}).update(data)
                    _send_json_response(writer, 200, self.endpoint.state["sensors"])
                else:
                    routes[path] = data
                    _send_json_response(writer, 200, routes[path])
            else:
                _send_json_response(writer, 405, {"error": "method_not_allowed"}, reason="Method Not Allowed")
            await writer.drain()
        except Exception:
            with contextlib.suppress(Exception):
                _send_json_response(writer, 400, {"error": "bad_request"}, reason="Bad Request")
                await writer.drain()
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


class HttpRestSimulatorPack(BaseSimulatorPack):
    """Open-standard HTTP/REST JSON device simulator pack."""

    pack_id = "http_rest"
    display_name = "HTTP / REST Device"
    category = "open_standard"
    default_enabled = True
    description = "Generic HTTP/1.1 JSON REST endpoints with dynamic route mutation and fault/latency injection."
    templates: dict[str, dict[str, Any]] = {
        "generic_rest_device": {
            "label": "Generic REST Sensor / Relay",
            "protocol": "http",
            "sensors": {"temperature_f": 70.5, "humidity_pct": 45.0},
            "relay": False,
        },
        "smart_meter_api": {
            "label": "REST Energy Meter API",
            "protocol": "http",
            "sensors": {"power_w": 412.3, "voltage_v": 120.2, "energy_kwh": 1482.6},
            "relay": True,
        },
    }

    def __init__(self) -> None:
        super().__init__()
        self._servers: dict[str, _HttpDeviceServer] = {}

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
        tmpl = self.templates.get(template_id)
        if not tmpl:
            raise ValueError(f"Unknown HTTP/REST template: {template_id}")
        cfg = config or {}
        dev_id = str(cfg.get("device_id") or f"rest_{uuid.uuid4().hex[:8]}")
        alloc = self._allocator.allocate(
            dev_id,
            "http_rest",
            transport="tcp",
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
            protocol="http",
            network_mode=alloc.network_mode,
            online=True,
            state={
                "sensors": dict(tmpl.get("sensors", {})),
                "relay": bool(tmpl.get("relay", False)),
                "routes": dict(cfg.get("routes", {})),
                "fault_status": None,
                "latency_ms": 0,
            },
        )
        srv = _HttpDeviceServer(ep)
        await srv.start()
        self._servers[dev_id] = srv
        self._devices[dev_id] = ep
        return ep

    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        ep = self._devices.get(device_id)
        if not ep:
            raise KeyError(f"Unknown HTTP/REST device: {device_id}")
        if "online" in patch:
            ep.online = bool(patch["online"])
        if "fault_status" in patch:
            ep.state["fault_status"] = int(patch["fault_status"]) if patch["fault_status"] else None
        if "latency_ms" in patch:
            ep.state["latency_ms"] = max(0, int(patch["latency_ms"]))
        if "relay" in patch:
            ep.state["relay"] = bool(patch["relay"])
        if isinstance(patch.get("sensors"), dict):
            ep.state.setdefault("sensors", {}).update(patch["sensors"])
        if isinstance(patch.get("routes"), dict):
            ep.state.setdefault("routes", {}).update(patch["routes"])
        return ep

    async def remove_device(self, device_id: str) -> bool:
        srv = self._servers.pop(device_id, None)
        self._devices.pop(device_id, None)
        if srv is not None:
            await srv.stop()
        if self._allocator is not None:
            self._allocator.release(device_id)
        return srv is not None

    async def load_snapshot(self, payload: dict[str, Any]) -> int:
        routes = payload.get("routes") or payload.get("endpoints")
        if not isinstance(routes, dict) or not routes:
            return 0
        if not self._devices:
            ep = await self.spawn_device("generic_rest_device", "Snapshot REST Device")
        else:
            ep = next(iter(self._devices.values()))
        ep.state.setdefault("routes", {}).update(routes)
        return len(routes)
