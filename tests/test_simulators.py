"""Unit & loopback protocol tests for Phase 3 simulators, orchestrator, tools, and WS proxy."""

from __future__ import annotations

import asyncio
import json
import socket
import struct
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))


def _http_exchange(host: str, port: int, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    req = (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(raw_body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("latin-1") + raw_body
    with socket.create_connection((host, port), timeout=3) as sock:
        sock.sendall(req)
        chunks = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    resp_raw = b"".join(chunks)
    head, payload = resp_raw.split(b"\r\n\r\n", 1)
    status = int(head.split(b" ", 2)[1])
    return status, json.loads(payload.decode("utf-8")) if payload else {}


def _udp_exchange(host: str, port: int, data: bytes) -> bytes:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as cli:
        cli.settimeout(2)
        cli.sendto(data, (host, port))
        reply, _ = cli.recvfrom(4096)
        return reply


def test_network_allocator_multiplex_and_isolated_ipam() -> None:
    from simulators.base import NetworkAllocator

    mux = NetworkAllocator(mode="port_multiplex", bind_host="127.0.0.1")
    a1 = mux.allocate("d1", "http_rest", transport="tcp", preferred_port=0)
    a2 = mux.allocate("d2", "http_rest", transport="tcp", preferred_port=0)
    assert a1.host == "127.0.0.1" and a2.host == "127.0.0.1"
    assert a1.port > 0 and a2.port > 0
    mux.release("d1")
    mux.release("d2")

    with patch("simulators.base.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        ipam = NetworkAllocator(mode="isolated_ipam", pool_start="172.29.0.100", pool_end="172.29.0.102")
        ipam._ip_cmd = "/sbin/ip"
        i1 = ipam.allocate("s1", "snmp", transport="udp")
        i2 = ipam.allocate("s2", "snmp", transport="udp")
        assert i1.host == "172.29.0.100" and i1.port == 161 and i1.ip_attached is True
        assert i2.host == "172.29.0.101" and i2.port == 161
        ipam.release("s1")
        assert any("del" in call.args[0] for call in mock_run.call_args_list)


@pytest.mark.asyncio
async def test_all_five_open_standard_packs_loopback() -> None:
    from simulators.base import NetworkAllocator
    from simulators.packs.http_rest_pack import HttpRestSimulatorPack
    from simulators.packs.mdns_ssdp_pack import MdnsSsdpSimulatorPack
    from simulators.packs.modbus_pack import ModbusSimulatorPack
    from simulators.packs.mqtt_pack import MqttSimulatorPack, _encode_string
    from simulators.packs.snmp_pack import (
        SnmpSimulatorPack,
        _ber_decode_oid,
        _ber_int,
        _ber_oid,
        _ber_read_tlv,
        _ber_tlv,
    )

    alloc = NetworkAllocator(mode="port_multiplex", bind_host="127.0.0.1")

    # 1. MQTT v3.1.1 CONNECT -> SUBSCRIBE (retained) -> PINGREQ -> PUBLISH
    mqtt_pack = MqttSimulatorPack()
    await mqtt_pack.start(alloc)
    try:
        ep = await mqtt_pack.spawn_device("mqtt_broker", "Test MQTT", {"port": 0})
        reader, writer = await asyncio.open_connection("127.0.0.1", ep.port)
        # CONNECT
        connect_body = _encode_string("MQTT") + b"\x04\x02\x00\x3c" + _encode_string("pytest-client")
        writer.write(bytes([0x10, len(connect_body)]) + connect_body)
        await writer.drain()
        assert await reader.readexactly(4) == b"\x20\x02\x00\x00"
        # SUBSCRIBE lab/status
        sub_body = struct.pack("!H", 1) + _encode_string("lab/#") + b"\x00"
        writer.write(bytes([0x82, len(sub_body)]) + sub_body)
        await writer.drain()
        assert (await reader.readexactly(5))[:4] == b"\x90\x03\x00\x01"
        # Retained PUBLISH delivered
        pub_hdr = await reader.readexactly(2)
        assert (pub_hdr[0] >> 4) == 3
        pub_body = await reader.readexactly(pub_hdr[1])
        assert b"lab/status" in pub_body and b"online" in pub_body
        # PINGREQ
        writer.write(b"\xC0\x00")
        await writer.drain()
        assert await reader.readexactly(2) == b"\xD0\x00"
        writer.close()
        await writer.wait_closed()
    finally:
        await mqtt_pack.stop()

    # 2. HTTP/REST JSON pack
    http_pack = HttpRestSimulatorPack()
    await http_pack.start(alloc)
    try:
        ep = await http_pack.spawn_device("generic_rest_device", "Test REST", {"port": 0})
        status, data = await asyncio.to_thread(_http_exchange, "127.0.0.1", ep.port, "GET", "/api/status")
        assert status == 200 and data["relay"] is False
        status, data = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", ep.port, "POST", "/api/relay", {"on": True}
        )
        assert status == 200 and data["on"] is True
        await http_pack.update_device(ep.device_id, {"fault_status": 503})
        status, _ = await asyncio.to_thread(_http_exchange, "127.0.0.1", ep.port, "GET", "/api/status")
        assert status == 503
    finally:
        await http_pack.stop()

    # 3. mDNS / SSDP pack
    disc_pack = MdnsSsdpSimulatorPack()
    await disc_pack.start(alloc)
    try:
        ep = await disc_pack.spawn_device("ssdp_media_device", "Test SSDP", {"port": 0})
        probe = (
            "M-SEARCH * HTTP/1.1\r\n"
            "HOST: 239.255.255.250:1900\r\n"
            'MAN: "ssdp:discover"\r\n'
            "MX: 1\r\n"
            "ST: ssdp:all\r\n\r\n"
        ).encode("latin-1")
        reply = await asyncio.to_thread(_udp_exchange, "127.0.0.1", ep.port, probe)
        assert b"HTTP/1.1 200 OK" in reply and b"MediaRenderer" in reply
    finally:
        await disc_pack.stop()

    # 4. Modbus TCP pack (FC 0x03 Read Holding + FC 0x06 Write Single Register)
    mb_pack = ModbusSimulatorPack()
    await mb_pack.start(alloc)
    try:
        ep = await mb_pack.spawn_device("modbus_power_meter", "Test Meter", {"port": 0})
        reader, writer = await asyncio.open_connection("127.0.0.1", ep.port)
        # Write register 0 = 240 (FC 0x06)
        pdu_w = struct.pack("!BHH", 0x06, 0, 240)
        writer.write(struct.pack("!HHHB", 1, 0, len(pdu_w) + 1, 1) + pdu_w)
        await writer.drain()
        assert await reader.readexactly(12) == struct.pack("!HHHBBHH", 1, 0, 6, 1, 0x06, 0, 240)
        # Read holding register 0 qty 2 (FC 0x03)
        pdu_r = struct.pack("!BHH", 0x03, 0, 2)
        writer.write(struct.pack("!HHHB", 2, 0, len(pdu_r) + 1, 1) + pdu_r)
        await writer.drain()
        resp = await reader.readexactly(13)
        assert resp[7] == 0x03 and resp[8] == 4
        assert struct.unpack("!HH", resp[9:13]) == (240, 425)
        writer.close()
        await writer.wait_closed()
    finally:
        await mb_pack.stop()

    # 5. SNMPv2c GET + GETNEXT
    snmp_pack = SnmpSimulatorPack()
    await snmp_pack.start(alloc)
    try:
        ep = await snmp_pack.spawn_device("managed_switch_8p", "Lab Switch", {"port": 0})
        vb = _ber_tlv(0x30, _ber_oid("1.3.6.1.2.1.1.5.0") + b"\x05\x00")
        pdu = _ber_tlv(0xA0, _ber_int(42) + _ber_int(0) + _ber_int(0) + _ber_tlv(0x30, vb))
        pkt = _ber_tlv(0x30, _ber_int(1) + _ber_tlv(0x04, b"public") + pdu)
        raw_reply = await asyncio.to_thread(_udp_exchange, "127.0.0.1", ep.port, pkt)
        _, msg_b, _ = _ber_read_tlv(raw_reply, 0)
        _, _, off = _ber_read_tlv(msg_b, 0)
        _, _, off = _ber_read_tlv(msg_b, off)
        pdu_tag, pdu_b, _ = _ber_read_tlv(msg_b, off)
        assert pdu_tag == 0xA2
        _, _, poff = _ber_read_tlv(pdu_b, 0)
        _, _, poff = _ber_read_tlv(pdu_b, poff)
        _, _, poff = _ber_read_tlv(pdu_b, poff)
        _, vbs_b, _ = _ber_read_tlv(pdu_b, poff)
        _, vb_b, _ = _ber_read_tlv(vbs_b, 0)
        _, oid_b, boff = _ber_read_tlv(vb_b, 0)
        _, val_b, _ = _ber_read_tlv(vb_b, boff)
        assert _ber_decode_oid(oid_b) == "1.3.6.1.2.1.1.5.0"
        assert val_b == b"Lab Switch"
    finally:
        await snmp_pack.stop()


@pytest.mark.asyncio
async def test_vendor_packs_opt_in_and_orchestrator_lifecycle(tmp_path: Path) -> None:
    from simulators.orchestrator import OrchestratorServer

    orch = OrchestratorServer(
        host="127.0.0.1",
        port=0,
        network_mode="port_multiplex",
        bind_host="127.0.0.1",
        persist_dir=str(tmp_path / "state"),
    )
    await orch.start()
    try:
        # Vendor packs MUST be OFF by default
        status, packs_data = await asyncio.to_thread(_http_exchange, "127.0.0.1", orch.port, "GET", "/api/packs")
        assert status == 200
        by_id = {p["pack_id"]: p for p in packs_data["packs"]}
        assert by_id["mqtt"]["running"] is True
        assert by_id["unifi"]["running"] is False
        assert by_id["av_matrix"]["running"] is False

        # Spawning disabled vendor pack returns 409
        status, _ = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "unifi", "template_id": "unifi_controller", "name": "Mock UniFi"},
        )
        assert status == 409

        # Explicitly enable UniFi & spawn
        status, _ = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", orch.port, "POST", "/api/packs/unifi/enable"
        )
        assert status == 200
        status, u_ep = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "unifi", "template_id": "unifi_controller", "name": "Mock UniFi"},
        )
        assert status == 201
        status, dev_list = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", u_ep["port"], "GET", "/api/s/default/stat/device"
        )
        assert status == 200 and len(dev_list["data"]) == 2

        # Explicitly enable AV Matrix & test UDP + TCP DSP
        status, _ = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", orch.port, "POST", "/api/packs/av_matrix/enable"
        )
        assert status == 200
        status, av_udp = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "av_matrix", "template_id": "udp_matrix_8zone", "name": "Lab Matrix"},
        )
        assert status == 201
        reply = await asyncio.to_thread(
            _udp_exchange, "127.0.0.1", av_udp["port"], b"0s2a01 c4.amp.outvol 1 55\r\n"
        )
        assert reply.startswith(b"0r2a01 e00")

        status, av_tcp = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "av_matrix", "template_id": "tcp_dsp_amp_12zone", "name": "Lab DSP"},
        )
        assert status == 201
        reader, writer = await asyncio.open_connection("127.0.0.1", av_tcp["port"])
        writer.write((json.dumps({"cmd": "set_zone", "zone": "1", "volume": 62, "power": True}) + "\n").encode())
        await writer.drain()
        dsp_reply = json.loads((await reader.readline()).decode())
        assert dsp_reply["ok"] is True and dsp_reply["state"]["volume"] == 62
        writer.close()
        await writer.wait_closed()

        assert (tmp_path / "state" / "orchestrator_state.json").is_file()
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_ws_orchestrator_proxy_standalone_and_validation() -> None:
    from custom_components.ha_simulator_lab.websocket_api import (
        ws_orchestrator_action,
        ws_orchestrator_status,
    )

    hass = MagicMock()
    hass.data = {
        "ha_simulator_lab": {
            "entry1": {"virtual_manager": MagicMock(), "household_sim": MagicMock(), "orchestrator_url": ""}
        }
    }
    conn = MagicMock()
    await ws_orchestrator_status(hass, conn, {"id": 1, "type": "ha_simulator_lab/orchestrator_status"})
    assert conn.send_result.call_args.args[1] == {"connected": False, "standalone": True}

    hass.data["ha_simulator_lab"]["entry1"]["orchestrator_url"] = "http://172.29.0.5:8099"
    conn.reset_mock()
    await ws_orchestrator_action(
        hass,
        conn,
        {"id": 2, "type": "ha_simulator_lab/orchestrator_action", "action": "enable_pack", "pack_id": "../bad"},
    )
    assert conn.send_error.call_args.args[1] == "invalid_input"


