"""Full-fidelity SNMPv1/v2c/v3 managed switch & gateway simulator pack.

Features:
- Typed bisect-indexed OID store supporting 150K+ OID ``.snmprec`` dumps.
- PySNMP v7 engine with SNMPv1/v2c communities and SNMPv3 USM (SHA/MD5 + AES/DES/noPriv)
  when ``pysnmp`` is installed, plus pure-Python BER SNMPv2c fallback otherwise.
- Rich synthetic IF-MIB/ifXTable, POWER-ETHERNET-MIB (PoE budget + per-port watts),
  HOST-RESOURCES-MIB / chassis health (CPU & temp), BRIDGE-MIB / Q-BRIDGE-MIB (FDB),
  LLDP-MIB neighbors, and IP-MIB ARP tables (100% synthetic, zero personal data).
- Live SET coupling: ``ifAdminStatus`` -> ``ifOperStatus`` and
  ``pethPsePortAdminEnable`` -> detection status, per-port mW draw & chassis budget.
- Monotonic live counters (``sysUpTime``, ``ifInOctets``/``ifOutOctets``, ``ifHC*``).
- Fault injection: online/offline silent packet drop, link faults, error counters,
  thermal/CPU spikes, and dynamic ARP/FDB injection/removal.
"""

from __future__ import annotations

import asyncio
import bisect
import hashlib
import logging
import re
import time
import uuid
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

from simulators.base import BaseSimulatorPack, NetworkAllocator, SimulatedEndpoint

_LOGGER = logging.getLogger(__name__)

# Silence upstream pysnmp 7.x / cryptography 50.x AES-CFB deprecation noise
warnings.filterwarnings(
    "ignore",
    message=r".*CFB.*",
    module=r"pysnmp\.proto\.secmod\..*",
)

# Optional PySNMP v7 backend for full SNMPv1/v2c + SNMPv3 USM support
try:
    from pysnmp.carrier.asyncio.dgram import udp as pysnmp_udp
    from pysnmp.entity import config as pysnmp_config
    from pysnmp.entity import engine as pysnmp_engine
    from pysnmp.entity.rfc3413 import cmdrsp as pysnmp_cmdrsp
    from pysnmp.entity.rfc3413 import context as pysnmp_context
    from pysnmp.proto.api import v2c as pysnmp_v2c
    from pysnmp.smi import instrum as pysnmp_instrum

    HAS_PYSNMP = True
except ImportError:  # pragma: no cover - fallback exercised only without pysnmp
    HAS_PYSNMP = False

OID_SYS_DESCR = (1, 3, 6, 1, 2, 1, 1, 1, 0)
OID_SYS_OBJECT_ID = (1, 3, 6, 1, 2, 1, 1, 2, 0)
OID_SYS_UPTIME = (1, 3, 6, 1, 2, 1, 1, 3, 0)
OID_SYS_CONTACT = (1, 3, 6, 1, 2, 1, 1, 4, 0)
OID_SYS_NAME = (1, 3, 6, 1, 2, 1, 1, 5, 0)
OID_SYS_LOCATION = (1, 3, 6, 1, 2, 1, 1, 6, 0)
OID_DELL_CPU = (1, 3, 6, 1, 4, 1, 674, 10895, 5000, 2, 6132, 1, 1, 1, 1, 4, 9, 0)
OID_DELL_TEMP_1 = (1, 3, 6, 1, 4, 1, 674, 10895, 5000, 2, 6132, 1, 1, 43, 1, 8, 1, 5, 1)
OID_HR_PROC_1 = (1, 3, 6, 1, 2, 1, 25, 3, 3, 1, 2, 1)
OID_POE_MAIN_POWER = (1, 3, 6, 1, 2, 1, 105, 1, 3, 1, 1, 2, 1)
OID_POE_MAIN_STATUS = (1, 3, 6, 1, 2, 1, 105, 1, 3, 1, 1, 3, 1)
OID_POE_MAIN_CONSUMED = (1, 3, 6, 1, 2, 1, 105, 1, 3, 1, 1, 4, 1)

_PFX_IF_ADMIN = (1, 3, 6, 1, 2, 1, 2, 2, 1, 7)
_PFX_IF_OPER = (1, 3, 6, 1, 2, 1, 2, 2, 1, 8)
_PFX_POE_ADMIN = (1, 3, 6, 1, 2, 1, 105, 1, 1, 1, 3)
_PFX_POE_DETECT = (1, 3, 6, 1, 2, 1, 105, 1, 1, 1, 6)
_PFX_POE_PRIO = (1, 3, 6, 1, 2, 1, 105, 1, 1, 1, 7)
_PFX_POE_MW = (1, 3, 6, 1, 2, 1, 105, 1, 1, 1, 15)
_PFX_DELL_POE_MW = (1, 3, 6, 1, 4, 1, 674, 10895, 5000, 2, 6132, 1, 1, 15, 1, 1, 1, 2)


# ---------------------------------------------------------------------------
# Pure-Python ASN.1 / BER helpers (kept public for tests & fallback mode)
# ---------------------------------------------------------------------------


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


