#!/usr/bin/env python3
"""Stdlib-only CLI to export sanitized Home Assistant registry/state bundles.

Supports three acquisition modes:
  1. ``--config-dir /path/to/config``  (reads local ``.storage/core.*_registry``)
  2. ``--ssh-target user@host``        (reads remote ``/config/.storage/core.*_registry`` via SSH)
  3. ``--ha-url http://host:8123``     (fetches ``GET /api/states`` using ``--token`` or ``$HA_TOKEN``)

Secrets are always scrubbed before writing. Pass ``--anonymize`` to also replace
IPs, MACs, SSIDs, hostnames, serial numbers, and floor/area/entity names with
deterministic synthetic values.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REGISTRY_FILES: tuple[str, ...] = (
    "core.floor_registry",
    "core.area_registry",
    "core.device_registry",
    "core.entity_registry",
)

_SECRET_KEY_RE = re.compile(
    r"(?:password|passwd|secret|token|api[_-]?key|auth(?:orization)?|cookie|"
    r"passphrase|psk|community|pin|lock[_-]?code|private[_-]?key)",
    re.IGNORECASE,
)
_IPV4_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b"
)
_MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
_SSID_KEYS = frozenset({"ssid", "wifi_ssid"})
_COORD_KEYS = frozenset({"latitude", "longitude", "lat", "lon"})
_HOST_KEYS = frozenset({"hostname", "host", "dns_name"})
_SERIAL_KEYS = frozenset({"serial", "serial_number"})


def scrub_secrets(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            str(k): ("<redacted>" if _SECRET_KEY_RE.search(str(k)) else scrub_secrets(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [scrub_secrets(item) for item in obj]
    return obj


class _Anonymizer:
    def __init__(self) -> None:
        self._ips: dict[str, str] = {}
        self._macs: dict[str, str] = {}
        self._hosts: dict[str, str] = {}
        self._serials: dict[str, str] = {}

    def _ip(self, val: str) -> str:
        if val not in self._ips:
            n = len(self._ips) + 1
            self._ips[val] = f"10.250.{((n - 1) // 250) + 1}.{((n - 1) % 250) + 1}"
        return self._ips[val]

    def _mac(self, val: str) -> str:
        norm = val.lower().replace("-", ":")
        if norm not in self._macs:
            n = len(self._macs) + 1
            self._macs[norm] = f"02:00:00:{(n >> 16) & 0xFF:02x}:{(n >> 8) & 0xFF:02x}:{n & 0xFF:02x}"
        return self._macs[norm]

    def _host(self, val: str) -> str:
        norm = val.strip().lower()
        if norm not in self._hosts:
            self._hosts[norm] = f"sim-host-{len(self._hosts) + 1}"
        return self._hosts[norm]

    def _serial(self, val: str) -> str:
        norm = val.strip().upper()
        if norm not in self._serials:
            self._serials[norm] = f"SIM-SN-{len(self._serials) + 1:04d}"
        return self._serials[norm]

    def apply(self, obj: Any) -> Any:
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                ks = str(k)
                kl = ks.lower()
                if kl in _SSID_KEYS and isinstance(v, str):
                    out[ks] = "LabWiFi"
                elif kl in _COORD_KEYS and isinstance(v, (int, float, str)):
                    out[ks] = 0.0
                elif kl in _HOST_KEYS and isinstance(v, str) and v.strip():
                    out[ks] = self._host(v)
                elif kl in _SERIAL_KEYS and isinstance(v, str) and v.strip():
                    out[ks] = self._serial(v)
                else:
                    out[ks] = self.apply(v)
            return out
        if isinstance(obj, list):
            return [self.apply(i) for i in obj]
        if isinstance(obj, str):
            text = _MAC_RE.sub(lambda m: self._mac(m.group(0)), obj)
            return _IPV4_RE.sub(lambda m: self._ip(m.group(0)), text)
        return obj


def _sanitize_ha_object(data: Any, *, anonymize: bool, anon: _Anonymizer) -> Any:
    clean = scrub_secrets(data)
    if not anonymize:
        return clean
    if isinstance(clean, dict) and isinstance(clean.get("data"), dict):
        inner = clean["data"]
        if isinstance(inner.get("floors"), list):
            for idx, item in enumerate(inner["floors"], start=1):
                if isinstance(item, dict) and item.get("name"):
                    item["name"] = f"Floor {idx}"
        if isinstance(inner.get("areas"), list):
            for idx, item in enumerate(inner["areas"], start=1):
                if isinstance(item, dict) and item.get("name"):
                    item["name"] = f"Room {idx}"
        if isinstance(inner.get("entities"), list):
            for idx, item in enumerate(inner["entities"], start=1):
                if isinstance(item, dict):
                    if item.get("name"):
                        item["name"] = f"Entity {idx}"
                    if item.get("original_name"):
                        item["original_name"] = f"Entity {idx}"
    return anon.apply(clean)


def export_from_config_dir(config_dir: Path, out_dir: Path, *, anonymize: bool = False) -> list[str]:
    storage_dir = config_dir / ".storage"
    out_dir.mkdir(parents=True, exist_ok=True)
    anon = _Anonymizer()
    written: list[str] = []
    for fname in REGISTRY_FILES:
        src = storage_dir / fname
        if not src.is_file():
            continue
        raw = json.loads(src.read_text(encoding="utf-8"))
        sanitized = _sanitize_ha_object(raw, anonymize=anonymize, anon=anon)
        dest = out_dir / f"{fname}.json"
        dest.write_text(json.dumps(sanitized, indent=2), encoding="utf-8")
        written.append(str(dest))
    return written


def export_from_ssh(
    ssh_target: str,
    remote_config_dir: str,
    out_dir: Path,
    *,
    anonymize: bool = False,
) -> list[str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    anon = _Anonymizer()
    written: list[str] = []
    for fname in REGISTRY_FILES:
        remote_path = f"{remote_config_dir.rstrip('/')}/.storage/{fname}"
        proc = subprocess.run(
            ["ssh", ssh_target, "cat", remote_path],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            continue
        raw = json.loads(proc.stdout)
        sanitized = _sanitize_ha_object(raw, anonymize=anonymize, anon=anon)
        dest = out_dir / f"{fname}.json"
        dest.write_text(json.dumps(sanitized, indent=2), encoding="utf-8")
        written.append(str(dest))
    return written


def export_from_ha_api(
    ha_url: str,
    token: str,
    out_dir: Path,
    *,
    anonymize: bool = False,
) -> list[str]:
    parsed = urllib.parse.urlparse(ha_url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("ha_url must be a valid http:// or https:// URL")
    if parsed.username or parsed.password:
        raise ValueError("Embedded credentials are not allowed in ha_url")
    if not token.strip():
        raise ValueError("HA access token is required (--token or $HA_TOKEN)")

    endpoint = ha_url.rstrip("/") + "/api/states"
    req = urllib.request.Request(endpoint, headers={"Authorization": f"Bearer {token.strip()}"})
    with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
        raw = json.loads(resp.read().decode("utf-8"))

    out_dir.mkdir(parents=True, exist_ok=True)
    anon = _Anonymizer()
    sanitized = _sanitize_ha_object(raw, anonymize=anonymize, anon=anon)
    dest = out_dir / "states.json"
    dest.write_text(json.dumps(sanitized, indent=2), encoding="utf-8")
    return [str(dest)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export sanitized Home Assistant bundles for HA Simulator Lab")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--config-dir", help="Local Home Assistant config directory")
    src.add_argument("--ssh-target", help="Remote HA SSH target (user@host)")
    src.add_argument("--ha-url", help="Live Home Assistant HTTP(S) base URL")
    parser.add_argument("--remote-config-dir", default="/config", help="Remote HA config dir for --ssh-target")
    parser.add_argument("--token", default=os.environ.get("HA_TOKEN", ""), help="Bearer token (or set $HA_TOKEN)")
    parser.add_argument("--out-dir", default="./ha_export_bundle", help="Output directory for sanitized JSON files")
    parser.add_argument("--anonymize", action="store_true", help="Anonymize IPs, MACs, SSIDs, and names")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    if args.config_dir:
        written = export_from_config_dir(Path(args.config_dir), out_dir, anonymize=args.anonymize)
    elif args.ssh_target:
        written = export_from_ssh(
            args.ssh_target, args.remote_config_dir, out_dir, anonymize=args.anonymize
        )
    else:
        written = export_from_ha_api(args.ha_url, args.token, out_dir, anonymize=args.anonymize)

    print(f"Exported {len(written)} sanitized file(s) to {out_dir}")
    for path in written:
        print(f"  - {path}")
    return 0 if written else 1


if __name__ == "__main__":
    raise SystemExit(main())
