#!/usr/bin/env python3
"""CI privacy & secret leak scanner for HA Simulator Lab.

Scans tracked/repository text files for accidental credentials, tokens,
private keys, Tailscale CGNAT IPs (100.64.0.0/10), public routable IPv4  # privacy-check: ignore-line
addresses, and non-synthetic unicast MAC addresses.

Lines intentionally containing synthetic test fixtures can include:
    # privacy-check: ignore-line
"""

from __future__ import annotations

import argparse
import ipaddress
import re
from pathlib import Path
from typing import Any

SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "ha_config", "sim_state"})
SKIP_FILES = frozenset({".env", ".sim_lab_target.env"})
SKIP_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".mp4", ".pyc", ".so", ".bin"})
IGNORE_MARKER = "privacy-check: ignore-line"

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("openai_api_key", re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")),
    ("pem_private_key", re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")),
)

_IPV4_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b")
_MAC_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")

_TAILSCALE_NET = ipaddress.IPv4Network("100.64.0.0/10")  # privacy-check: ignore-line
_RFC5737_NETS = (
    ipaddress.IPv4Network("192.0.2.0/24"),
    ipaddress.IPv4Network("198.51.100.0/24"),
    ipaddress.IPv4Network("203.0.113.0/24"),
)
_EXEMPT_OID_PREFIXES = ("1.3.6.1.", "1.0.8802.", "0.0.0.0", "255.255.255.")  # privacy-check: ignore-line


def _is_disallowed_ip(ip_str: str, line: str) -> str | None:
    if ip_str.startswith(_EXEMPT_OID_PREFIXES) or f"1.3.6.1.{ip_str}" in line:  # privacy-check: ignore-line
        return None
    # Skip dotted OIDs like 1.3.6.1.2.1.1.1.0 matching trailing 4 octets
    if re.search(rf"\d\.{re.escape(ip_str)}\b|\b{re.escape(ip_str)}\.\d", line):
        return None
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return None
    if addr in _TAILSCALE_NET:
        return "tailscale_cgnat_ip"
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or any(addr in net for net in _RFC5737_NETS)
    ):
        return None
    return "public_ipv4"


def _is_non_synthetic_mac(mac_str: str) -> bool:
    norm = mac_str.lower().replace("-", ":")
    first_octet = int(norm.split(":", 1)[0], 16)
    # Broadcast or multicast MACs are not device identifiers
    if norm in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00"):
        return False
    # Bit 1 (0x02) set means locally administered synthetic MAC (e.g. 02:00:00:xx:xx:xx)
    return (first_octet & 0x02) == 0


def scan_text(text: str, rel_path: str) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if IGNORE_MARKER in line:
            continue
        for kind, pattern in _SECRET_PATTERNS:
            if pattern.search(line):
                findings.append({"file": rel_path, "line": lineno, "kind": kind, "match": "<redacted>"})
        for match in _IPV4_RE.finditer(line):
            ip_kind = _is_disallowed_ip(match.group(0), line)
            if ip_kind:
                findings.append({"file": rel_path, "line": lineno, "kind": ip_kind, "match": match.group(0)})
        for match in _MAC_RE.finditer(line):
            mac = match.group(0)
            if _is_non_synthetic_mac(mac):
                findings.append({"file": rel_path, "line": lineno, "kind": "real_mac_address", "match": mac})
    return findings


def scan_repo(root: Path) -> list[dict[str, Any]]:
    all_findings: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        if path.name in SKIP_FILES:
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        rel_str = str(path.relative_to(root))
        all_findings.extend(scan_text(content, rel_str))
    return all_findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan repository for secrets, public IPs, Tailscale IPs, and real MACs"
    )
    parser.add_argument("path", nargs="?", default=".", help="Repository root to scan")
    args = parser.parse_args(argv)

    root = Path(args.path).resolve()
    findings = scan_repo(root)
    if not findings:
        print(f"Privacy check PASS: 0 findings in {root}")
        return 0
    print(f"Privacy check FAIL: {len(findings)} finding(s) in {root}")
    for item in findings:
        print(f"  [{item['kind']}] {item['file']}:{item['line']} -> {item['match']}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
