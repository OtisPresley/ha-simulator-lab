"""Pure-Python asyncio SNMPv2c ASN.1/BER agent simulator pack."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from simulators.base import BaseSimulatorPack, NetworkAllocator, SimulatedEndpoint


def _ber_len(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _ber_tlv(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _ber_len(len(value)) + value


def _ber_read_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    tag = data[offset]
    offset += 1
    first_len = data[offset]
    offset += 1
    if first_len < 0x80:
        length = first_len
    else:
        num_bytes = first_len & 0x7F
        length = int.from_bytes(data[offset : offset + num_bytes], "big")
        offset += num_bytes
    return tag, data[offset : offset + length], offset + length


def _ber_int(value: int) -> bytes:
    if value == 0:
        return _ber_tlv(0x02, b"\x00")
    size = (value.bit_length() + 8) // 8
    return _ber_tlv(0x02, value.to_bytes(size, "big", signed=True))


def _ber_decode_int(raw: bytes) -> int:
    return int.from_bytes(raw, "big", signed=True) if raw else 0


def _ber_octet(value: str | bytes) -> bytes:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return _ber_tlv(0x04, raw)


def _ber_oid(oid_str: str) -> bytes:
    parts = [int(p) for p in oid_str.strip(".").split(".") if p]
    if len(parts) < 2:
        parts = [1, 3]
    out = bytearray([parts[0] * 40 + parts[1]])
    for num in parts[2:]:
        if num == 0:
            out.append(0)
        else:
            chunk = []
            while num > 0:
                chunk.append(num & 0x7F)
                num >>= 7
            chunk.reverse()
            for idx, b in enumerate(chunk):
                out.append(b | (0x80 if idx < len(chunk) - 1 else 0))
    return _ber_tlv(0x06, bytes(out))


def _ber_decode_oid(raw: bytes) -> str:
    if not raw:
        return ""
    first = raw[0]
    parts = [first // 40, first % 40]
    val = 0
    for byte in raw[1:]:
        val = (val << 7) | (byte & 0x7F)
        if not (byte & 0x80):
            parts.append(val)
            val = 0
    return ".".join(str(p) for p in parts)


def _oid_key(oid: str) -> tuple[int, ...]:
    return tuple(int(p) for p in oid.strip(".").split(".") if p)


def _encode_value(val: Any) -> bytes:
    if isinstance(val, int) and not isinstance(val, bool):
        return _ber_int(val)
    return _ber_octet(str(val))


def _decode_value(tag: int, raw: bytes) -> Any:
    if tag in (0x02, 0x41, 0x42, 0x43):
        return _ber_decode_int(raw)
    if tag == 0x04:
        return raw.decode("utf-8", errors="replace")
    return raw.hex()


def _build_snmpv2c_response(
    community: bytes,
    req_id: int,
    error_status: int,
    error_index: int,
    vbs: list[tuple[str, bytes]],
) -> bytes:
    vb_bytes = b"".join(_ber_tlv(0x30, _ber_oid(oid) + val_tlv) for oid, val_tlv in vbs)
    pdu_body = _ber_int(req_id) + _ber_int(error_status) + _ber_int(error_index) + _ber_tlv(0x30, vb_bytes)
    pdu = _ber_tlv(0xA2, pdu_body)  # GetResponse-PDU
    msg = _ber_int(1) + _ber_tlv(0x04, community) + pdu  # SNMPv2c = version 1
    return _ber_tlv(0x30, msg)


class _SnmpUdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, endpoint: SimulatedEndpoint, oid_table: dict[str, Any], started_at: float) -> None:
        self.endpoint = endpoint
        self.oid_table = oid_table
        self.started_at = started_at
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def _lookup_oid(self, oid: str) -> bytes:
        if oid == "1.3.6.1.2.1.1.3.0":
            ticks = int((time.monotonic() - self.started_at) * 100)
            return _ber_tlv(0x43, ticks.to_bytes(max(1, (ticks.bit_length() + 7) // 8), "big"))
        if oid in self.oid_table:
            return _encode_value(self.oid_table[oid])
        return _ber_tlv(0x80, b"")  # noSuchObject

    def _sorted_oids(self) -> list[str]:
        all_oids = set(self.oid_table) | {"1.3.6.1.2.1.1.3.0"}
        return sorted(all_oids, key=_oid_key)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self.endpoint.online or self.transport is None:
            return
        try:
            tag, msg_body, _ = _ber_read_tlv(data, 0)
            if tag != 0x30:
                return
            _, _ver_raw, off = _ber_read_tlv(msg_body, 0)
            _, comm_raw, off = _ber_read_tlv(msg_body, off)
            pdu_tag, pdu_body, _ = _ber_read_tlv(msg_body, off)

            _, req_raw, poff = _ber_read_tlv(pdu_body, 0)
            req_id = _ber_decode_int(req_raw)
            _, non_rep_raw, poff = _ber_read_tlv(pdu_body, poff)
            _, max_rep_raw, poff = _ber_read_tlv(pdu_body, poff)
            _, vbs_raw, _ = _ber_read_tlv(pdu_body, poff)

            req_vbs: list[tuple[str, int, bytes]] = []
            voff = 0
            while voff < len(vbs_raw):
                _, vb_body, voff = _ber_read_tlv(vbs_raw, voff)
                _, oid_raw, boff = _ber_read_tlv(vb_body, 0)
                vtag, vval, _ = _ber_read_tlv(vb_body, boff)
                req_vbs.append((_ber_decode_oid(oid_raw), vtag, vval))

            out_vbs: list[tuple[str, bytes]] = []
            sorted_oids = self._sorted_oids()

            if pdu_tag == 0xA0:  # GET
                for oid, _, _ in req_vbs:
                    out_vbs.append((oid, self._lookup_oid(oid)))
            elif pdu_tag == 0xA1:  # GETNEXT
                for oid, _, _ in req_vbs:
                    cur = _oid_key(oid)
                    nxt = next((cand for cand in sorted_oids if _oid_key(cand) > cur), None)
                    if nxt is None:
                        out_vbs.append((oid, _ber_tlv(0x82, b"")))  # endOfMibView
                    else:
                        out_vbs.append((nxt, self._lookup_oid(nxt)))
            elif pdu_tag == 0xA5:  # GETBULK
                non_rep = max(0, _ber_decode_int(non_rep_raw))
                max_rep = max(1, min(50, _ber_decode_int(max_rep_raw)))
                for oid, _, _ in req_vbs[:non_rep]:
                    cur = _oid_key(oid)
                    nxt = next((cand for cand in sorted_oids if _oid_key(cand) > cur), None)
                    out_vbs.append((nxt, self._lookup_oid(nxt)) if nxt else (oid, _ber_tlv(0x82, b"")))
                for oid, _, _ in req_vbs[non_rep:]:
                    cur = _oid_key(oid)
                    for _ in range(max_rep):
                        nxt = next((cand for cand in sorted_oids if _oid_key(cand) > cur), None)
                        if nxt is None:
                            out_vbs.append((oid, _ber_tlv(0x82, b"")))
                            break
                        out_vbs.append((nxt, self._lookup_oid(nxt)))
                        cur = _oid_key(nxt)
            elif pdu_tag == 0xA3:  # SET
                for oid, vtag, vval in req_vbs:
                    self.oid_table[oid] = _decode_value(vtag, vval)
                    out_vbs.append((oid, self._lookup_oid(oid)))
                self.endpoint.state["oid_count"] = len(self.oid_table)
            else:
                return

            reply = _build_snmpv2c_response(comm_raw, req_id, 0, 0, out_vbs)
            self.transport.sendto(reply, addr)
        except Exception:
            return


def _seed_switch_oids(name: str, descr: str, port_count: int) -> dict[str, Any]:
    oids: dict[str, Any] = {
        "1.3.6.1.2.1.1.1.0": descr,
        "1.3.6.1.2.1.1.5.0": name,
        "1.3.6.1.2.1.2.1.0": port_count,
    }
    for idx in range(1, port_count + 1):
        oids[f"1.3.6.1.2.1.2.2.1.2.{idx}"] = f"ge-1/0/{idx}"
        oids[f"1.3.6.1.2.1.2.2.1.7.{idx}"] = 1  # ifAdminStatus up
        oids[f"1.3.6.1.2.1.2.2.1.8.{idx}"] = 1  # ifOperStatus up
    return oids


class SnmpSimulatorPack(BaseSimulatorPack):
    """Open-standard SNMPv2c UDP agent simulator pack."""

    pack_id = "snmp"
    display_name = "SNMPv2c Switch / Gateway"
    category = "open_standard"
    default_enabled = True
    description = "Pure-Python SNMPv2c agent (GET/GETNEXT/GETBULK/SET) with managed switch and gateway MIB templates."
    templates: dict[str, dict[str, Any]] = {
        "managed_switch_8p": {
            "label": "8-Port Managed PoE Switch",
            "protocol": "snmp",
            "descr": "HA Simulator Lab 8-Port Managed Switch",
            "ports": 8,
        },
        "managed_switch_24p": {
            "label": "24-Port Managed PoE Switch",
            "protocol": "snmp",
            "descr": "HA Simulator Lab 24-Port Managed Switch",
            "ports": 24,
        },
        "network_gateway": {
            "label": "SNMP Network Gateway",
            "protocol": "snmp",
            "descr": "HA Simulator Lab Router / Firewall Gateway",
            "ports": 4,
        },
    }

    def __init__(self) -> None:
        super().__init__()
        self._agents: dict[str, tuple[asyncio.DatagramTransport, dict[str, Any]]] = {}

    async def start(self, allocator: NetworkAllocator, persist_dir: str | None = None) -> None:
        await super().start(allocator, persist_dir)

    async def stop(self) -> None:
        for dev_id in list(self._agents):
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
            raise ValueError(f"Unknown SNMP template: {template_id}")
        cfg = config or {}
        dev_id = str(cfg.get("device_id") or f"snmp_{uuid.uuid4().hex[:8]}")
        alloc = self._allocator.allocate(
            dev_id,
            "snmp",
            transport="udp",
            preferred_port=cfg.get("port"),
            preferred_host=cfg.get("host"),
        )
        dev_name = name or tmpl["label"]
        oid_table = _seed_switch_oids(dev_name, str(tmpl["descr"]), int(tmpl["ports"]))
        if isinstance(cfg.get("oids"), dict):
            oid_table.update({str(k): v for k, v in cfg["oids"].items()})

        ep = SimulatedEndpoint(
            device_id=dev_id,
            pack_id=self.pack_id,
            template_id=template_id,
            name=dev_name,
            host=alloc.host,
            port=alloc.port,
            protocol="snmp",
            network_mode=alloc.network_mode,
            online=True,
            state={"community": str(cfg.get("community") or "public"), "oid_count": len(oid_table)},
        )
        loop = asyncio.get_running_loop()
        started_at = time.monotonic()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _SnmpUdpProtocol(ep, oid_table, started_at),
            local_addr=(ep.host, ep.port),
        )
        sock = transport.get_extra_info("socket")
        if sock is not None:
            ep.port = int(sock.getsockname()[1])
        self._agents[dev_id] = (transport, oid_table)  # type: ignore[assignment]
        self._devices[dev_id] = ep
        return ep

    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        entry = self._agents.get(device_id)
        ep = self._devices.get(device_id)
        if not entry or not ep:
            raise KeyError(f"Unknown SNMP device: {device_id}")
        _transport, oid_table = entry
        if "online" in patch:
            ep.online = bool(patch["online"])
        if isinstance(patch.get("oids"), dict):
            oid_table.update({str(k): v for k, v in patch["oids"].items()})
            ep.state["oid_count"] = len(oid_table)
        return ep

    async def remove_device(self, device_id: str) -> bool:
        entry = self._agents.pop(device_id, None)
        self._devices.pop(device_id, None)
        if entry is not None:
            entry[0].close()
        if self._allocator is not None:
            self._allocator.release(device_id)
        return entry is not None

    async def load_snapshot(self, payload: dict[str, Any]) -> int:
        oids = payload.get("oids")
        if not isinstance(oids, dict) or not oids:
            return 0
        if not self._agents:
            ep = await self.spawn_device("managed_switch_8p", "Snapshot SNMP Switch")
            target_id = ep.device_id
        else:
            target_id = next(iter(self._agents))
        _transport, oid_table = self._agents[target_id]
        for k, v in oids.items():
            oid_table[str(k)] = v
        self._devices[target_id].state["oid_count"] = len(oid_table)
        return len(oids)
