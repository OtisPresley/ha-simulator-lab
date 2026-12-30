"""Core abstractions and dual-mode network allocator for simulator packs.

Supports two networking modes:
- ``isolated_ipam``: assigns dedicated virtual IPs on an isolated Docker bridge
  and attaches them via ``ip addr add`` (when ``NET_ADMIN`` is available),
  allowing multiple simulated devices to use standard protocol ports.
- ``port_multiplex``: binds on a single host interface (ideal for HA OS add-ons
  and local development) with unique non-privileged ports per device.
"""

from __future__ import annotations

import ipaddress
import logging
import shutil
import socket
import subprocess
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

_LOGGER = logging.getLogger(__name__)

NetworkMode = Literal["isolated_ipam", "port_multiplex"]

STANDARD_PORTS: dict[str, int] = {
    "mqtt": 1883,
    "http_rest": 8080,
    "mdns_ssdp": 1900,
    "modbus": 502,
    "snmp": 161,
    "unifi": 8443,
    "av_matrix": 8750,
}

MULTIPLEX_BASE_PORTS: dict[str, int] = {
    "mqtt": 18830,
    "http_rest": 18080,
    "mdns_ssdp": 19000,
    "modbus": 15020,
    "snmp": 11610,
    "unifi": 18443,
    "av_matrix": 18750,
}


@dataclass
class NetworkAllocation:
    """Tracks a single allocated host/port endpoint."""

    allocation_id: str
    protocol_key: str
    host: str
    port: int
    transport: str
    network_mode: NetworkMode
    ip_attached: bool = False


@dataclass
class SimulatedEndpoint:
    """Represents a live simulated protocol device endpoint."""

    device_id: str
    pack_id: str
    template_id: str
    name: str
    host: str
    port: int
    protocol: str
    network_mode: NetworkMode
    online: bool = True
    state: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _port_is_free(host: str, port: int, transport: str) -> bool:
    sock_type = socket.SOCK_DGRAM if transport.lower() == "udp" else socket.SOCK_STREAM
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, sock_type) as sock:
        if sock_type == socket.SOCK_STREAM:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


