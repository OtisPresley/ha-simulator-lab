"""Pure-Python asyncio MQTT v3.1.1 broker simulator pack."""

from __future__ import annotations

import asyncio
import contextlib
import struct
import uuid
from typing import Any

from simulators.base import BaseSimulatorPack, NetworkAllocator, SimulatedEndpoint


def _encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length > 0:
            byte |= 0x80
        out.append(byte)
        if length == 0:
            break
    return bytes(out)


def _encode_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("!H", len(raw)) + raw


def _decode_string(data: bytes, offset: int) -> tuple[str, int]:
    (length,) = struct.unpack_from("!H", data, offset)
    offset += 2
    return data[offset : offset + length].decode("utf-8", errors="replace"), offset + length


def _topic_matches(pattern: str, topic: str) -> bool:
    pat_parts = pattern.split("/")
    top_parts = topic.split("/")
    pi = 0
    for ti, part in enumerate(top_parts):
        if pi >= len(pat_parts):
            return False
        if pat_parts[pi] == "#":
            return True
        if pat_parts[pi] not in ("+", part):
            return False
        pi += 1
        if ti == len(top_parts) - 1 and pi < len(pat_parts) and pat_parts[pi] == "#":
            return True
    return pi == len(pat_parts)


def _build_publish_packet(topic: str, payload: bytes, *, retain: bool = False) -> bytes:
    header = 0x30 | (0x01 if retain else 0x00)
    body = _encode_string(topic) + payload
    return bytes([header]) + _encode_remaining_length(len(body)) + body


async def _read_remaining_length(reader: asyncio.StreamReader) -> int:
    multiplier = 1
    value = 0
    for _ in range(4):
        raw = await reader.readexactly(1)
        digit = raw[0]
        value += (digit & 0x7F) * multiplier
        if (digit & 0x80) == 0:
            return value
        multiplier *= 128
    raise ValueError("Malformed MQTT remaining length")


class _MqttBrokerInstance:
    def __init__(self, endpoint: SimulatedEndpoint) -> None:
        self.endpoint = endpoint
        self.server: asyncio.AbstractServer | None = None
        self.retained: dict[str, str] = {}
        self.subscribers: dict[asyncio.StreamWriter, list[str]] = {}

    async def start(self) -> None:
        self.server = await asyncio.start_server(
            self._handle_client, self.endpoint.host, self.endpoint.port
        )
        sock = self.server.sockets[0]
        self.endpoint.port = int(sock.getsockname()[1])

    async def stop(self) -> None:
        for writer in list(self.subscribers):
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        self.subscribers.clear()
        if self.server is not None:
            self.server.close()
            with contextlib.suppress(Exception):
                await self.server.wait_closed()
            self.server = None

    async def publish_internal(self, topic: str, payload: str, *, retain: bool = True) -> None:
        if retain:
            self.retained[topic] = payload
            self.endpoint.state["topics"] = dict(self.retained)
        pkt = _build_publish_packet(topic, payload.encode("utf-8"), retain=retain)
        dead: list[asyncio.StreamWriter] = []
        for writer, patterns in list(self.subscribers.items()):
            if any(_topic_matches(pat, topic) for pat in patterns):
                try:
                    writer.write(pkt)
                    await writer.drain()
                except Exception:
                    dead.append(writer)
        for writer in dead:
            self.subscribers.pop(writer, None)

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if not self.endpoint.online:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            return
        self.subscribers.setdefault(writer, [])
        try:
            while self.endpoint.online:
                try:
                    first = await reader.readexactly(1)
                except asyncio.IncompleteReadError:
                    break
                pkt_type = (first[0] >> 4) & 0x0F
                flags = first[0] & 0x0F
                rem_len = await _read_remaining_length(reader)
                body = await reader.readexactly(rem_len) if rem_len > 0 else b""

                if pkt_type == 1:  # CONNECT
                    writer.write(b"\x20\x02\x00\x00")  # CONNACK accepted
                    await writer.drain()
                elif pkt_type == 12:  # PINGREQ
                    writer.write(b"\xD0\x00")  # PINGRESP
                    await writer.drain()
                elif pkt_type == 14:  # DISCONNECT
                    break
                elif pkt_type == 8:  # SUBSCRIBE
                    (pkt_id,) = struct.unpack_from("!H", body, 0)
                    offset = 2
                    grants = bytearray()
                    while offset < len(body):
                        filt, offset = _decode_string(body, offset)
                        req_qos = body[offset] if offset < len(body) else 0
                        offset += 1
                        self.subscribers[writer].append(filt)
                        grants.append(min(req_qos, 1))
                    suback_body = struct.pack("!H", pkt_id) + bytes(grants)
                    writer.write(b"\x90" + _encode_remaining_length(len(suback_body)) + suback_body)
                    await writer.drain()
                    # Deliver retained messages matching new subscription(s)
                    for topic, payload in list(self.retained.items()):
                        if any(_topic_matches(pat, topic) for pat in self.subscribers[writer]):
                            writer.write(
                                _build_publish_packet(topic, payload.encode("utf-8"), retain=True)
                            )
                    await writer.drain()
                elif pkt_type == 3:  # PUBLISH
                    qos = (flags >> 1) & 0x03
                    retain = bool(flags & 0x01)
                    topic, offset = _decode_string(body, 0)
                    pkt_id = None
                    if qos > 0:
                        (pkt_id,) = struct.unpack_from("!H", body, offset)
                        offset += 2
                    payload_bytes = body[offset:]
                    payload_str = payload_bytes.decode("utf-8", errors="replace")
                    if retain:
                        self.retained[topic] = payload_str
                        self.endpoint.state["topics"] = dict(self.retained)
                    if qos == 1 and pkt_id is not None:
                        writer.write(b"\x40\x02" + struct.pack("!H", pkt_id))  # PUBACK
                        await writer.drain()
                    await self.publish_internal(topic, payload_str, retain=False)
        except Exception:
            pass
        finally:
            self.subscribers.pop(writer, None)
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