def _ber_int(value: int, tag: int = 0x02) -> bytes:
    if value == 0:
        return _ber_tlv(tag, b"\x00")
    if tag == 0x02:
        size = (value.bit_length() + 8) // 8
        return _ber_tlv(tag, value.to_bytes(size, "big", signed=True))
    unsigned = max(0, value)
    size = max(1, (unsigned.bit_length() + 7) // 8)
    raw = unsigned.to_bytes(size, "big", signed=False)
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return _ber_tlv(tag, raw)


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


def _parse_oid_tuple(oid_str: str) -> tuple[int, ...]:
    return tuple(int(p) for p in oid_str.strip(".").split(".") if p)


def _format_oid_tuple(oid_t: tuple[int, ...]) -> str:
    return ".".join(str(p) for p in oid_t)


def _normalize_mac_bytes(mac_str: str) -> bytes:
    cleaned = re.sub(r"[^0-9a-fA-F]", "", str(mac_str))
    if len(cleaned) != 12:
        raise ValueError(f"Invalid MAC address: {mac_str}")
    return bytes.fromhex(cleaned)


def _encode_tagged_ber(tag: str, val: Any) -> bytes:
    if tag == "2":
        return _ber_int(int(val), 0x02)
    if tag == "4x":
        raw = bytes.fromhex(val) if isinstance(val, str) else bytes(val)
        return _ber_tlv(0x04, raw)
    if tag == "6":
        return _ber_oid(str(val))
    if tag == "64":
        octets = bytes(int(o) & 0xFF for o in str(val).split(".")[:4])
        return _ber_tlv(0x40, octets.ljust(4, b"\x00"))
    if tag == "65":
        return _ber_int(int(val) & 0xFFFFFFFF, 0x41)
    if tag == "66":
        return _ber_int(int(val) & 0xFFFFFFFF, 0x42)
    if tag == "67":
        return _ber_int(int(val) & 0xFFFFFFFF, 0x43)
    if tag == "70":
        return _ber_int(int(val) & 0xFFFFFFFFFFFFFFFF, 0x46)
    return _ber_octet(str(val) if not isinstance(val, bytes) else val)


def _decode_ber_to_tagged(tag: int, raw: bytes) -> tuple[str, Any]:
    if tag == 0x02:
        return "2", _ber_decode_int(raw)
    if tag == 0x41:
        return "65", int.from_bytes(raw, "big", signed=False) if raw else 0
    if tag == 0x42:
        return "66", int.from_bytes(raw, "big", signed=False) if raw else 0
    if tag == 0x43:
        return "67", int.from_bytes(raw, "big", signed=False) if raw else 0
    if tag == 0x46:
        return "70", int.from_bytes(raw, "big", signed=False) if raw else 0
    if tag == 0x40:
        return "64", ".".join(str(b) for b in raw[:4])
    if tag == 0x06:
        return "6", _ber_decode_oid(raw)
    return "4", raw.decode("utf-8", errors="replace")


def _build_snmpv2c_response(
    community: bytes,
    req_id: int,
    error_status: int,
    error_index: int,
    vbs: list[tuple[str, bytes]],
) -> bytes:
    vb_bytes = b"".join(_ber_tlv(0x30, _ber_oid(oid) + val_tlv) for oid, val_tlv in vbs)
    pdu_body = _ber_int(req_id) + _ber_int(error_status) + _ber_int(error_index) + _ber_tlv(0x30, vb_bytes)
    pdu = _ber_tlv(0xA2, pdu_body)
    msg = _ber_int(1) + _ber_tlv(0x04, community) + pdu
    return _ber_tlv(0x30, msg)


def _infer_tag_value(val: Any) -> tuple[str, Any]:
    if isinstance(val, tuple) and len(val) == 2 and isinstance(val[0], str):
        return val[0], val[1]
    if isinstance(val, bool):
        return "2", 1 if val else 2
    if isinstance(val, int):
        return "2", val
    if isinstance(val, bytes):
        return "4x", val.hex()
    return "4", str(val)


def _parse_snmprec_lines(text: str) -> dict[tuple[int, ...], tuple[str, Any]]:
    records: dict[tuple[int, ...], tuple[str, Any]] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|", 2)
        if len(parts) != 3:
            continue
        oid_s, tag, val_s = parts
        try:
            oid_t = _parse_oid_tuple(oid_s)
        except ValueError:
            continue
        if tag in ("2", "65", "66", "67", "70"):
            try:
                records[oid_t] = (tag, int(val_s))
            except ValueError:
                records[oid_t] = ("4", val_s)
        else:
            records[oid_t] = (tag, val_s)
    return records


def _synthetic_bridge_mac(dev_id: str, is_gateway: bool) -> str:
    """Return a deterministic unique locally-administered 12-hex MAC string."""
    prefix = "0210ff" if is_gateway else "021000"
    suffix = hashlib.md5(dev_id.encode("utf-8")).hexdigest()[:6]
    return f"{prefix}{suffix}"


def _format_mac_colon(mac_hex: str) -> str:
    cleaned = re.sub(r"[^0-9a-fA-F]", "", str(mac_hex)).lower()
    if len(cleaned) != 12:
        return ""
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))


def _seed_device_mib(
    name: str,
    descr: str,
    port_count: int,
    *,
    is_gateway: bool = False,
    poe_budget_w: int = 370,
    bridge_mac_hex: str | None = None,
    host_ip: str = "",
) -> dict[tuple[int, ...], tuple[str, Any]]:
    """Generate a rich synthetic switch or gateway MIB (zero personal data)."""
    bridge_hex = (
        re.sub(r"[^0-9a-fA-F]", "", bridge_mac_hex).lower().zfill(12)[:12]
        if bridge_mac_hex
        else ("020000009901" if is_gateway else "021000001000")
    )
    oids: dict[tuple[int, ...], tuple[str, Any]] = {
        OID_SYS_DESCR: ("4", descr),
        OID_SYS_OBJECT_ID: ("6", "1.3.6.1.4.1.8072.3.2.10" if is_gateway else "1.3.6.1.4.1.674.10895.3056"),
        OID_SYS_UPTIME: ("67", 1234500),
        OID_SYS_CONTACT: ("4", "lab-admin@example.invalid"),
        OID_SYS_NAME: ("4", name),
        OID_SYS_LOCATION: ("4", "Lab Rack"),
        (1, 3, 6, 1, 2, 1, 2, 1, 0): ("2", port_count),
        # IP-MIB ipForwarding: 1 = forwarding (router/gateway), 2 = notForwarding (L2 switch)
        (1, 3, 6, 1, 2, 1, 4, 1, 0): ("2", 1 if is_gateway else 2),
        # LLDP local system name
        (1, 0, 8802, 1, 1, 2, 1, 3, 3, 0): ("4", name),
        # Chassis health (HOST-RESOURCES CPU + Dell-compatible temp & CPU string)
        OID_HR_PROC_1: ("2", 14 if is_gateway else 18),
        OID_DELL_TEMP_1: ("2", 42 if is_gateway else 38),
        OID_DELL_CPU: ("4", "    5 Secs ( 18.00%)   60 Secs ( 16.50%)  300 Secs ( 15.20%)"),
    }

    # IP-MIB ipAdEntAddr for management IP (plus VLAN gateway IPs on routers)
    ip_list: list[str] = []
    if host_ip and host_ip not in ("0.0.0.0", "127.0.0.1"):
        ip_list.append(host_ip)
    if is_gateway:
        ip_list.extend(["10.250.1.1", "10.250.2.1"])
    for ip_str in ip_list:
        parts = ip_str.split(".")
        if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
            octets = tuple(int(p) for p in parts)
            oids[(1, 3, 6, 1, 2, 1, 4, 20, 1, 1, *octets)] = ("64", ip_str)

    total_poe_mw = 0
    for idx in range(1, port_count + 1):
        pname = f"eth{idx - 1}" if is_gateway else f"Gi1/0/{idx}"
        # Unique per-switch, per-port MAC derived from bridge_hex (zero cross-switch collisions)
        mac_hex = f"{bridge_hex[:10]}{idx:02x}"
        in_oct = 15000000 * idx
        out_oct = 24000000 * idx
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 1, idx)] = ("2", idx)  # ifIndex
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 2, idx)] = ("4", pname)  # ifDescr
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 3, idx)] = ("2", 6)  # ifType ethernetCsmacd
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 4, idx)] = ("2", 1500)  # ifMtu
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 5, idx)] = ("66", 1000000000)  # ifSpeed
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 6, idx)] = ("4x", mac_hex)  # ifPhysAddress
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 7, idx)] = ("2", 1)  # ifAdminStatus up
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 8, idx)] = ("2", 1)  # ifOperStatus up
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 10, idx)] = ("65", in_oct & 0xFFFFFFFF)  # ifInOctets
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 13, idx)] = ("65", 0)  # ifInDiscards
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 14, idx)] = ("65", 0)  # ifInErrors
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 16, idx)] = ("65", out_oct & 0xFFFFFFFF)  # ifOutOctets
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 19, idx)] = ("65", 0)  # ifOutDiscards
        oids[(1, 3, 6, 1, 2, 1, 2, 2, 1, 20, idx)] = ("65", 0)  # ifOutErrors
        # ifXTable
        oids[(1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 1, idx)] = ("4", pname)  # ifName
        oids[(1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 6, idx)] = ("70", in_oct)  # ifHCInOctets
        oids[(1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 10, idx)] = ("70", out_oct)  # ifHCOutOctets
        oids[(1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 15, idx)] = ("66", 1000)  # ifHighSpeed Mbps
        oids[(1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 18, idx)] = ("4", f"Lab Port {idx}")  # ifAlias

        if not is_gateway:
            # BRIDGE-MIB base port mapping
            oids[(1, 3, 6, 1, 2, 1, 17, 1, 4, 1, 2, idx)] = ("2", idx)
            # POWER-ETHERNET-MIB per-port PoE
            mw = 4200 if idx <= min(4, port_count) else 0
            total_poe_mw += mw
            oids[(1, 3, 6, 1, 2, 1, 105, 1, 1, 1, 3, 1, idx)] = ("2", 1)  # pethPsePortAdminEnable
            oids[(1, 3, 6, 1, 2, 1, 105, 1, 1, 1, 6, 1, idx)] = ("2", 3 if mw > 0 else 2)  # deliveringPower/searching
            oids[(1, 3, 6, 1, 2, 1, 105, 1, 1, 1, 7, 1, idx)] = ("2", 3)  # low priority
            oids[(1, 3, 6, 1, 2, 1, 105, 1, 1, 1, 15, 1, idx)] = ("2", mw)  # mW
            oids[(1, 3, 6, 1, 4, 1, 674, 10895, 5000, 2, 6132, 1, 1, 15, 1, 1, 1, 2, 1, idx)] = ("2", mw)

    if not is_gateway:
        oids[(1, 3, 6, 1, 2, 1, 17, 1, 1, 0)] = ("4x", bridge_hex)  # dot1dBaseBridgeAddress
        oids[OID_POE_MAIN_POWER] = ("66", poe_budget_w)
        oids[OID_POE_MAIN_STATUS] = ("2", 1)
        oids[OID_POE_MAIN_CONSUMED] = ("66", round(total_poe_mw / 1000))
    else:
        oids[(1, 3, 6, 1, 2, 1, 17, 1, 1, 0)] = ("4x", bridge_hex)  # dot1dBaseBridgeAddress
    return oids


