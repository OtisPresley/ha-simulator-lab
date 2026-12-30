"""Pure-Python asyncio Modbus TCP server simulator pack."""

from __future__ import annotations

import asyncio
import contextlib
import struct
import uuid
from typing import Any

from simulators.base import BaseSimulatorPack, NetworkAllocator, SimulatedEndpoint


def _mbap_reply(tx_id: int, unit_id: int, pdu: bytes) -> bytes:
    return struct.pack("!HHHB", tx_id, 0, len(pdu) + 1, unit_id) + pdu


def _exception_pdu(fc: int, code: int) -> bytes:
    return struct.pack("!BB", fc | 0x80, code)


class _ModbusTcpServer:
    def __init__(self, endpoint: SimulatedEndpoint) -> None:
        self.endpoint = endpoint
        self.server: asyncio.AbstractServer | None = None
        self.coils: dict[int, bool] = {}
        self.discrete_inputs: dict[int, bool] = {}
        self.holding_registers: dict[int, int] = {}
        self.input_registers: dict[int, int] = {}

    async def start(self) -> None:
        self.server = await asyncio.start_server(
            self._handle_client, self.endpoint.host, self.endpoint.port
        )
        sock = self.server.sockets[0]
        self.endpoint.port = int(sock.getsockname()[1])

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            with contextlib.suppress(Exception):
                await self.server.wait_closed()
            self.server = None

    def _sync_state(self) -> None:
        self.endpoint.state["holding_registers"] = {str(k): v for k, v in self.holding_registers.items()}
        self.endpoint.state["coils"] = {str(k): v for k, v in self.coils.items()}

    def _process_pdu(self, pdu: bytes) -> bytes:
        fc = pdu[0]
        if fc in (0x01, 0x02):  # Read Coils / Discrete Inputs
            start, qty = struct.unpack_from("!HH", pdu, 1)
            if not (1 <= qty <= 2000):
                return _exception_pdu(fc, 0x03)
            src = self.coils if fc == 0x01 else self.discrete_inputs
            byte_count = (qty + 7) // 8
            buf = bytearray(byte_count)
            for i in range(qty):
                if src.get(start + i, False):
                    buf[i // 8] |= 1 << (i % 8)
            return struct.pack("!BB", fc, byte_count) + bytes(buf)

        if fc in (0x03, 0x04):  # Read Holding / Input Registers
            start, qty = struct.unpack_from("!HH", pdu, 1)
            if not (1 <= qty <= 125):
                return _exception_pdu(fc, 0x03)
            src_reg = self.holding_registers if fc == 0x03 else self.input_registers
            vals = [int(src_reg.get(start + i, 0)) & 0xFFFF for i in range(qty)]
            return struct.pack("!BB", fc, qty * 2) + b"".join(struct.pack("!H", v) for v in vals)

        if fc == 0x05:  # Write Single Coil
            addr, raw_val = struct.unpack_from("!HH", pdu, 1)
            self.coils[addr] = raw_val == 0xFF00
            self._sync_state()
            return pdu[:5]

        if fc == 0x06:  # Write Single Holding Register
            addr, val = struct.unpack_from("!HH", pdu, 1)
            self.holding_registers[addr] = val
            self._sync_state()
            return pdu[:5]

        if fc == 0x10:  # Write Multiple Holding Registers
            start, qty, byte_count = struct.unpack_from("!HHB", pdu, 1)
            if byte_count != qty * 2 or len(pdu) < 6 + byte_count:
                return _exception_pdu(fc, 0x03)
            for i in range(qty):
                (val,) = struct.unpack_from("!H", pdu, 6 + i * 2)
                self.holding_registers[start + i] = val
            self._sync_state()
            return struct.pack("!BHH", fc, start, qty)

        return _exception_pdu(fc, 0x01)  # Illegal Function

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while self.endpoint.online:
                try:
                    mbap = await reader.readexactly(7)
                except asyncio.IncompleteReadError:
                    break
                tx_id, _proto_id, length, unit_id = struct.unpack("!HHHB", mbap)
                pdu = await reader.readexactly(max(0, length - 1))
                if not pdu:
                    break
                reply_pdu = self._process_pdu(pdu)
                writer.write(_mbap_reply(tx_id, unit_id, reply_pdu))
                await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


class ModbusSimulatorPack(BaseSimulatorPack):
    """Open-standard Modbus TCP server simulator pack."""

    pack_id = "modbus"
    display_name = "Modbus TCP PLC / Meter"
    category = "open_standard"
    default_enabled = True
    description = "Modbus TCP server supporting FC 0x01–0x06 and 0x10 for energy meters and HVAC PLCs."
    templates: dict[str, dict[str, Any]] = {
        "modbus_power_meter": {
            "label": "Modbus Power Meter",
            "protocol": "modbus_tcp",
            "holding_registers": {0: 120, 1: 425, 2: 60},
            "input_registers": {0: 1202, 1: 354},
            "coils": {0: True},
        },
        "modbus_hvac_plc": {
            "label": "Modbus HVAC Controller",
            "protocol": "modbus_tcp",
            "holding_registers": {0: 710, 1: 705, 2: 2},
            "input_registers": {0: 45},
            "coils": {0: True, 1: False},
        },
    }

    def __init__(self) -> None:
        super().__init__()
        self._servers: dict[str, _ModbusTcpServer] = {}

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
            raise ValueError(f"Unknown Modbus template: {template_id}")
        cfg = config or {}
        dev_id = str(cfg.get("device_id") or f"modbus_{uuid.uuid4().hex[:8]}")
        alloc = self._allocator.allocate(
            dev_id,
            "modbus",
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
            protocol="modbus_tcp",
            network_mode=alloc.network_mode,
            online=True,
            state={
                "unit_id": int(cfg.get("unit_id", 1)),
                "holding_registers": {},
                "coils": {},
            },
        )
        srv = _ModbusTcpServer(ep)
        srv.holding_registers = {int(k): int(v) for k, v in tmpl.get("holding_registers", {}).items()}
        srv.input_registers = {int(k): int(v) for k, v in tmpl.get("input_registers", {}).items()}
        srv.coils = {int(k): bool(v) for k, v in tmpl.get("coils", {}).items()}
        if isinstance(cfg.get("registers"), dict):
            srv.holding_registers.update({int(k): int(v) for k, v in cfg["registers"].items()})
        if isinstance(cfg.get("coils"), dict):
            srv.coils.update({int(k): bool(v) for k, v in cfg["coils"].items()})
        srv._sync_state()
        await srv.start()
        self._servers[dev_id] = srv
        self._devices[dev_id] = ep
        return ep

    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        srv = self._servers.get(device_id)
        if not srv:
            raise KeyError(f"Unknown Modbus device: {device_id}")
        if "online" in patch:
            srv.endpoint.online = bool(patch["online"])
        if isinstance(patch.get("holding_registers"), dict):
            for k, v in patch["holding_registers"].items():
                srv.holding_registers[int(k)] = int(v) & 0xFFFF
        if isinstance(patch.get("coils"), dict):
            for k, v in patch["coils"].items():
                srv.coils[int(k)] = bool(v)
        srv._sync_state()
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
        regs = payload.get("registers") or payload.get("holding_registers") or {}
        coils = payload.get("coils") or {}
        if not isinstance(regs, dict) and not isinstance(coils, dict):
            return 0
        if not self._servers:
            ep = await self.spawn_device("modbus_power_meter", "Snapshot Modbus Device")
            srv = self._servers[ep.device_id]
        else:
            srv = next(iter(self._servers.values()))
        count = 0
        if isinstance(regs, dict):
            for k, v in regs.items():
                srv.holding_registers[int(k)] = int(v) & 0xFFFF
                count += 1
        if isinstance(coils, dict):
            for k, v in coils.items():
                srv.coils[int(k)] = bool(v)
                count += 1
        srv._sync_state()
        return count