class MqttSimulatorPack(BaseSimulatorPack):
    """Open-standard MQTT v3.1.1 broker pack."""

    pack_id = "mqtt"
    display_name = "MQTT Broker"
    category = "open_standard"
    default_enabled = True
    description = "Pure-Python MQTT v3.1.1 broker with retained topics, QoS 0/1, and wildcard subscriptions."
    templates: dict[str, dict[str, Any]] = {
        "mqtt_broker": {
            "label": "MQTT v3.1.1 Broker",
            "protocol": "mqtt",
            "default_topics": {"lab/status": "online"},
        },
        "mqtt_sensor_hub": {
            "label": "MQTT Sensor Hub Broker",
            "protocol": "mqtt",
            "default_topics": {
                "lab/sensors/temp": "71.5",
                "lab/sensors/humidity": "44.0",
            },
        },
    }

    def __init__(self) -> None:
        super().__init__()
        self._brokers: dict[str, _MqttBrokerInstance] = {}

    async def start(self, allocator: NetworkAllocator, persist_dir: str | None = None) -> None:
        await super().start(allocator, persist_dir)

    async def stop(self) -> None:
        for dev_id in list(self._brokers):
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
            raise ValueError(f"Unknown MQTT template: {template_id}")
        cfg = config or {}
        dev_id = str(cfg.get("device_id") or f"mqtt_{uuid.uuid4().hex[:8]}")
        alloc = self._allocator.allocate(
            dev_id,
            "mqtt",
            transport="tcp",
            preferred_port=cfg.get("port"),
            preferred_host=cfg.get("host"),
        )
        topics = dict(tmpl.get("default_topics", {}))
        if isinstance(cfg.get("topics"), dict):
            topics.update({str(k): str(v) for k, v in cfg["topics"].items()})
        ep = SimulatedEndpoint(
            device_id=dev_id,
            pack_id=self.pack_id,
            template_id=template_id,
            name=name or tmpl["label"],
            host=alloc.host,
            port=alloc.port,
            protocol="mqtt",
            network_mode=alloc.network_mode,
            online=True,
            state={"topics": topics},
        )
        broker = _MqttBrokerInstance(ep)
        broker.retained = dict(topics)
        await broker.start()
        self._brokers[dev_id] = broker
        self._devices[dev_id] = ep
        return ep

    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        broker = self._brokers.get(device_id)
        if not broker:
            raise KeyError(f"Unknown MQTT device: {device_id}")
        if "online" in patch:
            broker.endpoint.online = bool(patch["online"])
        if isinstance(patch.get("publish"), dict):
            pub = patch["publish"]
            topic = str(pub.get("topic") or "").strip()
            if topic:
                await broker.publish_internal(
                    topic,
                    str(pub.get("payload", "")),
                    retain=bool(pub.get("retain", True)),
                )
        return broker.endpoint

    async def remove_device(self, device_id: str) -> bool:
        broker = self._brokers.pop(device_id, None)
        self._devices.pop(device_id, None)
        if broker is not None:
            await broker.stop()
        if self._allocator is not None:
            self._allocator.release(device_id)
        return broker is not None

    async def load_snapshot(self, payload: dict[str, Any]) -> int:
        topics = payload.get("topics")
        if not isinstance(topics, dict) or not topics:
            return 0
        if not self._brokers:
            ep = await self.spawn_device("mqtt_broker", "Snapshot MQTT Broker")
            target_id = ep.device_id
        else:
            target_id = next(iter(self._brokers))
        broker = self._brokers[target_id]
        count = 0
        for topic, value in topics.items():
            await broker.publish_internal(str(topic), str(value), retain=True)
            count += 1
        return count
