"""Central asyncio HTTP control plane for HA Simulator Lab protocol packs."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import urllib.parse
from pathlib import Path
from typing import Any

from simulators.base import BaseSimulatorPack, NetworkAllocator, NetworkMode
from simulators.packs import DEFAULT_OPEN_PACKS, PACK_REGISTRY, get_pack_class
from simulators.packs.http_rest_pack import _read_http_request, _send_json_response

_LOGGER = logging.getLogger("ha_simulator_orchestrator")


class OrchestratorServer:
    """Manages enabled protocol packs, dynamic device spawning, and persistence."""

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
    ) -> None:
        self.host = host
        self.port = int(port)
        self.allocator = NetworkAllocator(mode=network_mode, bind_host=bind_host)
        self.persist_dir = Path(persist_dir) if persist_dir else None
        self.snapshots_dir = Path(snapshots_dir) if snapshots_dir else None
        self._packs: dict[str, BaseSimulatorPack] = {
            pid: cls() for pid, cls in PACK_REGISTRY.items()
        }
        self._initial_packs: list[str] = (
            [p.strip().lower() for p in enabled_packs if p.strip().lower() in PACK_REGISTRY]
            if enabled_packs is not None
            else list(DEFAULT_OPEN_PACKS)
        )
        self._server: asyncio.AbstractServer | None = None

    @property
    def _state_file(self) -> Path | None:
        if self.persist_dir is None:
            return None
        return self.persist_dir / "orchestrator_state.json"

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

    async def start(self) -> None:
        """Start enabled packs, restore persisted devices, and open HTTP control API."""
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

        self._server = await asyncio.start_server(self._handle_http, self.host, self.port)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])
        _LOGGER.info(
            "Orchestrator listening on %s:%d (mode=%s, enabled=%s)",
            self.host,
            self.port,
            self.allocator.mode,
            packs_to_enable,
        )

    async def stop(self) -> None:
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

    def get_packs_list(self) -> list[dict[str, Any]]:
        return [p.get_status() for p in self._packs.values()]

    def get_state(self) -> dict[str, Any]:
        devices: list[dict[str, Any]] = []
        for pack in self._packs.values():
            devices.extend(pack.list_devices())
        return {
            "status": "ok",
            "network_mode": self.allocator.mode,
            "packs": self.get_packs_list(),
            "devices": devices,
            "allocations": self.allocator.list_allocations(),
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
                    writer,
                    200,
                    {"status": "ok", "network_mode": self.allocator.mode},
                )
            elif method == "GET" and parts == ["api", "packs"]:
                _send_json_response(writer, 200, {"packs": self.get_packs_list()})
            elif method == "GET" and parts == ["api", "state"]:
                _send_json_response(writer, 200, self.get_state())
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
                    _send_json_response(writer, 409, {"error": f"Pack '{pack_id}' is disabled"}, reason="Conflict")
                else:
                    ep = await pack.spawn_device(template_id, name, cfg)
                    self._save_state()
                    _send_json_response(writer, 201, ep.to_dict(), reason="Created")
            elif method == "PATCH" and len(parts) == 3 and parts[:2] == ["api", "devices"]:
                dev_id = parts[2]
                pack = self._find_device_pack(dev_id)
                if pack is None:
                    _send_json_response(writer, 404, {"error": f"Unknown device: {dev_id}"}, reason="Not Found")
                else:
                    ep = await pack.update_device(dev_id, payload)
                    _send_json_response(writer, 200, ep.to_dict())
            elif method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "devices"]:
                dev_id = parts[2]
                pack = self._find_device_pack(dev_id)
                if pack is None:
                    _send_json_response(writer, 404, {"error": f"Unknown device: {dev_id}"}, reason="Not Found")
                else:
                    removed = await pack.remove_device(dev_id)
                    self._save_state()
                    _send_json_response(writer, 200, {"deleted": dev_id, "removed": removed})
            elif method == "POST" and len(parts) == 3 and parts[:2] == ["api", "snapshots"]:
                pack_id = parts[2]
                get_pack_class(pack_id)
                pack = self._packs[pack_id]
                if not pack.is_running:
                    await self.enable_pack(pack_id)
                loaded = await pack.load_snapshot(payload)
                self._save_state()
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
                _send_json_response(writer, 500, {"error": "internal_error"}, reason="Internal Server Error")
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