class NetworkAllocator:
    """Allocates non-conflicting IPs or multiplexed ports for simulated devices."""

    def __init__(
        self,
        mode: NetworkMode = "port_multiplex",
        *,
        bind_host: str = "0.0.0.0",
        pool_start: str = "172.29.0.100",
        pool_end: str = "172.29.0.240",
        prefix_len: int = 24,
        interface: str = "eth0",
    ) -> None:
        if mode not in ("isolated_ipam", "port_multiplex"):
            raise ValueError(f"Unsupported network mode: {mode}")
        self.mode: NetworkMode = mode
        self.bind_host = bind_host
        self.pool_start = int(ipaddress.IPv4Address(pool_start))
        self.pool_end = int(ipaddress.IPv4Address(pool_end))
        self.prefix_len = int(prefix_len)
        self.interface = interface
        self._allocations: dict[str, NetworkAllocation] = {}
        self._used_ips: set[str] = set()
        self._used_ports: set[tuple[str, int, str]] = set()
        self._ip_cmd = shutil.which("ip")

    def _run_ip_cmd(self, args: list[str]) -> bool:
        if not self._ip_cmd:
            return False
        try:
            proc = subprocess.run(
                [self._ip_cmd, *args],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def allocate(
        self,
        allocation_id: str,
        protocol_key: str,
        *,
        transport: str = "tcp",
        preferred_port: int | None = None,
        preferred_host: str | None = None,
    ) -> NetworkAllocation:
        """Allocate a host and port for a simulated device."""
        if allocation_id in self._allocations:
            return self._allocations[allocation_id]

        proto_norm = protocol_key.strip().lower()
        tx = transport.strip().lower()

        if self.mode == "isolated_ipam":
            host = self._allocate_ip(preferred_host)
            port = (
                int(preferred_port)
                if preferred_port is not None
                else STANDARD_PORTS.get(proto_norm, 18000)
            )
            attached = self._run_ip_cmd(["addr", "add", f"{host}/{self.prefix_len}", "dev", self.interface])
            if not attached:
                _LOGGER.debug(
                    "Could not attach %s/%s to %s (no NET_ADMIN or iproute2 unavailable)",
                    host,
                    self.prefix_len,
                    self.interface,
                )
            alloc = NetworkAllocation(
                allocation_id=allocation_id,
                protocol_key=proto_norm,
                host=host,
                port=port,
                transport=tx,
                network_mode=self.mode,
                ip_attached=attached,
            )
            self._used_ips.add(host)
            self._allocations[allocation_id] = alloc
            return alloc

        # port_multiplex mode
        host = preferred_host or self.bind_host
        base_port = (
            int(preferred_port)
            if preferred_port is not None
            else MULTIPLEX_BASE_PORTS.get(proto_norm, 19500)
        )
        if base_port == 0:
            sock_type = socket.SOCK_DGRAM if tx == "udp" else socket.SOCK_STREAM
            with socket.socket(socket.AF_INET, sock_type) as sock:
                sock.bind((host, 0))
                chosen_port = int(sock.getsockname()[1])
        else:
            chosen_port = base_port
            while chosen_port < 65535:
                key = (host, chosen_port, tx)
                if key not in self._used_ports and _port_is_free(host, chosen_port, tx):
                    break
                chosen_port += 1
            else:
                raise RuntimeError(f"No free {tx.upper()} ports left for {proto_norm}")

        self._used_ports.add((host, chosen_port, tx))
        alloc = NetworkAllocation(
            allocation_id=allocation_id,
            protocol_key=proto_norm,
            host=host,
            port=chosen_port,
            transport=tx,
            network_mode=self.mode,
            ip_attached=False,
        )
        self._allocations[allocation_id] = alloc
        return alloc

    def _allocate_ip(self, preferred_host: str | None) -> str:
        if preferred_host:
            ip_str = str(ipaddress.IPv4Address(preferred_host))
            if ip_str in self._used_ips:
                raise ValueError(f"IP address already allocated: {ip_str}")
            return ip_str
        for ip_int in range(self.pool_start, self.pool_end + 1):
            candidate = str(ipaddress.IPv4Address(ip_int))
            if candidate not in self._used_ips:
                return candidate
        raise RuntimeError("Isolated IPAM pool exhausted")

    def preview_next(
        self,
        protocol_key: str,
        *,
        transport: str = "tcp",
        preferred_port: int | None = None,
        preferred_host: str | None = None,
    ) -> dict[str, Any]:
        """Preview the next host/port allocation without reserving it."""
        proto_norm = protocol_key.strip().lower()
        tx = transport.strip().lower()
        if self.mode == "isolated_ipam":
            host = self._allocate_ip(preferred_host)
            port = (
                int(preferred_port)
                if preferred_port is not None
                else STANDARD_PORTS.get(proto_norm, 18000)
            )
            net = ipaddress.IPv4Network(
                f"{ipaddress.IPv4Address(self.pool_start)}/{self.prefix_len}", strict=False
            )
            return {
                "network_mode": self.mode,
                "host": host,
                "port": port,
                "subnet": str(net),
            }

        host = preferred_host or self.bind_host
        base_port = (
            int(preferred_port)
            if preferred_port is not None
            else MULTIPLEX_BASE_PORTS.get(proto_norm, 19500)
        )
        if base_port == 0:
            chosen_port = 0
        else:
            chosen_port = base_port
            while chosen_port < 65535:
                key = (host, chosen_port, tx)
                if key not in self._used_ports and _port_is_free(host, chosen_port, tx):
                    break
                chosen_port += 1
            else:
                raise RuntimeError(f"No free {tx.upper()} ports left for {proto_norm}")
        return {
            "network_mode": self.mode,
            "host": host,
            "port": chosen_port,
            "subnet": None,
        }

    def release(self, allocation_id: str) -> None:
        """Release a previously allocated host/port."""
        alloc = self._allocations.pop(allocation_id, None)
        if not alloc:
            return
        if alloc.network_mode == "isolated_ipam":
            self._used_ips.discard(alloc.host)
            if alloc.ip_attached:
                self._run_ip_cmd(["addr", "del", f"{alloc.host}/{self.prefix_len}", "dev", self.interface])
        else:
            self._used_ports.discard((alloc.host, alloc.port, alloc.transport))

    def list_allocations(self) -> list[dict[str, Any]]:
        return [asdict(a) for a in self._allocations.values()]


class PingResponderManager:
    """Manages /32 IPv4 addresses on a Linux dummy interface for real ICMP replies/timeouts."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        iface: str = "sim_lan0",
        lab_subnet: str = "172.29.0.0/24",
        subnets: tuple[str, ...] = ("10.250.1.0/24", "10.250.2.0/24"),
    ) -> None:
        self.enabled = bool(enabled)
        self.iface = iface
        self.subnets = tuple(subnets)
        self._lab_net = ipaddress.IPv4Network(lab_subnet, strict=False)
        self._ip_cmd = shutil.which("ip")
        self._iptables_cmd = shutil.which("iptables")
        self.active_ips: set[str] = set()
        if self.enabled:
            self._ensure_interface()

    def _run_cmd(self, cmd: list[str]) -> subprocess.CompletedProcess[str] | None:
        try:
            return subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as err:
            _LOGGER.debug("Command %s failed: %s", cmd, err)
            return None

    def _ensure_interface(self) -> None:
        if not self._ip_cmd:
            return
        res = self._run_cmd([self._ip_cmd, "link", "show", self.iface])
        if res is None or res.returncode != 0:
            self._run_cmd([self._ip_cmd, "link", "add", self.iface, "type", "dummy"])
        self._run_cmd([self._ip_cmd, "link", "set", self.iface, "up"])

    def _is_manageable_ip(self, ip_str: str | None) -> str | None:
        if not ip_str:
            return None
        try:
            ip_obj = ipaddress.IPv4Address(str(ip_str).strip())
        except ValueError:
            return None
        if ip_obj.is_loopback or ip_obj.is_multicast or ip_obj.is_unspecified or ip_obj.is_link_local:
            return None
        if ip_obj in self._lab_net:
            return None
        return str(ip_obj)

    def set_ip_online(self, ip_str: str | None, online: bool) -> bool:
        """Attach or detach a /32 IPv4 address on the dummy interface."""
        clean_ip = self._is_manageable_ip(ip_str)
        if not clean_ip:
            return False
        if online:
            if clean_ip in self.active_ips:
                return True
            if self.enabled and self._ip_cmd:
                res = self._run_cmd(
                    [self._ip_cmd, "addr", "add", f"{clean_ip}/32", "dev", self.iface]
                )
                if res is None or (res.returncode != 0 and "File exists" not in (res.stderr or "")):
                    return False
            self.active_ips.add(clean_ip)
            return True

        if clean_ip not in self.active_ips and not self.enabled:
            return False
        if self.enabled and self._ip_cmd:
            self._run_cmd([self._ip_cmd, "addr", "del", f"{clean_ip}/32", "dev", self.iface])
        self.active_ips.discard(clean_ip)
        return True

    def reconcile(self, online_ips: set[str]) -> dict[str, int]:
        """Reconcile active dummy IPs to match the target set of online IPv4 addresses."""
        target: set[str] = set()
        for ip_s in online_ips:
            clean = self._is_manageable_ip(ip_s)
            if clean:
                target.add(clean)
        added = 0
        removed = 0
        for ip_s in sorted(target - self.active_ips):
            if self.set_ip_online(ip_s, True):
                added += 1
        for ip_s in sorted(self.active_ips - target):
            if self.set_ip_online(ip_s, False):
                removed += 1
        return {"added": added, "removed": removed, "active": len(self.active_ips)}

    def set_endpoint_icmp_drop(self, ip_str: str | None, drop: bool) -> bool:
        """Toggle iptables DROP rule for ICMP echo requests destined to an endpoint IP."""
        if not self.enabled or not self._iptables_cmd or not ip_str:
            return False
        try:
            clean_ip = str(ipaddress.IPv4Address(str(ip_str).strip()))
        except ValueError:
            return False
        rule = ["-d", clean_ip, "-p", "icmp", "--icmp-type", "echo-request", "-j", "DROP"]
        check = self._run_cmd([self._iptables_cmd, "-C", "INPUT", *rule])
        exists = check is not None and check.returncode == 0
        if drop and not exists:
            res = self._run_cmd([self._iptables_cmd, "-A", "INPUT", *rule])
            return res is not None and res.returncode == 0
        if not drop and exists:
            res = self._run_cmd([self._iptables_cmd, "-D", "INPUT", *rule])
            return res is not None and res.returncode == 0
        return True

    def get_status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "interface": self.iface,
            "active_count": len(self.active_ips),
            "active_ips": sorted(self.active_ips),
            "subnets": list(self.subnets),
        }


class BaseSimulatorPack(ABC):
    """Abstract base class implemented by all protocol simulator packs."""

    pack_id: str = ""
    display_name: str = ""
    category: str = "open_standard"  # "open_standard" | "vendor_opt_in"
    default_enabled: bool = True
    description: str = ""
    templates: dict[str, dict[str, Any]] = {}

    def __init__(self) -> None:
        self._allocator: NetworkAllocator | None = None
        self._persist_dir: str | None = None
        self._running: bool = False
        self._devices: dict[str, SimulatedEndpoint] = {}

    @property
    def is_running(self) -> bool:
        return self._running

    async def start(self, allocator: NetworkAllocator, persist_dir: str | None = None) -> None:
        """Activate the pack with the shared network allocator."""
        self._allocator = allocator
        self._persist_dir = persist_dir
        self._running = True

    @abstractmethod
    async def stop(self) -> None:
        """Stop all live servers/listeners and release allocated endpoints."""

    @abstractmethod
    async def spawn_device(
        self,
        template_id: str,
        name: str,
        config: dict[str, Any] | None = None,
    ) -> SimulatedEndpoint:
        """Spawn a new simulated protocol device endpoint."""

    @abstractmethod
    async def update_device(self, device_id: str, patch: dict[str, Any]) -> SimulatedEndpoint:
        """Mutate state/fault settings on a running simulated device."""

    @abstractmethod
    async def remove_device(self, device_id: str) -> bool:
        """Stop and remove a simulated device endpoint."""

    def list_devices(self) -> list[dict[str, Any]]:
        """Return serialized metadata for all devices in this pack."""
        return [ep.to_dict() for ep in self._devices.values()]

    async def load_snapshot(self, payload: dict[str, Any]) -> int:
        """Optionally seed pack state from a scrubbed protocol snapshot payload."""
        return 0

    def get_status(self) -> dict[str, Any]:
        """Return pack descriptor and runtime status."""
        return {
            "pack_id": self.pack_id,
            "display_name": self.display_name,
            "category": self.category,
            "default_enabled": self.default_enabled,
            "description": self.description,
            "running": self._running,
            "device_count": len(self._devices),
            "templates": self.templates,
        }