# ---------------------------------------------------------------------------
# Bisect-indexed MIB state store (shared by PySNMP v7 & pure-Python fallback)
# ---------------------------------------------------------------------------


class SnmpMibStore:
    """Thread/loop-safe bisect-indexed SNMP MIB store with live SET coupling."""

    def __init__(
        self,
        endpoint: SimulatedEndpoint,
        initial_oids: dict[tuple[int, ...], tuple[str, Any]],
        *,
        on_port_change: Callable[[str, int, bool, bool], None] | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.on_port_change = on_port_change
        self.boot_mono = time.monotonic()
        self._initial_oids: dict[tuple[int, ...], tuple[str, Any]] = dict(initial_oids)
        self.store: dict[tuple[int, ...], tuple[str, Any]] = dict(initial_oids)
        self.keys: list[tuple[int, ...]] = sorted(self.store.keys())
        self.base_uptime = int(self.store.get(OID_SYS_UPTIME, ("67", 100000))[1])
        self.base_counters: dict[tuple[int, ...], tuple[str, int, int]] = {}
        self._index_dynamic_counters()
        self.sync_endpoint_state()

    def _index_dynamic_counters(self) -> None:
        self.base_counters.clear()
        prefixes = (
            ((1, 3, 6, 1, 2, 1, 2, 2, 1, 10), "65", 45000),
            ((1, 3, 6, 1, 2, 1, 2, 2, 1, 16), "65", 82000),
            ((1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 6), "70", 45000),
            ((1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 10), "70", 82000),
        )
        for pfx, tag, rate in prefixes:
            for k, (_, val) in self.iter_prefix(pfx):
                if len(k) == len(pfx) + 1:
                    try:
                        ival = int(val)
                    except (TypeError, ValueError):
                        continue
                    if ival > 0:
                        self.base_counters[k] = (tag, ival, rate + ((k[-1] * 17389) % 250000))

    def iter_prefix(self, pfx: tuple[int, ...]) -> list[tuple[tuple[int, ...], tuple[str, Any]]]:
        out: list[tuple[tuple[int, ...], tuple[str, Any]]] = []
        idx = bisect.bisect_left(self.keys, pfx)
        plen = len(pfx)
        while idx < len(self.keys):
            k = self.keys[idx]
            if k[:plen] != pfx:
                break
            out.append((k, self.store[k]))
            idx += 1
        return out

    def upsert(self, oid_t: tuple[int, ...], tag: str, val: Any) -> None:
        if oid_t not in self.store:
            bisect.insort(self.keys, oid_t)
        self.store[oid_t] = (tag, val)

    def delete(self, oid_t: tuple[int, ...]) -> None:
        if oid_t in self.store:
            del self.store[oid_t]
            idx = bisect.bisect_left(self.keys, oid_t)
            if idx < len(self.keys) and self.keys[idx] == oid_t:
                self.keys.pop(idx)

    def get_live(self, oid_t: tuple[int, ...]) -> tuple[str, Any] | None:
        if oid_t == OID_SYS_UPTIME:
            elapsed_ticks = int((time.monotonic() - self.boot_mono) * 100)
            return ("67", (self.base_uptime + elapsed_ticks) & 0xFFFFFFFF)
        if oid_t in self.base_counters:
            if_idx = oid_t[-1]
            oper = self.store.get((1, 3, 6, 1, 2, 1, 2, 2, 1, 8, if_idx))
            if oper is None or int(oper[1]) == 1:
                tag, base_val, byte_rate = self.base_counters[oid_t]
                delta = int((time.monotonic() - self.boot_mono) * byte_rate)
                mask = 0xFFFFFFFFFFFFFFFF if tag == "70" else 0xFFFFFFFF
                return (tag, (base_val + delta) & mask)
        return self.store.get(oid_t)

    def next_after(self, oid_t: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[str, Any]] | None:
        idx = bisect.bisect_right(self.keys, oid_t)
        if idx < len(self.keys):
            nxt = self.keys[idx]
            val = self.get_live(nxt)
            if val is not None:
                return nxt, val
        return None

    def _recalc_poe_budget(self) -> None:
        if OID_POE_MAIN_POWER not in self.store:
            return
        total_mw = sum(int(v) for _, (_, v) in self.iter_prefix(_PFX_POE_MW))
        self.upsert(OID_POE_MAIN_CONSUMED, "66", round(total_mw / 1000))

    def set_value(self, oid_t: tuple[int, ...], tag: str, val: Any, *, notify: bool = True) -> None:
        self.upsert(oid_t, tag, val)
        # Cascade 1: ifAdminStatus -> ifOperStatus
        if len(oid_t) == 11 and oid_t[:10] == _PFX_IF_ADMIN:
            if_idx = oid_t[10]
            admin_up = int(val) == 1
            self.upsert((*_PFX_IF_OPER, if_idx), "2", 1 if admin_up else 2)
            if notify and self.on_port_change:
                poe_up = self._is_port_poe_enabled(if_idx)
                self.on_port_change(self.endpoint.device_id, if_idx, admin_up, poe_up)
        # Cascade 2: pethPsePortAdminEnable -> detection status, mW draw & chassis budget
        elif len(oid_t) == 13 and oid_t[:11] == _PFX_POE_ADMIN:
            grp, port = oid_t[11], oid_t[12]
            enabled = int(val) == 1
            mw = 4200 if enabled else 0
            self.upsert((*_PFX_POE_DETECT, grp, port), "2", 3 if enabled else 1)
            for p_oid in ((*_PFX_POE_MW, grp, port), (*_PFX_DELL_POE_MW, grp, port)):
                if p_oid in self.store:
                    self.upsert(p_oid, "2", mw)
            self._recalc_poe_budget()
            if notify and self.on_port_change:
                admin_up = int(self.store.get((*_PFX_IF_ADMIN, port), ("2", 1))[1]) == 1
                self.on_port_change(self.endpoint.device_id, port, admin_up, enabled)
        self.sync_endpoint_state()

    def _is_port_poe_enabled(self, if_idx: int) -> bool:
        oid = (*_PFX_POE_ADMIN, 1, if_idx)
        return int(self.store.get(oid, ("2", 1))[1]) == 1

    def load_snmprec_text(self, text: str) -> int:
        parsed = _parse_snmprec_lines(text)
        for oid_t, (tag, val) in parsed.items():
            self.upsert(oid_t, tag, val)
        if OID_SYS_UPTIME in parsed:
            self.base_uptime = int(parsed[OID_SYS_UPTIME][1])
        self._index_dynamic_counters()
        self.sync_endpoint_state()
        return len(parsed)

    def inject_arp_fdb(self, mac: str, ip: str, if_index: int = 1, vlan: int = 10) -> None:
        self.inject_fdb_only(mac, if_index, vlan=vlan)
        if ip:
            self.inject_arp_only(mac, ip, if_index=if_index)
        self.sync_endpoint_state()

    def inject_arp_only(self, mac: str, ip: str, if_index: int = 1) -> None:
        mac_bytes = _normalize_mac_bytes(mac)
        mac_hex = mac_bytes.hex()
        ip_ints = tuple(int(o) for o in str(ip).split(".")[:4])
        if len(ip_ints) == 4:
            self.upsert((1, 3, 6, 1, 2, 1, 4, 22, 1, 2, int(if_index), *ip_ints), "4x", mac_hex)
            self.upsert((1, 3, 6, 1, 2, 1, 4, 22, 1, 3, int(if_index), *ip_ints), "64", str(ip))
            self.upsert((1, 3, 6, 1, 2, 1, 4, 22, 1, 4, int(if_index), *ip_ints), "2", 3)
            self.sync_endpoint_state()

    def inject_fdb_only(self, mac: str, if_index: int, vlan: int = 10) -> None:
        mac_bytes = _normalize_mac_bytes(mac)
        mac_hex = mac_bytes.hex()
        mac_ints = tuple(mac_bytes)
        self.upsert((1, 3, 6, 1, 2, 1, 17, 4, 3, 1, 1, *mac_ints), "4x", mac_hex)
        self.upsert((1, 3, 6, 1, 2, 1, 17, 4, 3, 1, 2, *mac_ints), "2", int(if_index))
        self.upsert((1, 3, 6, 1, 2, 1, 17, 4, 3, 1, 3, *mac_ints), "2", 3)
        self.upsert((1, 3, 6, 1, 2, 1, 17, 7, 1, 2, 2, 1, 2, int(vlan), *mac_ints), "2", int(if_index))
        self.sync_endpoint_state()

    def remove_fdb_only(self, mac: str) -> None:
        mac_ints = tuple(_normalize_mac_bytes(mac))
        changed = False
        for k in list(self.keys):
            if (
                k[:11]
                in (
                    (1, 3, 6, 1, 2, 1, 17, 4, 3, 1, 1),
                    (1, 3, 6, 1, 2, 1, 17, 4, 3, 1, 2),
                    (1, 3, 6, 1, 2, 1, 17, 4, 3, 1, 3),
                )
                and k[11:] == mac_ints
            ):
                self.delete(k)
                changed = True
            elif k[:13] == (1, 3, 6, 1, 2, 1, 17, 7, 1, 2, 2, 1, 2) and k[14:] == mac_ints:
                self.delete(k)
                changed = True
        if changed:
            self.sync_endpoint_state()

    def get_port_macs(self, if_index: int) -> list[str]:
        target = int(if_index)
        macs: set[str] = set()
        for k, (_, val) in self.iter_prefix((1, 3, 6, 1, 2, 1, 17, 4, 3, 1, 2)):
            if len(k) == 17 and int(val) == target:
                macs.add(":".join(f"{b:02x}" for b in k[11:17]))
        for k, (_, val) in self.iter_prefix((1, 3, 6, 1, 2, 1, 17, 7, 1, 2, 2, 1, 2)):
            if len(k) == 20 and int(val) == target:
                macs.add(":".join(f"{b:02x}" for b in k[14:20]))
        return sorted(macs)

    def get_down_port_macs(self) -> set[str]:
        down: set[str] = set()
        for k, (_, val) in self.iter_prefix(_PFX_IF_OPER):
            if len(k) == 11 and int(val) != 1:
                down.update(self.get_port_macs(k[10]))
        return down

    def get_arp_table(self) -> dict[str, str]:
        """Return mapping of lowercase colon-separated MAC -> IPv4 address."""
        arp: dict[str, str] = {}
        for k, (_, val) in self.iter_prefix((1, 3, 6, 1, 2, 1, 4, 22, 1, 2)):
            if len(k) == 15:
                mac = _format_mac_colon(str(val))
                ip_str = ".".join(str(o) for o in k[11:15])
                if mac:
                    arp[mac] = ip_str
        return arp

    def set_lldp_neighbor(
        self,
        local_port: int,
        remote_sys_name: str,
        remote_chassis_mac: str,
        remote_port_id: str,
        remote_port_desc: str = "",
        *,
        sys_cap_hex: str = "2000",
    ) -> None:
        """Upsert an LLDP-MIB remote neighbor entry on ``local_port``."""
        pidx = int(local_port)
        mac_hex = _normalize_mac_bytes(remote_chassis_mac).hex()
        local_name = str(
            self.store.get((1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 1, pidx), ("4", f"Gi1/0/{pidx}"))[1]
        )
        local_desc = str(
            self.store.get((1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 18, pidx), ("4", f"Lab Port {pidx}"))[1]
        )
        sys_name = str(self.store.get(OID_SYS_NAME, ("4", self.endpoint.name))[1])
        cap_clean = re.sub(r"[^0-9a-fA-F]", "", str(sys_cap_hex or "2000")).lower().ljust(4, "0")[:4]
        self.upsert((1, 0, 8802, 1, 1, 2, 1, 3, 3, 0), "4", sys_name)
        self.upsert((1, 0, 8802, 1, 1, 2, 1, 3, 7, 1, 3, pidx), "4", local_name)
        self.upsert((1, 0, 8802, 1, 1, 2, 1, 3, 7, 1, 4, pidx), "4", local_desc)
        self.upsert((1, 0, 8802, 1, 1, 2, 1, 4, 1, 1, 5, 100, pidx, 1), "4x", mac_hex)
        self.upsert((1, 0, 8802, 1, 1, 2, 1, 4, 1, 1, 7, 100, pidx, 1), "4", str(remote_port_id))
        self.upsert(
            (1, 0, 8802, 1, 1, 2, 1, 4, 1, 1, 8, 100, pidx, 1),
            "4",
            str(remote_port_desc or remote_port_id),
        )
        self.upsert((1, 0, 8802, 1, 1, 2, 1, 4, 1, 1, 9, 100, pidx, 1), "4", str(remote_sys_name))
        # lldpRemSysCapEnabled: 2000=bridge, 2800=bridge+router, 3000=bridge+WLAN AP (bit 0x10)
        self.upsert((1, 0, 8802, 1, 1, 2, 1, 4, 1, 1, 12, 100, pidx, 1), "4x", cap_clean)
        self.sync_endpoint_state()

    def remove_lldp_neighbor(self, local_port: int) -> None:
        """Delete any LLDP-MIB remote neighbor entry on ``local_port``."""
        pidx = int(local_port)
        changed = False
        for col in (5, 7, 8, 9, 12):
            oid = (1, 0, 8802, 1, 1, 2, 1, 4, 1, 1, col, 100, pidx, 1)
            if oid in self.store:
                self.delete(oid)
                changed = True
        if changed:
            self.sync_endpoint_state()

    def get_lldp_neighbors(self) -> dict[int, dict[str, str]]:
        """Return LLDP-MIB remote neighbors keyed by local port index."""
        neighbors: dict[int, dict[str, str]] = {}
        col_map = {
            5: "chassis_mac",
            7: "port_id",
            8: "port_desc",
            9: "sys_name",
            12: "sys_cap_hex",
        }
        for col, field in col_map.items():
            pfx = (1, 0, 8802, 1, 1, 2, 1, 4, 1, 1, col)
            for k, (tag, val) in self.iter_prefix(pfx):
                if len(k) == 14:
                    pidx = int(k[12])
                    rec = neighbors.setdefault(pidx, {})
                    if field == "chassis_mac" and tag == "4x":
                        rec[field] = _format_mac_colon(str(val))
                    else:
                        rec[field] = str(val)
        return neighbors

    def reset_to_initial(self) -> None:
        self.store = dict(self._initial_oids)
        self.keys = sorted(self.store.keys())
        self.base_uptime = int(self.store.get(OID_SYS_UPTIME, ("67", 100000))[1])
        self._index_dynamic_counters()
        self.endpoint.online = True
        self.sync_endpoint_state()

    def remove_arp_fdb(self, mac: str | None = None, ip: str | None = None) -> None:
        if mac:
            self.remove_fdb_only(mac)
        if ip:
            ip_ints = tuple(int(o) for o in str(ip).split(".")[:4])
            for k in list(self.keys):
                if (
                    k[:10]
                    in (
                        (1, 3, 6, 1, 2, 1, 4, 22, 1, 2),
                        (1, 3, 6, 1, 2, 1, 4, 22, 1, 3),
                        (1, 3, 6, 1, 2, 1, 4, 22, 1, 4),
                    )
                    and k[11:] == ip_ints
                ):
                    self.delete(k)
        self.sync_endpoint_state()

    def get_ports_summary(self, max_ports: int = 64) -> list[dict[str, Any]]:
        name_rows = self.iter_prefix((1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 1))
        if not name_rows:
            name_rows = self.iter_prefix((1, 3, 6, 1, 2, 1, 2, 2, 1, 2))
        lldp_neighbors = self.get_lldp_neighbors()
        ports: list[dict[str, Any]] = []
        for k, (_, pname) in name_rows:
            if_idx = k[-1]
            admin_up = int(self.store.get((*_PFX_IF_ADMIN, if_idx), ("2", 1))[1]) == 1
            oper_up = int(self.store.get((*_PFX_IF_OPER, if_idx), ("2", 1))[1]) == 1
            poe_supported = (*_PFX_POE_ADMIN, 1, if_idx) in self.store
            poe_enabled = self._is_port_poe_enabled(if_idx) if poe_supported else False
            poe_mw = int(self.store.get((*_PFX_POE_MW, 1, if_idx), ("2", 0))[1]) if poe_supported else 0
            ports.append(
                {
                    "if_index": if_idx,
                    "name": str(pname),
                    "alias": str(self.store.get((1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 18, if_idx), ("4", ""))[1]),
                    "admin_up": admin_up,
                    "oper_up": oper_up,
                    "link_fault": admin_up and not oper_up,
                    "poe_supported": poe_supported,
                    "poe_enabled": poe_enabled,
                    "poe_mw": poe_mw,
                    "in_errors": int(self.store.get((1, 3, 6, 1, 2, 1, 2, 2, 1, 14, if_idx), ("65", 0))[1]),
                    "out_errors": int(self.store.get((1, 3, 6, 1, 2, 1, 2, 2, 1, 20, if_idx), ("65", 0))[1]),
                    "in_discards": int(self.store.get((1, 3, 6, 1, 2, 1, 2, 2, 1, 13, if_idx), ("65", 0))[1]),
                    "out_discards": int(self.store.get((1, 3, 6, 1, 2, 1, 2, 2, 1, 19, if_idx), ("65", 0))[1]),
                    "macs": self.get_port_macs(if_idx),
                    "lldp_neighbor": lldp_neighbors.get(if_idx),
                }
            )
            if len(ports) >= max_ports:
                break
        return ports

    def sync_endpoint_state(self) -> None:
        self.endpoint.state.update(
            {
                "oid_count": len(self.keys),
                "sys_name": str(self.store.get(OID_SYS_NAME, ("4", self.endpoint.name))[1]),
                "cpu_pct": float(self.store.get(OID_HR_PROC_1, ("2", 0))[1]),
                "temp_c": int(self.store.get(OID_DELL_TEMP_1, ("2", 0))[1]),
                "poe_budget_w": int(self.store.get(OID_POE_MAIN_POWER, ("66", 0))[1]),
                "poe_used_w": int(self.store.get(OID_POE_MAIN_CONSUMED, ("66", 0))[1]),
                "ports": self.get_ports_summary(),
            }
        )


# ---------------------------------------------------------------------------
# PySNMP v7 backend (SNMPv1/v2c + SNMPv3 USM)
# ---------------------------------------------------------------------------

if HAS_PYSNMP:

    def _to_pysnmp_val(tag: str, val: Any) -> Any:
        try:
            if tag == "2":
                return pysnmp_v2c.Integer32(int(val))
            if tag == "4":
                raw = val if isinstance(val, bytes) else str(val).encode("utf-8", errors="replace")
                return pysnmp_v2c.OctetString(raw)
            if tag == "4x":
                raw = bytes.fromhex(val) if isinstance(val, str) else bytes(val)
                return pysnmp_v2c.OctetString(raw)
            if tag == "6":
                return pysnmp_v2c.ObjectIdentifier(str(val).strip("."))
            if tag == "64":
                return pysnmp_v2c.IpAddress(str(val))
            if tag == "65":
                return pysnmp_v2c.Counter32(int(val) & 0xFFFFFFFF)
            if tag == "66":
                return pysnmp_v2c.Gauge32(int(val) & 0xFFFFFFFF)
            if tag == "67":
                return pysnmp_v2c.TimeTicks(int(val) & 0xFFFFFFFF)
            if tag == "70":
                return pysnmp_v2c.Counter64(int(val) & 0xFFFFFFFFFFFFFFFF)
        except Exception:
            pass
        return pysnmp_v2c.OctetString(str(val).encode("utf-8", errors="replace"))

    def _from_pysnmp_val(val: Any) -> tuple[str, Any]:
        cls_name = type(val).__name__
        if "IpAddress" in cls_name:
            return "64", val.prettyPrint()
        if "Counter64" in cls_name:
            return "70", int(val)
        if "Counter32" in cls_name:
            return "65", int(val)
        if "Gauge" in cls_name:
            return "66", int(val)
        if "TimeTicks" in cls_name:
            return "67", int(val)
        if "Int" in cls_name:
            return "2", int(val)
        if "ObjectIdentifier" in cls_name:
            return "6", str(val).strip(".")
        if hasattr(val, "asOctets"):
            raw = val.asOctets()
            try:
                decoded = raw.decode("utf-8")
                if all(32 <= ord(ch) < 127 for ch in decoded):
                    return "4", decoded
            except UnicodeDecodeError:
                pass
            return "4x", raw.hex()
        return "4", str(val)

    class _FaultInjectableUdpTransport(pysnmp_udp.UdpTransport):
        def __init__(self, mib: SnmpMibStore) -> None:
            super().__init__()
            self._mib = mib

        def datagram_received(self, datagram: bytes, transport_address: tuple[str, int]) -> None:
            if not self._mib.endpoint.online:
                return
            super().datagram_received(datagram, transport_address)

    class _BisectMibInstrum(pysnmp_instrum.AbstractMibInstrumController):
        def __init__(self, mib: SnmpMibStore) -> None:
            self._mib = mib

        def read_variables(self, *varBinds, **context):
            rsp = []
            for oid, _ in varBinds:
                oid_t = tuple(oid)
                item = self._mib.get_live(oid_t)
                if item is not None:
                    rsp.append((pysnmp_v2c.ObjectIdentifier(oid_t), _to_pysnmp_val(item[0], item[1])))
                else:
                    rsp.append((oid, pysnmp_v2c.NoSuchInstance()))
            return rsp

        def read_next_variables(self, *varBinds, **context):
            rsp = []
            for oid, _ in varBinds:
                nxt = self._mib.next_after(tuple(oid))
                if nxt is not None:
                    rsp.append((pysnmp_v2c.ObjectIdentifier(nxt[0]), _to_pysnmp_val(nxt[1][0], nxt[1][1])))
                else:
                    rsp.append((oid, pysnmp_v2c.EndOfMibView()))
            return rsp

        def write_variables(self, *varBinds, **context):
            rsp = []
            for oid, val in varBinds:
                oid_t = tuple(oid)
                tag, pyval = _from_pysnmp_val(val)
                self._mib.set_value(oid_t, tag, pyval)
                rsp.append((pysnmp_v2c.ObjectIdentifier(oid_t), val))
            return rsp

    def _start_pysnmp_agent(
        mib: SnmpMibStore,
        community: str,
        v3_user: str,
        v3_auth_key: str,
        v3_priv_key: str,
    ) -> Any:
        eng = pysnmp_engine.SnmpEngine()
        transport = _FaultInjectableUdpTransport(mib).open_server_mode((mib.endpoint.host, mib.endpoint.port))
        pysnmp_config.add_transport(eng, pysnmp_udp.DOMAIN_NAME, transport)

        for idx, comm in enumerate({community, "public", "private"}):
            sec_name = f"comm-{idx}"
            pysnmp_config.add_v1_system(eng, sec_name, comm)
            for sec_model in (1, 2):
                pysnmp_config.add_vacm_user(eng, sec_model, sec_name, "noAuthNoPriv", (1,), (1,), (1,))

        sha = pysnmp_config.USM_AUTH_HMAC96_SHA
        md5 = pysnmp_config.USM_AUTH_HMAC96_MD5
        aes = pysnmp_config.USM_PRIV_CFB128_AES
        des = pysnmp_config.USM_PRIV_CBC56_DES
        v3_profiles = [
            (v3_user, sha, v3_auth_key, aes, v3_priv_key),
            ("snmpv3user", sha, v3_auth_key, aes, v3_priv_key),
            (f"{v3_user}_des", sha, v3_auth_key, des, v3_priv_key),
            (f"{v3_user}_md5", md5, v3_auth_key, des, v3_priv_key),
        ]
        for uname, auth_p, auth_k, priv_p, priv_k in v3_profiles:
            pysnmp_config.add_v3_user(eng, uname, auth_p, auth_k, priv_p, priv_k)
            pysnmp_config.add_vacm_user(eng, 3, uname, "authPriv", (1,), (1,), (1,))
            pysnmp_config.add_vacm_user(eng, 3, uname, "authNoPriv", (1,), (1,), (1,))
        auth_only_user = f"{v3_user}_auth"
        pysnmp_config.add_v3_user(eng, auth_only_user, sha, v3_auth_key)
        pysnmp_config.add_vacm_user(eng, 3, auth_only_user, "authNoPriv", (1,), (1,), (1,))
        noauth_user = f"{v3_user}_noauth"
        pysnmp_config.add_v3_user(eng, noauth_user)
        pysnmp_config.add_vacm_user(eng, 3, noauth_user, "noAuthNoPriv", (1,), (1,), (1,))

        snmp_ctx = pysnmp_context.SnmpContext(eng)
        snmp_ctx.context_names[b""] = _BisectMibInstrum(mib)
        pysnmp_cmdrsp.GetCommandResponder(eng, snmp_ctx)
        pysnmp_cmdrsp.NextCommandResponder(eng, snmp_ctx)
        pysnmp_cmdrsp.BulkCommandResponder(eng, snmp_ctx)
        pysnmp_cmdrsp.SetCommandResponder(eng, snmp_ctx)
        return eng

    def _stop_pysnmp_agent(eng: Any) -> None:
        disp = getattr(eng, "transport_dispatcher", None) or getattr(eng, "transportDispatcher", None)
        if disp is not None:
            fn = getattr(disp, "close_dispatcher", None) or getattr(disp, "closeDispatcher", None)
            if fn is not None:
                fn()


# ---------------------------------------------------------------------------
# Pure-Python BER SNMPv2c UDP fallback (used when pysnmp is absent)
# ---------------------------------------------------------------------------


class _SnmpFallbackUdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, mib: SnmpMibStore) -> None:
        self.mib = mib
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def _lookup(self, oid_t: tuple[int, ...]) -> bytes:
        item = self.mib.get_live(oid_t)
        if item is None:
            return _ber_tlv(0x80, b"")
        return _encode_tagged_ber(item[0], item[1])

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self.mib.endpoint.online or self.transport is None:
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

            req_vbs: list[tuple[tuple[int, ...], int, bytes]] = []
            voff = 0
            while voff < len(vbs_raw):
                _, vb_body, voff = _ber_read_tlv(vbs_raw, voff)
                _, oid_raw, boff = _ber_read_tlv(vb_body, 0)
                vtag, vval, _ = _ber_read_tlv(vb_body, boff)
                req_vbs.append((_parse_oid_tuple(_ber_decode_oid(oid_raw)), vtag, vval))

            out_vbs: list[tuple[str, bytes]] = []
            if pdu_tag == 0xA0:  # GET
                for oid_t, _, _ in req_vbs:
                    out_vbs.append((_format_oid_tuple(oid_t), self._lookup(oid_t)))
            elif pdu_tag == 0xA1:  # GETNEXT
                for oid_t, _, _ in req_vbs:
                    nxt = self.mib.next_after(oid_t)
                    out_vbs.append(
                        (_format_oid_tuple(nxt[0]), _encode_tagged_ber(nxt[1][0], nxt[1][1]))
                        if nxt
                        else (_format_oid_tuple(oid_t), _ber_tlv(0x82, b""))
                    )
            elif pdu_tag == 0xA5:  # GETBULK
                non_rep = max(0, _ber_decode_int(non_rep_raw))
                max_rep = max(1, min(50, _ber_decode_int(max_rep_raw)))
                for oid_t, _, _ in req_vbs[:non_rep]:
                    nxt = self.mib.next_after(oid_t)
                    out_vbs.append(
                        (_format_oid_tuple(nxt[0]), _encode_tagged_ber(nxt[1][0], nxt[1][1]))
                        if nxt
                        else (_format_oid_tuple(oid_t), _ber_tlv(0x82, b""))
                    )
                for oid_t, _, _ in req_vbs[non_rep:]:
                    cur = oid_t
                    for _ in range(max_rep):
                        nxt = self.mib.next_after(cur)
                        if not nxt:
                            out_vbs.append((_format_oid_tuple(cur), _ber_tlv(0x82, b"")))
                            break
                        out_vbs.append((_format_oid_tuple(nxt[0]), _encode_tagged_ber(nxt[1][0], nxt[1][1])))
                        cur = nxt[0]
            elif pdu_tag == 0xA3:  # SET
                for oid_t, vtag, vval in req_vbs:
                    stag, sval = _decode_ber_to_tagged(vtag, vval)
                    self.mib.set_value(oid_t, stag, sval)
                    out_vbs.append((_format_oid_tuple(oid_t), self._lookup(oid_t)))
            else:
                return
            self.transport.sendto(_build_snmpv2c_response(comm_raw, req_id, 0, 0, out_vbs), addr)
        except Exception:
            return


