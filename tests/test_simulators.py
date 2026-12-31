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
        assert status == 200 and len(dev_list["data"]) == 3

        # Explicitly enable AV Matrix & test Control4 UDP + Episode TCP DSP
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
            _udp_exchange, "127.0.0.1", av_udp["port"], b"0s2a01 c4.amp.out 01 02\r\n"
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


def _https_exchange(
    host: str, port: int, method: str, path: str, body: dict | None = None
) -> tuple[int, dict[str, str], dict]:
    import ssl

    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    req = (
        f"{method} {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(raw_body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("latin-1") + raw_body
    ctx = ssl._create_unverified_context()
    with socket.create_connection((host, port), timeout=3) as raw_sock:
        with ctx.wrap_socket(raw_sock, server_hostname=host) as sock:
            sock.sendall(req)
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
    resp_raw = b"".join(chunks)
    head_raw, payload = resp_raw.split(b"\r\n\r\n", 1)
    head_lines = head_raw.decode("latin-1").split("\r\n")
    status = int(head_lines[0].split(" ", 2)[1])
    headers: dict[str, str] = {}
    for line in head_lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status, headers, json.loads(payload.decode("utf-8")) if payload else {}


@pytest.mark.asyncio
async def test_snmp_v3_snmprec_poe_coupling_and_fault_drop() -> None:
    from pysnmp.hlapi.v3arch.asyncio import (
        CommunityData,
        ContextData,
        Integer32,
        ObjectIdentity,
        ObjectType,
        SnmpEngine,
        UdpTransportTarget,
        UsmUserData,
        get_cmd,
        set_cmd,
        usmAesCfb128Protocol,
        usmHMACSHAAuthProtocol,
    )

    from simulators.base import NetworkAllocator
    from simulators.packs.snmp_pack import SnmpSimulatorPack

    alloc = NetworkAllocator(mode="port_multiplex", bind_host="127.0.0.1")
    pack = SnmpSimulatorPack()
    await pack.start(alloc)
    try:
        ep = await pack.spawn_device("managed_switch_24p", "Core Switch", {"port": 0})
        assert ep.state["v3_enabled"] is True

        # Load typed .snmprec snapshot
        loaded = await pack.load_snapshot(
            {
                "snmprec": (
                    "1.3.6.1.4.1.99999.1.0|64|10.250.9.9\n"
                    "1.3.6.1.4.1.99999.2.0|70|9876543210\n"
                    "1.3.6.1.4.1.99999.3.0|66|42\n"
                )
            }
        )
        assert loaded == 3

        cli_eng = SnmpEngine()
        target = await UdpTransportTarget.create(("127.0.0.1", ep.port), timeout=2, retries=0)

        # SNMPv3 USM SHA+AES GET sysName + custom Counter64
        v3_auth = UsmUserData(
            "simadmin",
            authKey="simauthpass123",
            privKey="simprivpass123",
            authProtocol=usmHMACSHAAuthProtocol,
            privProtocol=usmAesCfb128Protocol,
        )
        err_ind, err_stat, _, vbs = await get_cmd(
            cli_eng,
            v3_auth,
            target,
            ContextData(),
            ObjectType(ObjectIdentity("1.3.6.1.2.1.1.5.0")),
            ObjectType(ObjectIdentity("1.3.6.1.4.1.99999.2.0")),
        )
        assert not err_ind and not err_stat
        assert str(vbs[0][1]) == "Core Switch"
        assert int(vbs[1][1]) == 9876543210

        # SNMPv2c SET ifAdminStatus=2 couples ifOperStatus=2
        err_ind, err_stat, _, _ = await set_cmd(
            cli_eng,
            CommunityData("public"),
            target,
            ContextData(),
            ObjectType(ObjectIdentity("1.3.6.1.2.1.2.2.1.7.1"), Integer32(2)),
        )
        assert not err_ind and not err_stat
        _, _, _, vbs = await get_cmd(
            cli_eng,
            CommunityData("public"),
            target,
            ContextData(),
            ObjectType(ObjectIdentity("1.3.6.1.2.1.2.2.1.8.1")),
        )
        assert int(vbs[0][1]) == 2

        # PoE disable updates port draw & chassis consumption
        before_poe = ep.state["poe_used_w"]
        await set_cmd(
            cli_eng,
            CommunityData("public"),
            target,
            ContextData(),
            ObjectType(ObjectIdentity("1.3.6.1.2.1.105.1.1.1.3.1.1"), Integer32(2)),
        )
        assert ep.state["poe_used_w"] < before_poe

        # Fault injection: CPU, temp, ARP/FDB inject + remove
        await pack.update_device(
            ep.device_id,
            {
                "cpu_pct": 88.5,
                "temp_c": 61,
                "arp_fdb_inject": {"mac": "02:00:00:00:99:01", "ip": "10.250.1.99", "if_index": 3, "vlan": 10},
            },
        )
        assert ep.state["cpu_pct"] in (88.0, 89.0)
        assert ep.state["temp_c"] == 61
        await pack.update_device(ep.device_id, {"arp_fdb_remove": {"mac": "02:00:00:00:99:01", "ip": "10.250.1.99"}})

        # Offline fault silently drops packets
        await pack.update_device(ep.device_id, {"online": False})
        err_ind, _, _, _ = await get_cmd(
            cli_eng,
            CommunityData("public"),
            target,
            ContextData(),
            ObjectType(ObjectIdentity("1.3.6.1.2.1.1.5.0")),
        )
        assert bool(err_ind)
    finally:
        await pack.stop()


@pytest.mark.asyncio
async def test_control4_episode_sddp_wire_protocols() -> None:
    from simulators.base import NetworkAllocator
    from simulators.packs.av_matrix_pack import AvMatrixSimulatorPack

    alloc = NetworkAllocator(mode="port_multiplex", bind_host="127.0.0.1")
    pack = AvMatrixSimulatorPack()
    await pack.start(alloc)
    try:
        # 1. Control4 8-zone amp
        c4 = await pack.spawn_device("c4_8zone_amp", "Lab C4 Amp", {"port": 0, "strict_seq_drop": True})
        assert b"c4:amp" in pack._c4_instances[c4.device_id][2].build_sddp_response()

        sy_info = await asyncio.to_thread(_udp_exchange, "127.0.0.1", c4.port, b"0g2a01 c4.sy.info\r\n")
        assert b"0r2a01 000 c4.sy.info" in sy_info and b"c4-16amp3-b" in sy_info

        r_out = await asyncio.to_thread(_udp_exchange, "127.0.0.1", c4.port, b"0s2a02 c4.amp.out 01 02\r\n")
        assert r_out.startswith(b"0r2a02 e00")
        r_vol = await asyncio.to_thread(_udp_exchange, "127.0.0.1", c4.port, b"0s2a03 c4.amp.chvol 01 db\r\n")
        assert r_vol.startswith(b"0r2a03 e00")
        r_trb = await asyncio.to_thread(_udp_exchange, "127.0.0.1", c4.port, b"0s2a04 c4.amp.trebgain 01 fd\r\n")
        assert r_trb.startswith(b"0r2a04 e00")
        assert c4.state["zones"]["1"]["source"] == 2
        assert c4.state["zones"]["1"]["volume_pct"] == 64  # 0xdb (219) - 155
        assert c4.state["zones"]["1"]["treble"] == -3  # signed 0xfd

        bulk_vol = await asyncio.to_thread(_udp_exchange, "127.0.0.1", c4.port, b"0g2a05 c4.amp.avol\r\n")
        assert b"0r2a05 000 c4.amp.avol db " in bulk_vol

        # Duplicate sequence silently drops when strict_seq_drop=True
        with pytest.raises(socket.timeout):
            await asyncio.to_thread(_udp_exchange, "127.0.0.1", c4.port, b"0s2a04 c4.amp.trebgain 01 00\r\n")

        # 2. Control4 16-zone matrix switch
        sw = await pack.spawn_device("c4_16zams_matrix", "Lab 16ZAMS", {"port": 0})
        r_sw = await asyncio.to_thread(_udp_exchange, "127.0.0.1", sw.port, b"0s1701 c4.asw.out 0a 03\r\n")
        assert r_sw.startswith(b"0r1701 e00")
        assert sw.state["zones"]["10"]["source"] == 3

        # 3. Episode Response DSP (\x00-framed TCP JSON)
        ep_amp = await pack.spawn_device("ea_rsp_12d", "Lab Episode DSP", {"port": 0})
        assert b"episode:amp" in pack._ep_instances[ep_amp.device_id][1].build_sddp_response()

        reader, writer = await asyncio.open_connection("127.0.0.1", ep_amp.port)

        async def _send_ep(obj: dict) -> dict:
            writer.write((json.dumps(obj) + "\x00").encode("utf-8"))
            await writer.drain()
            return json.loads((await reader.readline()).decode("utf-8"))

        # Unauthenticated returns 402
        assert (await _send_ep({"type": "get_ampname"}))["status"] == 402
        assert (await _send_ep({"type": "login", "username": "episode", "password": ""}))["status"] == 200
        assert (await _send_ep({"type": "get_ampname"}))["value"] == "EA-RSP-12D-100"
        assert (await _send_ep({"type": "set_outputsource1", "value": [{"index": 0, "value": "1"}]}))["status"] == 200
        assert (await _send_ep({"type": "set_outputvol", "value": [{"index": 0, "value": "55"}]}))["status"] == 200
        assert (await _send_ep({"type": "set_dsppreset", "value": [{"index": 0, "value": "Rock"}]}))["status"] == 200
        assert (await _send_ep({"type": "get_outputvol"}))["value"][0]["value"] == "55"
        assert (await _send_ep({"type": "get_dsppreset"}))["value"][0]["value"] == "Rock"
        # Standby returns status 700
        assert (await _send_ep({"type": "set_powerstatus", "value": "0"}))["status"] == 200
        assert (await _send_ep({"type": "get_powerstatus"}))["status"] == 700
        assert (await _send_ep({"type": "get_outputvol"}))["status"] == 700
        writer.close()
        await writer.wait_closed()
    finally:
        await pack.stop()


@pytest.mark.asyncio
async def test_unifi_https_proxy_wss_and_mesh_cascade() -> None:
    import base64
    import ssl

    from simulators.base import NetworkAllocator
    from simulators.packs.unifi_pack import UniFiSimulatorPack

    alloc = NetworkAllocator(mode="port_multiplex", bind_host="127.0.0.1")
    pack = UniFiSimulatorPack()
    await pack.start(alloc)
    try:
        ep = await pack.spawn_device("unifi_controller", "Lab UniFi", {"port": 0, "https_port": 0})
        assert ep.state["tls_enabled"] is True
        https_port = ep.state["https_port"]

        # UniFi OS HTTPS login with cookie + CSRF token
        status, hdrs, login = await asyncio.to_thread(
            _https_exchange,
            "127.0.0.1",
            https_port,
            "POST",
            "/proxy/network/api/auth/login",
            {"username": "admin", "password": "secret"},
        )
        assert status == 200 and login["isSuperAdmin"] is True
        assert "unifises=" in hdrs.get("set-cookie", "")
        assert "x-csrf-token" in hdrs

        status, _, sites = await asyncio.to_thread(_https_exchange, "127.0.0.1", https_port, "GET", "/api/self/sites")
        assert status == 200 and sites["data"][0]["name"] == "default"
        for key in ("attr_hidden_id", "attr_no_delete", "_id", "desc", "name", "role"):
            assert key in sites["data"][0]

        status, _, sysinfo = await asyncio.to_thread(
            _https_exchange, "127.0.0.1", https_port, "GET", "/proxy/network/api/s/default/stat/sysinfo"
        )
        assert status == 200
        for key in (
            "anonymous_controller_id",
            "hostname",
            "ip_addrs",
            "is_cloud_console",
            "name",
            "previous_version",
            "ubnt_device_type",
            "update_available",
            "uptime",
            "version",
        ):
            assert key in sysinfo["data"][0]

        status, _, wlans = await asyncio.to_thread(
            _https_exchange,
            "127.0.0.1",
            https_port,
            "PUT",
            "/proxy/network/api/s/default/rest/wlanconf/wlan_guest",
            {"enabled": False},
        )
        assert status == 200 and wlans["data"][0]["enabled"] is False
        status, _, all_wlans = await asyncio.to_thread(
            _https_exchange,
            "127.0.0.1",
            https_port,
            "GET",
            "/proxy/network/api/s/default/rest/wlanconf",
        )
        assert status == 200 and len(all_wlans["data"]) >= 1
        for key in (
            "dtim_mode",
            "dtim_na",
            "dtim_ng",
            "group_rekey",
            "mac_filter_policy",
            "schedule",
            "usergroup_id",
            "wlangroup_id",
            "x_iapp_key",
            "x_passphrase",
        ):
            assert key in all_wlans["data"][0]

        # Connect RFC 6455 WebSocket over TLS and receive live sta:sync event
        ws_key = base64.b64encode(b"0123456789abcdef").decode("ascii")
        ssl_ctx = ssl._create_unverified_context()
        reader, writer = await asyncio.open_connection("127.0.0.1", https_port, ssl=ssl_ctx)
        writer.write(
            (
                "GET /proxy/network/wss/s/default/events HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{https_port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {ws_key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            ).encode("latin-1")
        )
        await writer.drain()
        hs = await reader.readuntil(b"\r\n\r\n")
        assert b"101 Switching Protocols" in hs

        # Trigger stamgr block-sta and confirm WS event + client removal from stat/sta
        status, _, _ = await asyncio.to_thread(
            _https_exchange,
            "127.0.0.1",
            https_port,
            "POST",
            "/proxy/network/api/s/default/cmd/stamgr",
            {"cmd": "block-sta", "mac": "02:00:00:00:02:03"},
        )
        assert status == 200
        b1, b2 = await asyncio.wait_for(reader.readexactly(2), timeout=3)
        assert (b1 & 0x0F) == 1
        flen = b2 & 0x7F
        if flen == 126:
            (flen,) = struct.unpack("!H", await reader.readexactly(2))
        ws_payload = json.loads((await reader.readexactly(flen)).decode("utf-8"))
        assert ws_payload["meta"]["message"] == "sta:sync"
        writer.close()
        await writer.wait_closed()

        # Wireless mesh cascade: Lab AP Main (01:01) offline drops mesh child Lab AP Garage (01:03) & clients
        await pack.update_device(ep.device_id, {"ap_state": {"mac": "02:00:00:00:01:01", "online": False}})
        status, _, devs = await asyncio.to_thread(
            _https_exchange, "127.0.0.1", https_port, "GET", "/proxy/network/api/s/default/stat/device"
        )
        for dev in devs["data"]:
            for key in (
                "version",
                "considered_lost_at",
                "device_id",
                "mac",
                "model",
                "state",
                "sys_stats",
                "system-stats",
                "uplink",
            ):
                assert key in dev
            assert isinstance(dev["system-stats"], dict)
        states = {d["mac"]: d["state"] for d in devs["data"]}
        assert states["02:00:00:00:01:01"] == 0
        assert states["02:00:00:00:01:03"] == 0  # mesh child cascaded offline
        assert states["02:00:00:00:01:02"] == 1  # wired sibling stays online
        status, _, sta = await asyncio.to_thread(
            _https_exchange, "127.0.0.1", https_port, "GET", "/proxy/network/api/s/default/stat/sta"
        )
        # Only 02:04 on AP Upstairs remains (02:03 blocked; 01:01 & 01:03 offline)
        assert [c["mac"] for c in sta["data"]] == ["02:00:00:00:02:04"]
    finally:
        await pack.stop()


def test_ping_responder_manager_lifecycle() -> None:
    from simulators.base import PingResponderManager

    with patch("simulators.base.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        mgr = PingResponderManager(enabled=True, iface="sim_lan_test", lab_subnet="172.29.0.0/24")
        mgr._ip_cmd = "/sbin/ip"
        mgr._iptables_cmd = "/sbin/iptables"

        assert mgr.set_ip_online("10.250.1.50", True) is True
        # Lab subnet (172.29.0.x) and loopback must be excluded
        assert mgr.set_ip_online("172.29.0.10", True) is False
        assert mgr.set_ip_online("127.0.0.1", True) is False
        assert mgr.active_ips == {"10.250.1.50"}

        res = mgr.reconcile({"10.250.1.51", "10.250.2.53", "172.29.0.5"})
        assert res == {"added": 2, "removed": 1, "active": 2}
        assert mgr.active_ips == {"10.250.1.51", "10.250.2.53"}

        # Endpoint ICMP drop rule toggle
        assert mgr.set_endpoint_icmp_drop("172.29.0.100", True) is True
        assert mgr.set_endpoint_icmp_drop("172.29.0.100", False) is True
        status = mgr.get_status()
        assert status["enabled"] is True and status["active_count"] == 2


@pytest.mark.asyncio
async def test_orchestrator_cross_sim_cascade_and_snmp_set_event_bus(tmp_path: Path) -> None:
    from pysnmp.hlapi.v3arch.asyncio import (
        CommunityData,
        ContextData,
        Integer32,
        ObjectIdentity,
        ObjectType,
        SnmpEngine,
        UdpTransportTarget,
        set_cmd,
    )

    from simulators.orchestrator import OrchestratorServer

    orch = OrchestratorServer(
        host="127.0.0.1",
        port=0,
        network_mode="port_multiplex",
        bind_host="127.0.0.1",
        persist_dir=str(tmp_path / "state"),
        manage_ping=False,
    )
    await orch.start()
    try:
        # Enable UniFi and spawn SNMP switch, SNMP gateway, and UniFi controller
        status, _ = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", orch.port, "POST", "/api/packs/unifi/enable"
        )
        assert status == 200
        _, sw_ep = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "snmp", "template_id": "managed_switch_24p", "name": "Core Switch"},
        )
        _, gw_ep = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "snmp", "template_id": "network_gateway", "name": "Lab Gateway"},
        )
        _, u_ep = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "unifi", "template_id": "unifi_controller", "name": "Lab UniFi"},
        )

        # Initial reconciliation populates PingResponder & ARP/FDB for all 3 APs + 6 clients
        assert len(orch.ping_responder.active_ips) == 9
        sw_mib = orch._snmp_pack().get_mib(sw_ep["device_id"])
        gw_mib = orch._snmp_pack().get_mib(gw_ep["device_id"])
        assert "02:00:00:00:01:01" in sw_mib.get_port_macs(1)
        assert "02:00:00:00:02:01" in sw_mib.get_port_macs(1)
        assert "02:00:00:00:02:05" in sw_mib.get_port_macs(1)  # mesh child client
        assert (1, 3, 6, 1, 2, 1, 4, 22, 1, 3, 1, 10, 250, 1, 10) in gw_mib.store

        # Disable PoE on switch port 1 -> cascades Lab AP Main + mesh child Garage + 4 clients
        status, _ = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "PATCH",
            f"/api/devices/{sw_ep['device_id']}",
            {"port": {"if_index": 1, "poe_enabled": False}},
        )
        assert status == 200
        ctrl = orch._unifi_pack().get_controller_state(u_ep["device_id"])
        dev_states = {d["mac"]: d["state"] for d in ctrl.get_devices()}
        assert dev_states["02:00:00:00:01:01"] == 0
        assert dev_states["02:00:00:00:01:03"] == 0
        assert dev_states["02:00:00:00:01:02"] == 1
        # Only AP Upstairs clients (02:03, 02:04) stay active
        assert {c["mac"] for c in ctrl.get_active_clients()} == {
            "02:00:00:00:02:03",
            "02:00:00:00:02:04",
        }
        # ARP/FDB purged & ICMP detached for dropped APs/clients
        assert "02:00:00:00:01:01" not in sw_mib.get_port_macs(1)
        assert "02:00:00:00:02:01" not in sw_mib.get_port_macs(1)
        assert (1, 3, 6, 1, 2, 1, 4, 22, 1, 3, 1, 10, 250, 1, 10) not in gw_mib.store
        assert "10.250.1.10" not in orch.ping_responder.active_ips
        assert "10.250.1.50" not in orch.ping_responder.active_ips
        assert "10.250.1.11" in orch.ping_responder.active_ips
        assert "10.250.1.52" in orch.ping_responder.active_ips

        # Re-enable PoE on port 1 via REAL wire-level SNMPv2c SET
        cli_eng = SnmpEngine()
        target = await UdpTransportTarget.create(("127.0.0.1", sw_ep["port"]), timeout=2, retries=0)
        err_ind, err_stat, _, _ = await set_cmd(
            cli_eng,
            CommunityData("public"),
            target,
            ContextData(),
            ObjectType(ObjectIdentity("1.3.6.1.2.1.105.1.1.1.3.1.1"), Integer32(1)),
        )
        assert not err_ind and not err_stat
        await orch.flush_coupling()

        dev_states = {d["mac"]: d["state"] for d in ctrl.get_devices()}
        assert dev_states["02:00:00:00:01:01"] == 1
        assert dev_states["02:00:00:00:01:03"] == 1
        assert len(ctrl.get_active_clients()) == 6
        assert len(orch.ping_responder.active_ips) == 9
        assert "02:00:00:00:01:01" in sw_mib.get_port_macs(1)
        assert (1, 3, 6, 1, 2, 1, 4, 22, 1, 3, 1, 10, 250, 1, 10) in gw_mib.store
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_orchestrator_chaos_engines_ipam_preview_and_scenarios(tmp_path: Path) -> None:
    from simulators.orchestrator import OrchestratorServer

    orch = OrchestratorServer(
        host="127.0.0.1",
        port=0,
        network_mode="port_multiplex",
        bind_host="127.0.0.1",
        persist_dir=str(tmp_path / "state"),
        manage_ping=False,
    )
    await orch.start()
    try:
        await asyncio.to_thread(_http_exchange, "127.0.0.1", orch.port, "POST", "/api/packs/unifi/enable")
        await asyncio.to_thread(_http_exchange, "127.0.0.1", orch.port, "POST", "/api/packs/av_matrix/enable")
        _, sw_ep = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "snmp", "template_id": "managed_switch_8p", "name": "Edge Switch"},
        )
        await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "snmp", "template_id": "network_gateway", "name": "Edge GW"},
        )
        await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "unifi", "template_id": "unifi_controller", "name": "Edge UniFi"},
        )
        _, av_ep = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "av_matrix", "template_id": "c4_8zone_amp", "name": "Edge C4"},
        )

        # 1. Auto-Roam moves client & syncs switch FDB
        status, roam_res = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", orch.port, "POST", "/api/auto-roam/trigger", {"count": 1}
        )
        assert status == 200 and len(roam_res["roamed"]) == 1
        assert roam_res["status"]["roam_count"] == 1

        # 2. Auto-Outage takes target offline & disabling restores it
        await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/auto-outage",
            {"enabled": True, "scope": "clients", "count": 1},
        )
        status, out_res = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", orch.port, "POST", "/api/auto-outage/trigger", {"count": 1}
        )
        assert status == 200 and len(out_res["outaged"]) == 1
        status, disabled_out = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", orch.port, "POST", "/api/auto-outage", {"enabled": False}
        )
        assert status == 200 and disabled_out["active_outages"] == []

        # 3. Telemetry drift updates CPU & temp
        status, tel_res = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", orch.port, "POST", "/api/telemetry-sim/trigger", {}
        )
        assert status == 200 and tel_res["status"]["ticks"] == 1 and len(tel_res["updated"]) == 2

        # 4. Port error/flap stress increments error counters & restores port
        status, ps_res = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/port-stress",
            {"device_id": sw_ep["device_id"], "if_index": 3, "mode": "both", "error_burst": 40},
        )
        assert status == 200
        status, ps_tick = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/port-stress/trigger",
            {"down_window": 0.05},
        )
        assert status == 200 and ps_tick["ok"] is True
        sw_mib = orch._snmp_pack().get_mib(sw_ep["device_id"])
        port3 = next(p for p in sw_mib.get_ports_summary() if p["if_index"] == 3)
        assert port3["in_errors"] >= 40 and port3["oper_up"] is True

        # 5. IPAM preview returns synthetic 02: MAC & valid port/IP
        status, prev_snmp = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", orch.port, "POST", "/api/ipam/preview", {"pack_id": "snmp"}
        )
        assert status == 200 and prev_snmp["suggested_mac"].startswith("02:")
        assert prev_snmp["suggested_port"] >= 11610
        status, prev_cli = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/ipam/preview",
            {"pack_id": "unifi_client", "is_guest": True},
        )
        assert status == 200 and prev_cli["suggested_host"].startswith("10.250.2.")

        # 6. All 7 1-click scenarios
        for sc_id in (
            "poe_cut_main_ap",
            "restore_main_ap",
            "wan_gateway_outage",
            "high_switch_thermal_load",
            "av_party_mode",
            "av_all_zones_off",
            "reset_all",
        ):
            status, sc_res = await asyncio.to_thread(
                _http_exchange,
                "127.0.0.1",
                orch.port,
                "POST",
                "/api/scenarios/run",
                {"scenario_id": sc_id},
            )
            assert status == 200 and sc_res["scenario"] == sc_id

        av_dev = orch._av_pack()._devices[av_ep["device_id"]]
        assert av_dev.state["active_zones"] == 0
        assert len(orch.ping_responder.active_ips) == 9
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_credentials_multi_switch_topology_and_ws_proxy(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock

    from custom_components.ha_simulator_lab.websocket_api import ws_orchestrator_action
    from simulators.orchestrator import OrchestratorServer

    orch = OrchestratorServer(
        host="127.0.0.1",
        port=0,
        network_mode="port_multiplex",
        bind_host="127.0.0.1",
        enabled_packs=["snmp", "unifi"],
        persist_dir=str(tmp_path / "topo_state"),
        manage_ping=False,
    )
    await orch.start()
    try:
        _, sw1 = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "snmp", "template_id": "managed_switch_24p", "name": "Core Switch"},
        )
        _, sw2 = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "snmp", "template_id": "managed_switch_8p", "name": "Office Switch"},
        )
        _, gw = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "snmp", "template_id": "network_gateway", "name": "Lab Gateway"},
        )
        await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/devices",
            {"pack_id": "unifi", "template_id": "unifi_controller", "name": "Lab UniFi"},
        )

        # Credentials & unique bridge MACs exposed in SNMP endpoint state
        for ep in (sw1, sw2, gw):
            st = ep["state"]
            assert st["community"] == "public"
            assert st["v3_user"] == "simadmin"
            assert st["v3_auth_protocol"] == "SHA"
            assert st["v3_auth_key"] == "simauthpass123"
            assert st["v3_priv_protocol"] == "AES"
            assert st["v3_priv_key"] == "simprivpass123"
            assert st["bridge_mac"].startswith("02:10:")
        assert sw1["state"]["bridge_mac"] != sw2["state"]["bridge_mac"]

        # Attach a device onto secondary switch port 3 with auto IPAM/MAC
        status, att_res = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/topology/attach",
            {"switch_id": sw2["device_id"], "if_index": 3, "name": "Office NAS", "vlan": 10},
        )
        assert status == 200 and att_res["ok"] is True
        att = att_res["attachment"]
        assert att["mac"].startswith("02:") and att["ip"].startswith("10.250.1.")
        mib2 = orch._snmp_pack().get_mib(sw2["device_id"])
        gw_mib = orch._snmp_pack().get_mib(gw["device_id"])
        assert att["mac"] in mib2.get_port_macs(3)
        assert gw_mib.get_arp_table().get(att["mac"]) == att["ip"]
        assert att["ip"] in orch.ping_responder.active_ips

        # Port down cascades & port up restores persisted attachment
        await orch._snmp_pack().update_device(sw2["device_id"], {"port": {"if_index": 3, "oper_up": False}})
        await orch.flush_coupling()
        assert att["mac"] not in mib2.get_port_macs(3)
        await orch._snmp_pack().update_device(sw2["device_id"], {"port": {"if_index": 3, "oper_up": True}})
        await orch.flush_coupling()
        assert att["mac"] in mib2.get_port_macs(3)

        # Bind UniFi AP Main to secondary switch port 2
        status, bind_res = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/topology/bind-ap",
            {"ap_mac": "02:00:00:00:01:01", "switch_id": sw2["device_id"], "if_index": 2},
        )
        assert status == 200 and bind_res["ok"] is True
        assert "02:00:00:00:01:01" in mib2.get_port_macs(2)

        # Create & remove bidirectional LLDP + FDB switch uplink
        status, link_res = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/topology/link-switches",
            {
                "device_a": sw1["device_id"],
                "port_a": 24,
                "device_b": sw2["device_id"],
                "port_b": 8,
            },
        )
        assert status == 200 and link_res["ok"] is True
        mib1 = orch._snmp_pack().get_mib(sw1["device_id"])
        assert mib1.get_lldp_neighbors()[24]["sys_name"] == "Office Switch"
        assert mib2.get_lldp_neighbors()[8]["sys_name"] == "Core Switch"
        assert sw2["state"]["bridge_mac"] in mib1.get_port_macs(24)
        assert sw1["state"]["bridge_mac"] in mib2.get_port_macs(8)

        # Detach device cleans FDB/ARP/ICMP
        status, det_res = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/topology/detach",
            {"mac": att["mac"]},
        )
        assert status == 200 and det_res["ok"] is True
        assert att["mac"] not in mib2.get_port_macs(3)
        assert att["mac"] not in gw_mib.get_arp_table()

        # Unlink removes bidirectional LLDP & bridge FDB entries
        status, unl_res = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/topology/unlink-switches",
            {"id": link_res["link"]["id"]},
        )
        assert status == 200 and unl_res["ok"] is True
        assert 24 not in mib1.get_lldp_neighbors()
        assert 8 not in mib2.get_lldp_neighbors()

        # Verify WS proxy accepts all 8 topology actions
        hass = MagicMock()
        hass.data = {"ha_simulator_lab": {"e1": {"virtual_manager": MagicMock(), "orchestrator_url": "http://127.0.0.1:8099"}}}
        conn = MagicMock()
        mock_req = AsyncMock(return_value=(200, {"ok": True}))
        with patch("custom_components.ha_simulator_lab.websocket_api._async_orch_request", mock_req):
            for idx, (act, route) in enumerate(
                [
                    ("topology_attach", "/api/topology/attach"),
                    ("topology_detach", "/api/topology/detach"),
                    ("topology_bind_ap", "/api/topology/bind-ap"),
                    ("topology_link_switches", "/api/topology/link-switches"),
                    ("topology_unlink_switches", "/api/topology/unlink-switches"),
                    ("topology_auto_wire", "/api/topology/auto-wire"),
                    ("topology_generate_wired", "/api/topology/generate-wired"),
                    ("topology_clear_wired", "/api/topology/clear-wired"),
                ],
                start=1,
            ):
                await ws_orchestrator_action(
                    hass,
                    conn,
                    {"id": idx, "type": "ha_simulator_lab/orchestrator_action", "action": act, "payload": {}},
                )
                assert mock_req.call_args.args[3] == route

        # Standard MIB completeness: ipForwarding & unique per-switch ifPhysAddress
        gw_fwd = gw_mib.get_live((1, 3, 6, 1, 2, 1, 4, 1, 0))
        sw_fwd = mib1.get_live((1, 3, 6, 1, 2, 1, 4, 1, 0))
        assert gw_fwd == ("2", 1)
        assert sw_fwd == ("2", 2)
        assert mib1.get_live((1, 3, 6, 1, 2, 1, 2, 2, 1, 6, 1)) != mib2.get_live(
            (1, 3, 6, 1, 2, 1, 2, 2, 1, 6, 1)
        )

        # Auto-wire links primary switch <-> gateway & secondary switch <-> primary switch
        status, aw_res = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", orch.port, "POST", "/api/topology/auto-wire", {}
        )
        assert status == 200 and aw_res["ok"] is True and len(aw_res["links"]) == 2
        assert mib1.get_lldp_neighbors()[24]["sys_cap_hex"] == "2800"
        assert mib1.get_lldp_neighbors()[23]["sys_cap_hex"] == "2000"
        assert mib1.get_lldp_neighbors()[1]["sys_cap_hex"] == "3000"  # UniFi AP WLAN cap

        # Standalone AP attachment sets LLDP WLAN AP bit (0x10 -> 3000)
        status, sap_res = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/topology/attach",
            {"switch_id": sw2["device_id"], "if_index": 2, "name": "Office Standalone AP", "kind": "ap"},
        )
        assert status == 200 and sap_res["ok"] is True
        assert mib2.get_lldp_neighbors()[2]["sys_cap_hex"] == "3000"
        assert mib2.get_lldp_neighbors()[2]["sys_name"] == "Office Standalone AP"

        # Generate random non-WiFi wired devices (pure FDB/ARP/ICMP, NOT added to UniFi clients)
        u_ctrl = orch._unifi_pack().get_controller_state()
        unifi_clients_before = len(u_ctrl.data["clients"])
        status, gen_res = await asyncio.to_thread(
            _http_exchange,
            "127.0.0.1",
            orch.port,
            "POST",
            "/api/topology/generate-wired",
            {"count": 4, "switch_id": "all", "vlan_mode": "mixed"},
        )
        assert status == 200 and gen_res["count"] == 4
        assert len(u_ctrl.data["clients"]) == unifi_clients_before
        for dev in gen_res["created"]:
            t_mib = orch._snmp_pack().get_mib(dev["switch_id"])
            assert dev["mac"] in t_mib.get_port_macs(dev["if_index"])
            assert gw_mib.get_arp_table().get(dev["mac"]) == dev["ip"]
            assert dev["ip"] in orch.ping_responder.active_ips

        # Clear wired removes both random wired devices & standalone AP (and its LLDP entry)
        status, clr_res = await asyncio.to_thread(
            _http_exchange, "127.0.0.1", orch.port, "POST", "/api/topology/clear-wired", {}
        )
        assert status == 200 and clr_res["removed"] == 5
        assert 2 not in mib2.get_lldp_neighbors()
    finally:
        await orch.stop()