def test_tools_export_bundle_and_privacy_leak_scanner(tmp_path: Path) -> None:
    from tools.check_privacy_leaks import scan_repo, scan_text
    from tools.export_ha_bundle import export_from_config_dir

    # Export CLI scrubs secrets and anonymizes names/IPs/MACs
    storage = tmp_path / "ha_cfg" / ".storage"
    storage.mkdir(parents=True)
    (storage / "core.area_registry").write_text(
        json.dumps(
            {
                "version": 1,
                "key": "core.area_registry",
                "data": {"areas": [{"id": "a1", "name": "Private Study"}]},
            }
        ),
        encoding="utf-8",
    )
    (storage / "core.device_registry").write_text(
        json.dumps(
            {
                "version": 1,
                "key": "core.device_registry",
                "data": {
                    "devices": [
                        {
                            "id": "d1",
                            "hostname": "real-router.home",
                            "api_token": "secret123",
                            "ip": "192.168.1.1",
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "bundle"
    written = export_from_config_dir(tmp_path / "ha_cfg", out_dir, anonymize=True)
    assert len(written) == 2
    area_out = json.loads((out_dir / "core.area_registry.json").read_text(encoding="utf-8"))
    dev_out = json.loads((out_dir / "core.device_registry.json").read_text(encoding="utf-8"))
    assert area_out["data"]["areas"][0]["name"] == "Room 1"
    assert dev_out["data"]["devices"][0]["api_token"] == "<redacted>"
    assert dev_out["data"]["devices"][0]["hostname"] == "sim-host-1"
    assert dev_out["data"]["devices"][0]["ip"].startswith("10.250.")

    # Privacy scanner passes on this repo
    assert scan_repo(REPO_ROOT) == []

    # Privacy scanner catches synthetic leaks when not ignored
    sample = "\n".join(
        [
            "ts_ip = '100." + "64.10.20'",
            "pub = '198." + "18.0.1' if False else '8." + "8.8.8'",
            "mac = '00:11:" + "22:33:44:55'",
            "tok = 'ghp_" + "A" * 24 + "'",
        ]
    )
    kinds = {f["kind"] for f in scan_text(sample, "synthetic.py")}
    assert {"tailscale_cgnat_ip", "public_ipv4", "real_mac_address", "github_token"} == kinds
