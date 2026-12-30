"""Registry of open-standard and opt-in vendor simulator packs."""

from __future__ import annotations

from simulators.base import BaseSimulatorPack

from .av_matrix_pack import AvMatrixSimulatorPack
from .http_rest_pack import HttpRestSimulatorPack
from .mdns_ssdp_pack import MdnsSsdpSimulatorPack
from .modbus_pack import ModbusSimulatorPack
from .mqtt_pack import MqttSimulatorPack
from .snmp_pack import SnmpSimulatorPack
from .unifi_pack import UniFiSimulatorPack

PACK_REGISTRY: dict[str, type[BaseSimulatorPack]] = {
    "mqtt": MqttSimulatorPack,
    "http_rest": HttpRestSimulatorPack,
    "mdns_ssdp": MdnsSsdpSimulatorPack,
    "modbus": ModbusSimulatorPack,
    "snmp": SnmpSimulatorPack,
    "unifi": UniFiSimulatorPack,
    "av_matrix": AvMatrixSimulatorPack,
}

DEFAULT_OPEN_PACKS: tuple[str, ...] = tuple(
    pid for pid, cls in PACK_REGISTRY.items() if cls.default_enabled
)


def get_pack_class(pack_id: str) -> type[BaseSimulatorPack]:
    """Return the simulator pack class for ``pack_id``."""
    key = str(pack_id or "").strip().lower()
    if key not in PACK_REGISTRY:
        raise KeyError(f"Unknown simulator pack: {pack_id}")
    return PACK_REGISTRY[key]


__all__ = ["DEFAULT_OPEN_PACKS", "PACK_REGISTRY", "get_pack_class"]
