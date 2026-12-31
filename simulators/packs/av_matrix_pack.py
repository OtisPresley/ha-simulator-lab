"""Opt-in vendor simulator pack: Control4 Matrix Amp/Switch & Episode Response DSP Amp.

Wire-level protocol fidelity (100% synthetic defaults, zero personal data):
- Control4 Matrix Amps (``C4-16AMP3-B``, ``C4-8AMP1-B``) & 16-Zone Matrix Switch
  (``C4-16ZAMSV3-B``) over UDP ``:8750``:
  - ``0s2a<seq>`` / ``0s17<seq>`` / ``0g2a<seq>`` / ``0g17<seq>`` framing -> ``0r...`` replies
  - ``c4.sy.info``, bulk GETs (``ain``, ``avol``, ``amut``, ``abss``, ``atrb``, ``abal``)
  - Full ``c4.amp.*`` / ``c4.asw.*`` SET support (``psave``, ``out``, ``chvol``, ``chvolmax``,
    ``mute``, ``chmode``, ``trebgain``, ``bassgain``, ``bal``, ``ingain``/``igain``, ``stat``)
  - Optional ``strict_seq_drop`` duplicate-sequence drop & ``0t`` unsolicited push events
- Episode Response DSP Amplifiers (``EA-RSP-12D-100``, ``EA-RSP-16D-100``) over TCP ``:8080``:
  - ``\\x00``-framed (or newline-delimited) JSON stream decoder
  - ``login`` handshake (402 unauth / 200 ok / 401 bad creds), ``get_ampname``,
    ``get_inputname``, ``get_outputname``, ``get/set_powerstatus`` (``status: 700`` standby),
    ``get/set_outputsource1``, ``get/set_outputvol``, ``get/set_muteoutput``,
    ``get/set_maxvol``, ``get/set_inputvol``, ``get/set_dsppreset``,
    ``get/set_stereomono``, ``get/set_bridgemode``
- SDDP (``239.255.255.250:1902``) discovery payloads & optional multicast responder.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import socket
import struct
import uuid
from typing import Any

from simulators.base import BaseSimulatorPack, NetworkAllocator, SimulatedEndpoint

_LOGGER = logging.getLogger(__name__)

SDDP_MCAST_GROUP = "239.255.255.250"
SDDP_PORT = 1902

_C4_SUPPORTED_COMMANDS = frozenset(
    {
        "c4.amp.psave",
        "c4.amp.out",
        "c4.amp.chvol",
        "c4.amp.chvolmax",
        "c4.amp.chmode",
        "c4.amp.ingain",
        "c4.amp.mute",
        "c4.amp.trebgain",
        "c4.amp.bassgain",
        "c4.amp.bal",
        "c4.amp.stat",
        "c4.asw.psave",
        "c4.asw.out",
        "c4.asw.chvol",
        "c4.asw.chvolmax",
        "c4.asw.chmode",
        "c4.asw.ingain",
        "c4.asw.igain",
        "c4.asw.mute",
        "c4.asw.trebgain",
        "c4.asw.bassgain",
        "c4.asw.bal",
        "c4.asw.stat",
        "c4.sy.info",
    }
)

_TEMPLATE_ALIASES: dict[str, str] = {
    "udp_matrix_8zone": "c4_8zone_amp",
    "tcp_dsp_amp_12zone": "ea_rsp_12d",
}


def _signed_hex_to_int(hex_str: str) -> int:
    val = int(hex_str, 16)
    return val - 256 if val >= 128 else val


def _synthetic_mac(seed_idx: int) -> str:
    return f"02:00:00:c4:{(seed_idx >> 8) & 0xFF:02x}:{seed_idx & 0xFF:02x}"


def _build_zones(count: int, *, prefix: str = "Zone", default_vol: int = 25) -> dict[str, dict[str, Any]]:
    zones: dict[str, dict[str, Any]] = {}
    for idx in range(1, count + 1):
        zones[str(idx)] = {
            "channel": idx,
            "name": f"{prefix} {idx}",
            "power": "off",
            "source": 0,
            "volume_pct": default_vol,
            "max_volume_pct": 100,
            "muted": False,
            "mode": "stereo",
            "dsp_preset": "Flat",
            "treble": 0,
            "bass": 0,
            "balance": 0,
        }
    return zones


# ---------------------------------------------------------------------------
# SDDP multicast discovery helper
# ---------------------------------------------------------------------------


def build_sddp_response(
    *,
    device_type: str,
    manufacturer: str,
    model: str,
    mac_address: str,
    advertise_ip: str,
    driver: str,
    port: int = SDDP_PORT,
) -> bytes:
    mac_clean = re.sub(r"[^0-9A-Fa-f]", "", mac_address).upper()
    payload = (
        "SDDP/1.0 200 OK\r\n"
        f'From: "{advertise_ip}:{port}"\r\n'
        f'Host: "{model}-{mac_clean}"\r\n'
        "Max-Age: 1800\r\n"
        f'Type: "{device_type}"\r\n'
        'Primary-Proxy: "amplifier"\r\n'
        'Proxies: "amplifier,avswitch"\r\n'
        f'Manufacturer: "{manufacturer}"\r\n'
        f'Model: "{model}"\r\n'
        f'Driver: "{driver}"\r\n'
        "\r\n"
    )
    return payload.encode("utf-8")


class _SddpProtocol(asyncio.DatagramProtocol):
    def __init__(self, endpoint: SimulatedEndpoint, sddp_payload_fn: Any) -> None:
        self.endpoint = endpoint
        self._payload_fn = sddp_payload_fn
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self.endpoint.online or self.transport is None:
            return
        text = data.decode("utf-8", errors="ignore")
        if "SEARCH" not in text or "SDDP/1.0" not in text:
            return
        reply = self._payload_fn()
        if self.endpoint.host not in ("0.0.0.0", "127.0.0.1", ""):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as rsock:
                    rsock.bind((self.endpoint.host, 0))
                    rsock.sendto(reply, addr)
                return
            except OSError:
                pass
        self.transport.sendto(reply, addr)


async def _start_sddp(endpoint: SimulatedEndpoint, payload_fn: Any) -> asyncio.DatagramTransport | None:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", SDDP_PORT))
        mreq = struct.pack("4s4s", socket.inet_aton(SDDP_MCAST_GROUP), socket.inet_aton("0.0.0.0"))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sock.setblocking(False)
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _SddpProtocol(endpoint, payload_fn), sock=sock
        )
        return transport  # type: ignore[return-value]
    except OSError as err:
        _LOGGER.debug("SDDP multicast bind skipped on :%d: %s", SDDP_PORT, err)
        return None


# ---------------------------------------------------------------------------
# Control4 Matrix Amplifier / Matrix Switch UDP Emulator
# ---------------------------------------------------------------------------


class _Control4AmpState:
    def __init__(
        self,
        endpoint: SimulatedEndpoint,
        *,
        model: str,
        hw_tag: str,
        zone_count: int,
        mac_address: str,
        strict_seq_drop: bool = False,
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.hw_tag = hw_tag
        self.zone_count = zone_count
        self.mac_address = mac_address.lower()
        self.strict_seq_drop = strict_seq_drop
        self.power_save = False
        self.last_seq: str | None = None
        self.last_client: tuple[str, int] | None = None
        self.input_gains_db: dict[str, int] = {str(i): 0 for i in range(1, zone_count + 1)}
        self.zones = _build_zones(zone_count, prefix="Zone", default_vol=25)
        self.sync_state()

    def sync_state(self) -> None:
        self.endpoint.state.update(
            {
                "protocol_family": "control4",
                "model": self.model,
                "mac_address": self.mac_address,
                "power_save": self.power_save,
                "strict_seq_drop": self.strict_seq_drop,
                "zone_count": self.zone_count,
                "active_zones": sum(1 for z in self.zones.values() if z["power"] == "on"),
                "input_gains_db": self.input_gains_db,
                "zones": self.zones,
            }
        )

    def build_sy_info_payload(self) -> str:
        return f'"{self.hw_tag}:{self.model.lower()}:{self.mac_address}"'

    def build_sddp_response(self) -> bytes:
        slug = self.model.lower().replace("-", "_")
        return build_sddp_response(
            device_type="c4:amp",
            manufacturer="Control4",
            model=self.model,
            mac_address=self.mac_address,
            advertise_ip=self.endpoint.host,
            driver=f"amplifier_{slug}.c4i",
        )

    def build_bulk_status_payload(self, suffix: str) -> str | None:
        keys = sorted(self.zones, key=int)
        if suffix == "ain":
            return " ".join(f"{int(self.zones[c]['source']):02x}" for c in keys)
        if suffix == "avol":
            return " ".join(f"{min(255, int(self.zones[c]['volume_pct']) + 155):02x}" for c in keys)
        if suffix == "amut":
            return " ".join("01" if self.zones[c]["muted"] else "00" for c in keys)
        if suffix == "abss":
            return " ".join(f"{(int(self.zones[c]['bass']) & 0xFF):02x}" for c in keys)
        if suffix == "atrb":
            return " ".join(f"{(int(self.zones[c]['treble']) & 0xFF):02x}" for c in keys)
        if suffix == "abal":
            return " ".join(f"{(int(self.zones[c]['balance']) & 0xFF):02x}" for c in keys)
        return None

    def apply_command(self, cmd: str, args: list[str]) -> str:
        if cmd not in _C4_SUPPORTED_COMMANDS:
            return "n01"
        norm = cmd.replace("c4.asw.", "c4.amp.", 1)
        if norm == "c4.amp.igain":
            norm = "c4.amp.ingain"
        try:
            if norm == "c4.amp.psave" and args:
                self.power_save = int(args[0], 16) != 0
            elif norm == "c4.amp.out" and len(args) >= 2:
                ch = str(int(args[0], 16))
                src = int(args[1], 16)
                if ch in self.zones:
                    self.zones[ch]["source"] = src
                    self.zones[ch]["power"] = "on" if src > 0 else "off"
            elif norm == "c4.amp.chvol" and len(args) >= 2:
                ch = str(int(args[0], 16))
                pct = max(0, min(100, int(args[1], 16) - 155))
                if ch in self.zones:
                    self.zones[ch]["volume_pct"] = pct
            elif norm == "c4.amp.chvolmax" and len(args) >= 2:
                ch = str(int(args[0], 16))
                pct = max(0, min(100, int(args[1], 16) - 155))
                if ch in self.zones:
                    self.zones[ch]["max_volume_pct"] = pct
            elif norm == "c4.amp.mute" and len(args) >= 2:
                ch = str(int(args[0], 16))
                if ch in self.zones:
                    self.zones[ch]["muted"] = int(args[1], 16) != 0
            elif norm == "c4.amp.chmode" and len(args) >= 2:
                ch = str(int(args[0], 16))
                mode_map = {0: "stereo", 1: "mono_summed", 2: "bridged_mono"}
                if ch in self.zones:
                    self.zones[ch]["mode"] = mode_map.get(int(args[1], 16), "stereo")
            elif norm in ("c4.amp.trebgain", "c4.amp.bassgain", "c4.amp.bal") and len(args) >= 2:
                ch = str(int(args[0], 16))
                field = {"c4.amp.trebgain": "treble", "c4.amp.bassgain": "bass", "c4.amp.bal": "balance"}[norm]
                if ch in self.zones:
                    self.zones[ch][field] = _signed_hex_to_int(args[1])
            elif norm == "c4.amp.ingain" and len(args) >= 2:
                inp = str(int(args[0], 16))
                if inp in self.input_gains_db:
                    self.input_gains_db[inp] = int(args[1], 16) - 128
            self.sync_state()
            return "e00"
        except Exception:
            return "n01"


class _Control4UdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, state: _Control4AmpState) -> None:
        self.state = state
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def push_zone_event(self, ch: int) -> None:
        if not self.transport or not self.state.last_client:
            return
        z = self.state.zones.get(str(ch))
        if not z:
            return
        msg = (
            f"0t2a00 c4.amp.out {ch:02x} {int(z['source']):02x}\r\n"
            f"0t2a00 c4.amp.chvol {ch:02x} {min(255, int(z['volume_pct']) + 155):02x}\r\n"
        )
        self.transport.sendto(msg.encode("utf-8"), self.state.last_client)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self.state.endpoint.online or self.transport is None:
            return
        self.state.last_client = addr
        raw = data.decode("utf-8", errors="ignore").strip()
        parts = raw.split()
        if len(parts) < 2:
            return
        prefix, cmd, args = parts[0], parts[1], parts[2:]
        reply_prefix = (
            f"0r{prefix[2:]}"
            if len(prefix) > 2 and prefix.startswith(("0g", "0s"))
            else f"0r2a{prefix}"
        )

        if cmd == "c4.sy.info":
            self.transport.sendto(
                f"{reply_prefix} 000 c4.sy.info {self.state.build_sy_info_payload()}\r\n".encode(),
                addr,
            )
            return

        if cmd.startswith(("c4.amp.", "c4.asw.")):
            bulk = self.state.build_bulk_status_payload(cmd.split(".")[-1])
            if bulk is not None:
                self.transport.sendto(
                    f"{reply_prefix} 000 {cmd} {bulk}\r\n".encode(),
                    addr,
                )
                return

        if self.state.strict_seq_drop and prefix == self.state.last_seq:
            return
        self.state.last_seq = prefix
        status = self.state.apply_command(cmd, args)
        self.transport.sendto(f"{reply_prefix} {status}\r\n".encode(), addr)


# ---------------------------------------------------------------------------
# Episode Response DSP Amplifier TCP JSON Emulator
# ---------------------------------------------------------------------------


class _EpisodeAmpState:
    def __init__(
        self,
        endpoint: SimulatedEndpoint,
        *,
        model: str,
        zone_count: int,
        mac_address: str,
        username: str = "episode",
        password: str = "",
    ) -> None:
        self.endpoint = endpoint
        self.model = model
        self.zone_count = max(2, min(16, int(zone_count)))
        self.mac_address = mac_address.lower()
        self.username = username
        self.password = password
        self.power_save = False
        self.input_gains_db: dict[str, int] = {str(i): 0 for i in range(1, self.zone_count + 1)}
        self.input_names: dict[str, str] = {str(i): f"Input {i}" for i in range(1, self.zone_count + 1)}
        self.zones = _build_zones(self.zone_count, prefix="DSP Zone", default_vol=30)
        self.sync_state()

    def sync_state(self) -> None:
        self.endpoint.state.update(
            {
                "protocol_family": "episode",
                "model": self.model,
                "mac_address": self.mac_address,
                "username": self.username,
                "password": self.password or "(blank / any)",
                "power_save": self.power_save,
                "zone_count": self.zone_count,
                "active_zones": sum(1 for z in self.zones.values() if z["power"] == "on"),
                "inputs": [self.input_names[str(i)] for i in range(1, self.zone_count + 1)],
                "input_gains_db": self.input_gains_db,
                "zones": self.zones,
            }
        )

    def build_sddp_response(self) -> bytes:
        return build_sddp_response(
            device_type="episode:amp",
            manufacturer="Episode",
            model=self.model,
            mac_address=self.mac_address,
            advertise_ip=self.endpoint.host,
            driver="episode_response_dsp.c4z",
        )

    def handle_json_command(self, req: dict[str, Any], authenticated: bool) -> tuple[dict[str, Any], bool]:
        cmd = str(req.get("type") or "")
        if cmd == "login":
            user = str(req.get("username") or "")
            pw = str(req.get("password") or "")
            if user == self.username and (not self.password or pw == self.password):
                return {"type": "login", "status": 200}, True
            return {"type": "login", "status": 401}, False
        if not authenticated:
            return {"type": cmd, "status": 402}, False

        keys = sorted(self.zones, key=int)
        if cmd == "get_ampname":
            return {"type": cmd, "status": 200, "value": self.model}, True
        if cmd == "get_inputname":
            in_keys = sorted(self.input_names, key=int)
            return {
                "type": cmd,
                "status": 200,
                "value": [{"index": int(i) - 1, "name": self.input_names[i]} for i in in_keys],
            }, True
        if cmd == "get_outputname":
            return {
                "type": cmd,
                "status": 200,
                "value": [{"index": int(ch) - 1, "value": self.zones[ch]["name"]} for ch in keys],
            }, True
        if cmd == "get_powerstatus":
            return (
                {"type": cmd, "status": 700, "value": "0"}
                if self.power_save
                else {"type": cmd, "status": 200, "value": "1"}
            ), True
        if cmd == "set_powerstatus":
            self.power_save = str(req.get("value", "1")).strip() in ("0", "false", "False")
            self.sync_state()
            return {"type": cmd, "status": 200, "value": "0" if self.power_save else "1"}, True
        if self.power_save and cmd.startswith(("get_output", "get_mute", "set_output", "set_mute")):
            return {"type": cmd, "status": 700}, True
        if cmd == "get_outputsource1":
            return {
                "type": cmd,
                "status": 200,
                "value": [
                    {
                        "index": int(ch) - 1,
                        "value": str(self.zones[ch]["source"] - 1) if self.zones[ch]["source"] > 0 else "-1",
                    }
                    for ch in keys
                ],
            }, True
        if cmd == "set_outputsource1":
            for item in req.get("value") or []:
                ch = str(int(item.get("index", 0)) + 1)
                if ch in self.zones:
                    src_idx = int(str(item.get("value", "-1")))
                    self.zones[ch]["source"] = src_idx + 1 if src_idx >= 0 else 0
                    self.zones[ch]["power"] = "on" if src_idx >= 0 else "off"
            self.sync_state()
            return {"type": cmd, "status": 200}, True
        if cmd == "get_outputvol":
            return {
                "type": cmd,
                "status": 200,
                "value": [{"index": int(ch) - 1, "value": str(self.zones[ch]["volume_pct"])} for ch in keys],
            }, True
        if cmd == "set_outputvol":
            for item in req.get("value") or []:
                ch = str(int(item.get("index", 0)) + 1)
                if ch in self.zones:
                    self.zones[ch]["volume_pct"] = max(0, min(100, int(float(item.get("value", 0)))))
            self.sync_state()
            return {"type": cmd, "status": 200}, True
        if cmd == "get_muteoutput":
            return {
                "type": cmd,
                "status": 200,
                "value": [{"index": int(ch) - 1, "value": "1" if self.zones[ch]["muted"] else "0"} for ch in keys],
            }, True
        if cmd == "set_muteoutput":
            for item in req.get("value") or []:
                ch = str(int(item.get("index", 0)) + 1)
                if ch in self.zones:
                    self.zones[ch]["muted"] = str(item.get("value", "0")) == "1"
            self.sync_state()
            return {"type": cmd, "status": 200}, True
        if cmd == "get_maxvol":
            return {
                "type": cmd,
                "status": 200,
                "value": [{"index": int(ch) - 1, "value": str(self.zones[ch]["max_volume_pct"])} for ch in keys],
            }, True
        if cmd == "set_maxvol":
            for item in req.get("value") or []:
                ch = str(int(item.get("index", 0)) + 1)
                if ch in self.zones:
                    self.zones[ch]["max_volume_pct"] = max(0, min(100, int(float(item.get("value", 100)))))
            self.sync_state()
            return {"type": cmd, "status": 200}, True
        if cmd == "get_inputvol":
            in_keys = sorted(self.input_gains_db, key=int)
            return {
                "type": cmd,
                "status": 200,
                "value": [{"index": int(i) - 1, "value": str(self.input_gains_db[i])} for i in in_keys],
            }, True
        if cmd == "set_inputvol":
            for item in req.get("value") or []:
                inp = str(int(item.get("index", 0)) + 1)
                if inp in self.input_gains_db:
                    self.input_gains_db[inp] = max(-12, min(12, int(float(item.get("value", 0)))))
            self.sync_state()
            return {"type": cmd, "status": 200}, True
        if cmd == "get_dsppreset":
            return {
                "type": cmd,
                "status": 200,
                "value": [{"index": int(ch) - 1, "value": self.zones[ch]["dsp_preset"]} for ch in keys],
            }, True
        if cmd == "set_dsppreset":
            for item in req.get("value") or []:
                ch = str(int(item.get("index", 0)) + 1)
                if ch in self.zones:
                    self.zones[ch]["dsp_preset"] = str(item.get("value", "Flat"))
            self.sync_state()
            return {"type": cmd, "status": 200}, True
        if cmd == "get_stereomono":
            vals = [
                {"index": int(ch) - 1, "value": "1" if self.zones[ch]["mode"] == "mono_summed" else "0"}
                for ch in keys
            ]
            return {"type": cmd, "status": 200, "value": vals}, True
        if cmd == "set_stereomono":
            for item in req.get("value") or []:
                ch = str(int(item.get("index", 0)) + 1)
                if ch in self.zones:
                    self.zones[ch]["mode"] = "mono_summed" if str(item.get("value", "0")) == "1" else "stereo"
            self.sync_state()
            return {"type": cmd, "status": 200}, True
        if cmd == "get_bridgemode":
            vals = [
                {"index": int(ch) - 1, "value": "1" if self.zones[ch]["mode"] == "bridged_mono" else "0"}
                for ch in keys
            ]
            return {"type": cmd, "status": 200, "value": vals}, True
        if cmd == "set_bridgemode":
            for item in req.get("value") or []:
                ch = str(int(item.get("index", 0)) + 1)
                if ch in self.zones:
                    self.zones[ch]["mode"] = "bridged_mono" if str(item.get("value", "0")) == "1" else "stereo"
            self.sync_state()
            return {"type": cmd, "status": 200}, True
        return {"type": cmd, "status": 200, "value": []}, True


class _EpisodeTcpServer:
    def __init__(self, state: _EpisodeAmpState) -> None:
        self.state = state
        self.server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        self.server = await asyncio.start_server(
            self._handle, self.state.endpoint.host, self.state.endpoint.port
        )
        sock = self.server.sockets[0]
        self.state.endpoint.port = int(sock.getsockname()[1])

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            with contextlib.suppress(Exception):
                await self.server.wait_closed()
            self.server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if not self.state.endpoint.online:
            writer.close()
            return
        authenticated = False
        buf = ""
        decoder = json.JSONDecoder()
        try:
            while self.state.endpoint.online and not reader.at_eof():
                chunk = await asyncio.wait_for(reader.read(4096), timeout=120.0)
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="replace").replace("\x00", "")
                while True:
                    stripped = buf.lstrip()
                    if not stripped:
                        buf = ""
                        break
                    try:
                        obj, idx = decoder.raw_decode(stripped)
                        buf = stripped[idx:]
                    except json.JSONDecodeError:
                        break
                    if not isinstance(obj, dict):
                        continue
                    if "type" in obj:
                        reply, authenticated = self.state.handle_json_command(obj, authenticated)
                    elif obj.get("cmd") == "get_state":
                        reply = {"ok": True, "name": self.state.endpoint.name, "zones": self.state.zones}
                    elif obj.get("cmd") == "set_zone":
                        zkey = str(obj.get("zone") or "1")
                        if zkey in self.state.zones:
                            z = self.state.zones[zkey]
                            if "power" in obj:
                                z["power"] = "on" if obj["power"] else "off"
                            if "volume" in obj:
                                z["volume_pct"] = max(0, min(100, int(obj["volume"])))
                            self.state.sync_state()
                            reply = {"ok": True, "zone": zkey, "state": {**z, "volume": z["volume_pct"]}}
                        else:
                            reply = {"ok": False, "error": "unknown_zone"}
                    else:
                        reply = {"ok": False, "error": "unknown_cmd"}
                    writer.write((json.dumps(reply, separators=(",", ":")) + "\r\n").encode("utf-8"))
                    await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


# ---------------------------------------------------------------------------
# Pack implementation
# ---------------------------------------------------------------------------


def _apply_zone_patch(zone: dict[str, Any], patch: dict[str, Any], max_src: int) -> None:
    if "name" in patch and patch["name"]:
        zone["name"] = str(patch["name"])
    if "source" in patch:
        src = max(0, min(max_src, int(patch["source"])))
        zone["source"] = src
        zone["power"] = "on" if src > 0 else "off"
    if "power" in patch:
        is_on = patch["power"] is True or str(patch["power"]).lower() in ("on", "true", "1")
        zone["power"] = "on" if is_on else "off"
        if is_on and zone["source"] == 0:
            zone["source"] = 1
        elif not is_on:
            zone["source"] = 0
    if "volume_pct" in patch:
        zone["volume_pct"] = max(0, min(100, int(patch["volume_pct"])))
    if "volume" in patch:
        zone["volume_pct"] = max(0, min(100, int(patch["volume"])))
    if "max_volume_pct" in patch:
        zone["max_volume_pct"] = max(0, min(100, int(patch["max_volume_pct"])))
    if "muted" in patch:
        zone["muted"] = bool(patch["muted"])
    if "mute" in patch:
        zone["muted"] = bool(patch["mute"])
    if "mode" in patch and patch["mode"] in ("stereo", "mono_summed", "bridged_mono"):
        zone["mode"] = str(patch["mode"])
    if "dsp_preset" in patch:
        zone["dsp_preset"] = str(patch["dsp_preset"])
    for eq in ("treble", "bass", "balance"):
        if eq in patch:
            zone[eq] = max(-12, min(12, int(patch[eq])))


class AvMatrixSimulatorPack(BaseSimulatorPack):
    """Opt-in Control4 Matrix Amp/Switch & Episode Response DSP pack (off by default)."""

    pack_id = "av_matrix"
    display_name = "Control4 & Episode AV Matrix (Opt-In)"
    category = "vendor_opt_in"
    default_enabled = False
    description = (
        "Opt-in stateful Control4 Matrix Amp/Switch (UDP :8750, c4.amp.*/c4.asw.* + SDDP) "
        "and Episode Response DSP Amp (TCP JSON :8080 + SDDP)."
    )
    templates: dict[str, dict[str, Any]] = {
        "c4_8zone_amp": {
            "label": "Control4 8-Zone Matrix Amp (C4-16AMP3-B)",
            "protocol": "udp",
            "family": "control4",
            "model": "C4-16AMP3-B",
            "hw_tag": "v3_16chanamp",
            "zones": 8,
            "port": 8750,
        },
        "c4_4zone_amp": {
            "label": "Control4 4-Zone Matrix Amp (C4-8AMP1-B)",
            "protocol": "udp",
            "family": "control4",
            "model": "C4-8AMP1-B",
            "hw_tag": "v3_8chanamp",
            "zones": 4,
            "port": 8750,
        },
        "c4_16zams_matrix": {
            "label": "Control4 16-Zone Matrix Switch (C4-16ZAMSV3-B)",
            "protocol": "udp",
            "family": "control4",
            "model": "C4-16ZAMSV3-B",
            "hw_tag": "v3_16zams",
            "zones": 16,
            "port": 8750,
        },
        "ea_rsp_12d": {
            "label": "Episode Response 6-Zone DSP Amp (EA-RSP-12D-100)",
            "protocol": "tcp",
            "family": "episode",
            "model": "EA-RSP-12D-100",
            "zones": 6,
            "port": 8080,
        },
        "ea_rsp_16d": {
            "label": "Episode Response 8-Zone DSP Amp (EA-RSP-16D-100)",
            "protocol": "tcp",
            "family": "episode",
            "model": "EA-RSP-16D-100",
            "zones": 8,
            "port": 8080,
        },
    }

    def __init__(self) -> None:
        super().__init__()
        self._mac_seq = 1
        self._c4_instances: dict[str, tuple[asyncio.DatagramTransport, _Control4UdpProtocol, _Control4AmpState]] = {}
        self._ep_instances: dict[str, tuple[_EpisodeTcpServer, _EpisodeAmpState]] = {}
        self._sddp_transports: dict[str, asyncio.DatagramTransport] = {}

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
        resolved_tmpl = _TEMPLATE_ALIASES.get(template_id, template_id)
        tmpl = self.templates.get(resolved_tmpl)
        if not tmpl:
            raise ValueError(f"Unknown AV matrix template: {template_id}")
        cfg = config or {}
        dev_id = str(cfg.get("device_id") or f"av_{uuid.uuid4().hex[:8]}")
        tx = str(tmpl["protocol"])
        pref_port = cfg.get("port")
        if pref_port is None and self._allocator.mode == "isolated_ipam":
            pref_port = int(tmpl["port"])
        alloc = self._allocator.allocate(
            dev_id,
            "av_matrix",
            transport=tx,
            preferred_port=pref_port,
            preferred_host=cfg.get("host"),
        )
        mac = str(cfg.get("mac_address") or _synthetic_mac(self._mac_seq))
        self._mac_seq += 1

        ep = SimulatedEndpoint(
            device_id=dev_id,
            pack_id=self.pack_id,
            template_id=resolved_tmpl,
            name=name or tmpl["label"],
            host=alloc.host,
            port=alloc.port,
            protocol=tx,
            network_mode=alloc.network_mode,
            online=True,
        )
        enable_sddp = bool(cfg.get("enable_sddp", alloc.network_mode == "isolated_ipam"))

        if tmpl["family"] == "control4":
            state = _Control4AmpState(
                ep,
                model=str(tmpl["model"]),
                hw_tag=str(tmpl["hw_tag"]),
                zone_count=int(tmpl["zones"]),
                mac_address=mac,
                strict_seq_drop=bool(cfg.get("strict_seq_drop", False)),
            )
            loop = asyncio.get_running_loop()
            proto = _Control4UdpProtocol(state)
            transport, _ = await loop.create_datagram_endpoint(lambda: proto, local_addr=(ep.host, ep.port))
            sock = transport.get_extra_info("socket")
            if sock is not None:
                ep.port = int(sock.getsockname()[1])
            self._c4_instances[dev_id] = (transport, proto, state)  # type: ignore[assignment]
            if enable_sddp:
                sddp_tr = await _start_sddp(ep, state.build_sddp_response)
                if sddp_tr is not None:
                    self._sddp_transports[dev_id] = sddp_tr
        else:
            ep_state = _EpisodeAmpState(
                ep,
                model=str(tmpl["model"]),
                zone_count=int(tmpl["zones"]),
                mac_address=mac,
                username=str(cfg.get("username") or "episode"),
                password=str(cfg.get("password") or ""),
            )
            srv = _EpisodeTcpServer(ep_state)
            await srv.start()
            self._ep_instances[dev_id] = (srv, ep_state)
            if enable_sddp:
                sddp_tr = await _start_sddp(ep, ep_state.build_sddp_response)
                if sddp_tr is not None:
                    self._sddp_transports[dev_id] = sddp_tr

        self._devices[dev_id] = ep
        return ep

    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        ep = self._devices.get(device_id)
        if not ep:
            raise KeyError(f"Unknown AV matrix device: {device_id}")
        if "online" in patch:
            ep.online = bool(patch["online"])

        if device_id in self._c4_instances:
            _tr, proto, state = self._c4_instances[device_id]
            if patch.get("reset"):
                ep.online = True
                state.power_save = False
                state.last_seq = None
                old_names = {k: v.get("name", f"Zone {k}") for k, v in state.zones.items()}
                state.zones = _build_zones(state.zone_count, prefix="Zone", default_vol=25)
                for k, zname in old_names.items():
                    if k in state.zones:
                        state.zones[k]["name"] = zname
            if "power_save" in patch:
                state.power_save = bool(patch["power_save"])
            if "strict_seq_drop" in patch:
                state.strict_seq_drop = bool(patch["strict_seq_drop"])
            if isinstance(patch.get("zone"), dict) and "channel" in patch["zone"]:
                ch = str(patch["zone"]["channel"])
                if ch in state.zones:
                    _apply_zone_patch(state.zones[ch], patch["zone"], state.zone_count)
                    proto.push_zone_event(int(ch))
            if isinstance(patch.get("zones"), dict):
                for zkey, zpatch in patch["zones"].items():
                    if str(zkey) in state.zones and isinstance(zpatch, dict):
                        _apply_zone_patch(state.zones[str(zkey)], zpatch, state.zone_count)
            state.sync_state()
        elif device_id in self._ep_instances:
            _srv, estate = self._ep_instances[device_id]
            if patch.get("reset"):
                ep.online = True
                estate.power_save = False
                old_names = {k: v.get("name", f"DSP Zone {k}") for k, v in estate.zones.items()}
                estate.zones = _build_zones(estate.zone_count, prefix="DSP Zone", default_vol=30)
                for k, zname in old_names.items():
                    if k in estate.zones:
                        estate.zones[k]["name"] = zname
            if "power_save" in patch:
                estate.power_save = bool(patch["power_save"])
            if isinstance(patch.get("zone"), dict) and "channel" in patch["zone"]:
                ch = str(patch["zone"]["channel"])
                if ch in estate.zones:
                    _apply_zone_patch(estate.zones[ch], patch["zone"], estate.zone_count)
                    if estate.zones[ch]["power"] == "on":
                        estate.power_save = False
            if isinstance(patch.get("zones"), dict):
                for zkey, zpatch in patch["zones"].items():
                    if str(zkey) in estate.zones and isinstance(zpatch, dict):
                        _apply_zone_patch(estate.zones[str(zkey)], zpatch, estate.zone_count)
            estate.sync_state()
        return ep

    async def remove_device(self, device_id: str) -> bool:
        existed = device_id in self._devices
        self._devices.pop(device_id, None)
        c4 = self._c4_instances.pop(device_id, None)
        if c4 is not None:
            c4[0].close()
        ep_inst = self._ep_instances.pop(device_id, None)
        if ep_inst is not None:
            await ep_inst[0].stop()
        sddp_tr = self._sddp_transports.pop(device_id, None)
        if sddp_tr is not None:
            sddp_tr.close()
        if self._allocator is not None:
            self._allocator.release(device_id)
        return existed

    async def load_snapshot(self, payload: dict[str, Any]) -> int:
        if not isinstance(payload, dict):
            return 0
        if not self._devices:
            ep = await self.spawn_device("c4_8zone_amp", "Snapshot Control4 Amp")
            dev_id = ep.device_id
        else:
            dev_id = next(iter(self._devices))
        count = 0
        if dev_id in self._c4_instances:
            state = self._c4_instances[dev_id][2]
            outputs = payload.get("outputs") or payload.get("zones")
            if isinstance(outputs, list):
                for idx, item in enumerate(outputs, start=1):
                    zkey = str(idx)
                    if zkey in state.zones:
                        if isinstance(item, dict):
                            name = item.get("name") or item.get("zone_custom_name") or item.get("title")
                        else:
                            name = str(item)
                        if name:
                            state.zones[zkey]["name"] = str(name)
                        count += 1
            state.sync_state()
        elif dev_id in self._ep_instances:
            estate = self._ep_instances[dev_id][1]
            outputs = payload.get("outputs") or payload.get("zones")
            if isinstance(outputs, list):
                for idx, item in enumerate(outputs, start=1):
                    zkey = str(idx)
                    if zkey in estate.zones:
                        name = item.get("name") if isinstance(item, dict) else str(item)
                        if name:
                            estate.zones[zkey]["name"] = str(name)
                        count += 1
            estate.sync_state()
        return count