# ---------------------------------------------------------------------------
# Pack implementation
# ---------------------------------------------------------------------------


class SnmpSimulatorPack(BaseSimulatorPack):
    """Open-standard SNMPv1/v2c/v3 managed switch & gateway simulator pack."""

    pack_id = "snmp"
    display_name = "SNMPv2c/v3 Switch & Gateway"
    category = "open_standard"
    default_enabled = True
    description = (
        "Stateful SNMPv1/v2c/v3 agent with .snmprec replay, IF-MIB/ifXTable, PoE budgets, "
        "LLDP/Bridge/ARP tables, health metrics, and fault injection."
    )
    templates: dict[str, dict[str, Any]] = {
        "managed_switch_8p": {
            "label": "8-Port Managed PoE Switch",
            "protocol": "snmp",
            "descr": "HA Simulator Lab 8-Port Managed PoE Switch",
            "ports": 8,
            "poe_budget_w": 130,
            "is_gateway": False,
        },
        "managed_switch_24p": {
            "label": "24-Port Managed PoE Switch",
            "protocol": "snmp",
            "descr": "HA Simulator Lab 24-Port Managed PoE Switch",
            "ports": 24,
            "poe_budget_w": 370,
            "is_gateway": False,
        },
        "managed_switch_48p": {
            "label": "48-Port Managed PoE Switch",
            "protocol": "snmp",
            "descr": "HA Simulator Lab 48-Port Managed PoE Switch",
            "ports": 48,
            "poe_budget_w": 740,
            "is_gateway": False,
        },
        "network_gateway": {
            "label": "SNMP Network Gateway",
            "protocol": "snmp",
            "descr": "HA Simulator Lab Router / Firewall Gateway",
            "ports": 4,
            "poe_budget_w": 0,
            "is_gateway": True,
        },
    }

    def __init__(self, on_port_change: Callable[[str, int, bool, bool], None] | None = None) -> None:
        super().__init__()
        self._on_port_change = on_port_change
        self._agents: dict[str, tuple[str, Any, SnmpMibStore]] = {}

    async def start(self, allocator: NetworkAllocator, persist_dir: str | None = None) -> None:
        await super().start(allocator, persist_dir)

    async def stop(self) -> None:
        for dev_id in list(self._agents):
            await self.remove_device(dev_id)
        self._running = False

    def set_port_change_callback(self, cb: Callable[[str, int, bool, bool], None] | None) -> None:
        self._on_port_change = cb
        for _, _, mib in self._agents.values():
            mib.on_port_change = cb

    def get_all_mibs(self) -> dict[str, SnmpMibStore]:
        return {dev_id: entry[2] for dev_id, entry in self._agents.items()}

    def get_mib(self, device_id: str) -> SnmpMibStore | None:
        entry = self._agents.get(device_id)
        return entry[2] if entry else None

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
        community = str(cfg.get("community") or "public")
        v3_user = str(cfg.get("v3_user") or "simadmin")
        v3_auth_key = str(cfg.get("v3_auth_key") or "simauthpass123")
        v3_priv_key = str(cfg.get("v3_priv_key") or "simprivpass123")
        bridge_mac_hex = _synthetic_bridge_mac(dev_id, bool(tmpl.get("is_gateway", False)))

        initial_oids = _seed_device_mib(
            dev_name,
            str(tmpl["descr"]),
            int(tmpl["ports"]),
            is_gateway=bool(tmpl.get("is_gateway", False)),
            poe_budget_w=int(tmpl.get("poe_budget_w", 0)),
            bridge_mac_hex=bridge_mac_hex,
            host_ip=alloc.host,
        )
        snmprec_path = cfg.get("snmprec_path")
        if snmprec_path and Path(str(snmprec_path)).is_file():
            initial_oids.update(_parse_snmprec_lines(Path(str(snmprec_path)).read_text(encoding="utf-8")))
        if isinstance(cfg.get("snmprec"), str):
            initial_oids.update(_parse_snmprec_lines(cfg["snmprec"]))
        if isinstance(cfg.get("oids"), dict):
            for k, v in cfg["oids"].items():
                initial_oids[_parse_oid_tuple(str(k))] = _infer_tag_value(v)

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
            state={
                "community": community,
                "v3_enabled": HAS_PYSNMP,
                "v3_user": v3_user,
                "v3_auth_protocol": "SHA",
                "v3_auth_key": v3_auth_key,
                "v3_priv_protocol": "AES",
                "v3_priv_key": v3_priv_key,
                "v3_security_level": "authPriv",
                "v3_aliases": [
                    "snmpv3user",
                    f"{v3_user}_des",
                    f"{v3_user}_md5",
                    f"{v3_user}_auth",
                    f"{v3_user}_noauth",
                ],
                "bridge_mac": _format_mac_colon(bridge_mac_hex),
            },
        )
        mib = SnmpMibStore(ep, initial_oids, on_port_change=self._on_port_change)

        if HAS_PYSNMP:
            eng = _start_pysnmp_agent(mib, community, v3_user, v3_auth_key, v3_priv_key)
            self._agents[dev_id] = ("pysnmp", eng, mib)
        else:  # pragma: no cover - fallback when pysnmp absent
            loop = asyncio.get_running_loop()
            transport, _ = await loop.create_datagram_endpoint(
                lambda: _SnmpFallbackUdpProtocol(mib),
                local_addr=(ep.host, ep.port),
            )
            sock = transport.get_extra_info("socket")
            if sock is not None:
                ep.port = int(sock.getsockname()[1])
            self._agents[dev_id] = ("fallback", transport, mib)

        self._devices[dev_id] = ep
        return ep

    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        entry = self._agents.get(device_id)
        ep = self._devices.get(device_id)
        if not entry or not ep:
            raise KeyError(f"Unknown SNMP device: {device_id}")
        mib = entry[2]
        if patch.get("reset"):
            mib.reset_to_initial()
        if "online" in patch:
            ep.online = bool(patch["online"])
        if "sys_name" in patch and patch["sys_name"] is not None:
            mib.set_value(OID_SYS_NAME, "4", str(patch["sys_name"]), notify=False)
        if "sys_location" in patch and patch["sys_location"] is not None:
            mib.set_value(OID_SYS_LOCATION, "4", str(patch["sys_location"]), notify=False)
        if "cpu_pct" in patch and patch["cpu_pct"] is not None:
            pct = max(0.0, min(100.0, float(patch["cpu_pct"])))
            mib.set_value(OID_HR_PROC_1, "2", int(round(pct)), notify=False)
            mib.set_value(
                OID_DELL_CPU,
                "4",
                f"    5 Secs ( {pct:.2f}%)   60 Secs ( {pct:.2f}%)  300 Secs ( {pct:.2f}%)",
                notify=False,
            )
        if "temp_c" in patch and patch["temp_c"] is not None:
            mib.set_value(OID_DELL_TEMP_1, "2", int(patch["temp_c"]), notify=False)
        if isinstance(patch.get("port"), dict):
            pc = patch["port"]
            if_idx = int(pc["if_index"])
            if "admin_up" in pc:
                mib.set_value((*_PFX_IF_ADMIN, if_idx), "2", 1 if pc["admin_up"] else 2)
            if "oper_up" in pc:
                mib.set_value((*_PFX_IF_OPER, if_idx), "2", 1 if pc["oper_up"] else 2, notify=False)
                if self._on_port_change:
                    admin_up = int(mib.store.get((*_PFX_IF_ADMIN, if_idx), ("2", 1))[1]) == 1
                    oper_flag = admin_up and bool(pc["oper_up"])
                    self._on_port_change(device_id, if_idx, oper_flag, mib._is_port_poe_enabled(if_idx))
            if "poe_enabled" in pc:
                mib.set_value((*_PFX_POE_ADMIN, 1, if_idx), "2", 1 if pc["poe_enabled"] else 2)
            if "poe_mw" in pc:
                mw = max(0, int(pc["poe_mw"]))
                mib.upsert((*_PFX_POE_MW, 1, if_idx), "2", mw)
                mib.upsert((*_PFX_DELL_POE_MW, 1, if_idx), "2", mw)
                mib._recalc_poe_budget()
            if "alias" in pc:
                mib.upsert((1, 3, 6, 1, 2, 1, 31, 1, 1, 1, 18, if_idx), "4", str(pc["alias"]))
            if "inject_errors" in pc:
                burst = max(0, int(pc["inject_errors"]))
                if burst > 0:
                    cur_in = int(mib.store.get((1, 3, 6, 1, 2, 1, 2, 2, 1, 14, if_idx), ("65", 0))[1])
                    cur_out = int(mib.store.get((1, 3, 6, 1, 2, 1, 2, 2, 1, 20, if_idx), ("65", 0))[1])
                    cur_disc = int(mib.store.get((1, 3, 6, 1, 2, 1, 2, 2, 1, 13, if_idx), ("65", 0))[1])
                    mib.upsert((1, 3, 6, 1, 2, 1, 2, 2, 1, 14, if_idx), "65", cur_in + burst)
                    mib.upsert((1, 3, 6, 1, 2, 1, 2, 2, 1, 20, if_idx), "65", cur_out + max(1, burst // 2))
                    mib.upsert((1, 3, 6, 1, 2, 1, 2, 2, 1, 13, if_idx), "65", cur_disc + max(0, burst // 4))
            for field, sub in (("in_discards", 13), ("in_errors", 14), ("out_discards", 19), ("out_errors", 20)):
                if field in pc:
                    mib.upsert((1, 3, 6, 1, 2, 1, 2, 2, 1, sub, if_idx), "65", max(0, int(pc[field])))
            mib.sync_endpoint_state()
        if isinstance(patch.get("arp_fdb_inject"), dict):
            a = patch["arp_fdb_inject"]
            mib.inject_arp_fdb(str(a["mac"]), str(a.get("ip") or ""), int(a.get("if_index", 1)), int(a.get("vlan", 10)))
        if isinstance(patch.get("arp_fdb_remove"), dict):
            a = patch["arp_fdb_remove"]
            mib.remove_arp_fdb(mac=a.get("mac"), ip=a.get("ip"))
        if isinstance(patch.get("lldp_set"), dict):
            nb = patch["lldp_set"]
            mib.set_lldp_neighbor(
                int(nb["local_port"]),
                str(nb["remote_sys_name"]),
                str(nb["remote_chassis_mac"]),
                str(nb["remote_port_id"]),
                str(nb.get("remote_port_desc") or ""),
                sys_cap_hex=str(nb.get("sys_cap_hex") or "2000"),
            )
        if isinstance(patch.get("lldp_remove"), dict):
            mib.remove_lldp_neighbor(int(patch["lldp_remove"]["local_port"]))
        if isinstance(patch.get("oids"), dict):
            for k, v in patch["oids"].items():
                tag, pyval = _infer_tag_value(v)
                mib.set_value(_parse_oid_tuple(str(k)), tag, pyval, notify=False)
        return ep

    async def remove_device(self, device_id: str) -> bool:
        entry = self._agents.pop(device_id, None)
        self._devices.pop(device_id, None)
        if entry is not None:
            kind, handle, _ = entry
            if kind == "pysnmp":
                _stop_pysnmp_agent(handle)
            else:
                handle.close()
        if self._allocator is not None:
            self._allocator.release(device_id)
        return entry is not None

    async def load_snapshot(self, payload: dict[str, Any]) -> int:
        if not isinstance(payload, dict):
            return 0
        snmprec_text = payload.get("snmprec")
        oids = payload.get("oids")
        if not snmprec_text and not isinstance(oids, dict):
            return 0
        if not self._agents:
            ep = await self.spawn_device("managed_switch_8p", "Snapshot SNMP Switch")
            target_id = ep.device_id
        else:
            target_id = next(iter(self._agents))
        mib = self._agents[target_id][2]
        count = 0
        if isinstance(snmprec_text, str) and snmprec_text.strip():
            count += mib.load_snmprec_text(snmprec_text)
        if isinstance(oids, dict):
            for k, v in oids.items():
                tag, pyval = _infer_tag_value(v)
                mib.upsert(_parse_oid_tuple(str(k)), tag, pyval)
                count += 1
            mib.sync_endpoint_state()
        return count
