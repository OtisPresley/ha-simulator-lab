# HA Simulator Lab: Home Assistant Custom Integration

[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-41BDF5?logo=home-assistant&logoColor=white&style=flat)](https://www.home-assistant.io/)
[![HACS Badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://hacs.xyz)
[![HA installs](https://img.shields.io/badge/dynamic/json?url=https://analytics.home-assistant.io/custom_integrations.json&query=$.ha_simulator_lab.total&label=Installs&color=41BDF5)](https://analytics.home-assistant.io/custom_integrations.json)
[![License: MIT](https://img.shields.io/badge/License-MIT-e0b416.svg)](https://github.com/OtisPresley/ha-simulator-lab/blob/main/LICENSE)
[![CI / HACS / hassfest](https://img.shields.io/github/actions/workflow/status/OtisPresley/ha-simulator-lab/ci.yaml?branch=main&label=CI%20%2F%20HACS%20%2F%20hassfest)](https://github.com/OtisPresley/ha-simulator-lab/actions/workflows/ci.yaml)

**HA Simulator Lab** is a generic, vendor-agnostic virtual smart-home builder, live cloner, and pluggable protocol simulator for **Home Assistant**. Build complete virtual homes directly in the UI—zero YAML editing, zero restarts, zero bundled personal data, and full support for **13 native Home Assistant entity platforms**.

> [!TIP]
> **Building a Home Assistant Integration, Card, or Theme?**  
> Pair **HA Simulator Lab** (live runtime & protocol simulation) with **[HACS Conformance](https://github.com/OtisPresley/hacs-conformance)** (`OtisPresley/hacs-conformance@v1`)—the companion static quality gate & GitHub Action covering all 6 HACS categories, security/isolation rules, transitive async/event-loop checks, 2024–2027 HA API deprecations, IQS, and frontend XSS hygiene.

---

## 📖 Table of Contents

- [✨ Core Highlights](#-core-highlights)
- [🛠️ Requirements](#️-requirements)
- [📦 Installation](#-installation)
  - [HACS (Recommended)](#hacs-recommended)
  - [Manual Install](#manual-install)
  - [Deployment Modes](#deployment-modes)
- [📘 Documentation](#-documentation)
- [🎛️ Companion Lovelace Card](#️-companion-lovelace-card)
- [🏷️ Services](#️-services)
- [🛡️ Companion Tool: HACS Conformance](#️-companion-tool-hacs-conformance)
- [🔧 Troubleshooting & Support](#-troubleshooting--support)
- [💬 Community & Project Links](#-community--project-links)

---

## ✨ Core Highlights

- 🧩 **13 Native Virtual Platforms**: Spawn live `light`, `switch`, `binary_sensor`, `sensor`, `lock`, `cover`, `fan`, `media_player`, `camera`, `climate`, `vacuum`, `alarm_control_panel`, and `device_tracker` entities directly through Home Assistant registries.
- 🏠 **Floor & Room Builder**: Start with 1-click presets (`Apartment`, `Suburban Home`, `Smart Office`), create custom floors and rooms, or remove unused rooms via **Prune Empty Rooms** and per-room `✕` controls live without editing YAML.
- 🎲 **Bulk Procedural Device Generator**: Generate *N* devices per template distributed **evenly** or **randomly** across rooms with context-aware names and optional deterministic seeds.
- 📷 **Procedural Virtual Cameras**: Stylized room scenes rendered dynamically with Pillow (day/night skies, live timestamp & `LIVE`/`REC` HUD, and `motion`/`person`/`pet`/`package`/`vehicle` overlays) — zero bundled media assets, plus optional custom JPEG overrides in `.storage/ha_simulator_lab/media/`.
- 🚶 **Dynamic Household Activity & Presence Engines**: Simulates room-to-room movement across motion sensors, lights, and camera overlays, plus coordinated **Battery Sleep** (`asleep`/`awake`) and **Mobile GPS Presence** (`away`/`home`) simulators synced to UniFi/ARP/ICMP when connected.
- 🔁 **Live HA API Cloner**: Clone floors, areas, and devices from another Home Assistant instance using an SSRF-safe URL and ephemeral Long-Lived Access Token (never logged, stored, or returned), with domain filtering, **Max devices** limit + `TRUNCATED` indicator, opt-in anonymization (unchecked by default so real names are retained while secrets are always stripped), and dry-run preview.
- 📂 **Registry & Protocol Snapshot File Importer**: Drag-and-drop HA `.storage/core.*_registry` JSONs, `states.json`, Simulator Lab profiles, and protocol snapshots (`snmp`, `unifi`, `mqtt`, `modbus`, `http_rest`, `mdns_ssdp`, `av_matrix`) with secret scrubbing, IP/MAC/SSID anonymization, and 1-click **Load into Pack** injection.
- 🔌 **Pluggable Protocol Orchestrator (`simulators/`)**: Pure-Python dual-mode engine (`isolated_ipam` for Docker Compose or `port_multiplex` for HA OS add-on / local dev) with 5 open-standard packs enabled by default (`mqtt`, `http_rest`, `mdns_ssdp`, `modbus`, `snmp`) and 2 opt-in vendor packs off by default (`unifi`, `av_matrix`), featuring visible 1-click copy credential chips, the **Network Topology Builder** (`Auto-Wire`, random non-WiFi wired device generator, bidirectional switch/gateway LLDP+FDB uplinks, AP port bindings), cross-simulator event-bus coupling (SNMP port/PoE down → UniFi AP/mesh cascade → FDB/ARP purge → ICMP detach), `PingResponderManager`, Smart IPAM preview, 4 background chaos engines (**Auto-Roam**, **Auto-Outage**, **Telemetry Drift**, **Port Error/Flap Stress**), and 7 1-click multi-simulator scenarios.
- 📤 **Portable JSON Profiles**: Export, copy, download, share, and re-import entire virtual homes (merge or replace) with a single click.
- 🧰 **CLI Export & Privacy Guardrails**: Includes stdlib-only `tools/export_ha_bundle.py`, CI scanner `tools/check_privacy_leaks.py`, and `tools/bootstrap_oci_vm.sh`.
- 🔒 **HACS-Compliant Privacy & Security**: Admin-gated WebSocket API and services, SSRF-safe URL validation, zero raw user YAML writes, and strict **[HACS Conformance](https://github.com/OtisPresley/hacs-conformance)** enforcement.

<p align="center">
  <img width="900" alt="HA Simulator Lab Home Builder" src="docs/images/studio-home-builder.png" />
</p>

---

## 🛠️ Requirements

- **Home Assistant**: version `2024.6.0` or newer.
- **Standalone Mode**: Zero external dependencies — native virtual platforms and procedural cameras work immediately out of the box.
- **Protocol Orchestrator *(optional)***: Required only for live protocol emulation (`mqtt`, `http_rest`, `mdns_ssdp`, `modbus`, `snmp`, `unifi`, `av_matrix`).

| Deployment Mode | Network Mode | External Requirements | Best For |
|---|---|---|---|
| **Standalone HACS Integration** | None | None | Virtual smart-home UI, dashboard & automation testing |
| **HA OS Add-on** (`ha_simulator_orchestrator/`) | `port_multiplex` | Home Assistant OS / Supervised | Running protocol packs alongside HA OS |
| **Docker Compose** (`docker-compose.yml`) | `isolated_ipam` (`172.29.0.0/24`) | Docker Engine + Compose v2 | Fully isolated dev lab with custom integrations mounted |
| **OCI Always Free + Tailscale** | `isolated_ipam` (`172.29.0.0/24`) | Free ARM64 VM + Tailscale | \$0/month private remote testing sandbox |

---

## 📦 Installation

### HACS (Recommended)

[![Open your Home Assistant instance and show the repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=OtisPresley&repository=ha-simulator-lab)

[![Open your Home Assistant instance and add this integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=ha_simulator_lab)

1. In Home Assistant, open **HACS → Integrations**.
2. Search for **HA Simulator Lab** and click **Download**.
   *(Fallback if not yet visible in your local catalog cache: click the three dots `⋮` → **Custom Repositories**, add `https://github.com/OtisPresley/ha-simulator-lab` as **Integration**, and download.)*
3. **Restart Home Assistant**.
4. Navigate to **Settings → Devices & Services → Add Integration → HA Simulator Lab**.
5. Configure your default simulated Wi-Fi SSID (defaults to `LabWiFi`) and leave the optional **Orchestrator URL** blank for standalone mode.

---

### Manual Install

1. Copy `custom_components/ha_simulator_lab` into your Home Assistant config directory under `/config/custom_components/ha_simulator_lab`.
2. **Restart Home Assistant**.
3. Navigate to **Settings → Devices & Services → Add Integration → HA Simulator Lab**.

---

### Deployment Modes

- **HA OS Add-on (`ha_simulator_orchestrator/`)**: Add `https://github.com/OtisPresley/ha-simulator-lab` (`repository.yaml`) under **Settings → Add-ons → Add-on Store → Repositories** to run the orchestrator in `port_multiplex` mode beside HA OS.
- **Docker Compose (`docker-compose.yml`)**: Run `docker compose up -d --build` for an isolated `172.29.0.0/24` lab network (`isolated_ipam` mode) with custom integrations mounted via `./mounts/custom_components/`.
- **Cloud Example — OCI Always Free + Tailscale**: Follow **[Cloud Setup (OCI Always Free + Tailscale)](https://github.com/OtisPresley/ha-simulator-lab/wiki/Cloud-OCI-Tailscale)** for a complete step-by-step guide to running a private remote sandbox on Oracle Cloud Infrastructure (Ampere ARM64) over Tailscale.

---

## 📘 Documentation

Comprehensive setup guides and references are maintained in the **[GitHub Wiki](https://github.com/OtisPresley/ha-simulator-lab/wiki)**:

- 🏠 **[Overview & Architecture](https://github.com/OtisPresley/ha-simulator-lab/wiki/Home)** – Capabilities, 13 native platforms, and deployment architecture.
- 📦 **[Installation & Deployment](https://github.com/OtisPresley/ha-simulator-lab/wiki/Installation)** – HACS, manual install, HA OS add-on, Docker Compose, and OCI cloud setup.
- ☁️ **[Cloud Setup (OCI + Tailscale)](https://github.com/OtisPresley/ha-simulator-lab/wiki/Cloud-OCI-Tailscale)** – \$0/month remote Ampere ARM64 sandbox secured privately behind Tailscale.
- ⚙️ **[Integration Configuration](https://github.com/OtisPresley/ha-simulator-lab/wiki/Integration-Configuration)** – Config flow, options flow, SSID, sidebar toggle, and orchestrator URL.
- 🎛️ **[Studio UI & Lovelace Card](https://github.com/OtisPresley/ha-simulator-lab/wiki/Lovelace-Card)** – Home Builder, Virtual Devices, Clone & Import, Protocol Packs, and Profiles tabs.
- 🔁 **[Cloning & Importing](https://github.com/OtisPresley/ha-simulator-lab/wiki/Cloning-and-Importing)** – Live HA API Cloner, registry/snapshot importer, anonymization, and CLI exporter.
- 🔌 **[Protocol Packs & Orchestrator](https://github.com/OtisPresley/ha-simulator-lab/wiki/Protocol-Packs-and-Orchestrator)** – Dual-mode networking, open-standard packs, and opt-in vendor packs.
- 🏷️ **[Services Reference](https://github.com/OtisPresley/ha-simulator-lab/wiki/Services)** – Complete parameter specs and YAML examples for all 6 services.
- 🛡️ **[HACS Conformance](https://github.com/OtisPresley/ha-simulator-lab/wiki/HACS-Conformance)** – Pair runtime simulation with static HACS, security, async, IQS, deprecation, and XSS checks.
- 🔧 **[Troubleshooting](https://github.com/OtisPresley/ha-simulator-lab/wiki/Troubleshooting)** – Card caching, orchestrator connectivity, camera frames, and dev logs.
- ❓ **[FAQ](https://github.com/OtisPresley/ha-simulator-lab/wiki/FAQ)** – Privacy guarantees, custom camera images, and standalone vs. orchestrator mode.

Additional repository guides:
- **[Portable Profile Examples](profiles/README.md)**

---

## 🎛️ Companion Lovelace Card

The integration automatically registers both the **Simulator Lab** sidebar panel and the bundled **`custom:ha-simulator-lab-card`** ES module — no manual resource setup is required.

```yaml
type: custom:ha-simulator-lab-card
```

<p align="center">
  <img width="900" alt="HA Simulator Lab Virtual Devices with live procedural camera preview" src="docs/images/studio-virtual-devices.png" />
</p>

<p align="center">
  <img width="900" alt="HA Simulator Lab Clone and Import tab" src="docs/images/studio-clone-import.png" />
</p>

<p align="center">
  <img width="900" alt="HA Simulator Lab Protocol Packs tab connected to orchestrator" src="docs/images/studio-protocol-packs.png" />
</p>

<p align="center">
  <img width="900" alt="HA Simulator Lab Network Topology Builder" src="docs/images/studio-topology-builder.png" />
</p>

<p align="center">
  <img width="900" alt="HA Simulator Lab interactive SNMP, UniFi, and AV Matrix endpoint controls" src="docs/images/studio-protocol-controls.png" />
</p>

See the **[Studio UI & Lovelace Card Wiki Guide](https://github.com/OtisPresley/ha-simulator-lab/wiki/Lovelace-Card)** for keyboard shortcuts, camera previews, and drag-and-drop importing.

---

## 🏷️ Services

HA Simulator Lab registers **6 admin-gated services**:

- `ha_simulator_lab.apply_preset` — Create floors and rooms from a preset (`apartment`, `suburban_home`, `smart_office`).
- `ha_simulator_lab.add_device` — Add a single virtual device.
- `ha_simulator_lab.generate_devices` — Bulk-generate virtual devices across rooms.
- `ha_simulator_lab.update_device` — Mutate state or metadata on a virtual device.
- `ha_simulator_lab.remove_device` — Remove a virtual device and clean up its registry entries.
- `ha_simulator_lab.reset_devices` — Remove all virtual devices managed by HA Simulator Lab.

```yaml
# Apply a starter home preset
action: ha_simulator_lab.apply_preset
data:
  preset_id: apartment

# Bulk-generate reproducible devices spread evenly across rooms
action: ha_simulator_lab.generate_devices
data:
  counts:
    light: 4
    motion_sensor: 2
    camera: 1
    climate: 1
  distribution: even
  seed: 42
```

### CLI Tools

- `tools/export_ha_bundle.py` — Stdlib-only exporter (`--config-dir`, `--ssh-target`, or `--ha-url` + `$HA_TOKEN`) with secret scrubbing and `--anonymize`.
- `tools/check_privacy_leaks.py` — CI scanner checking for tokens, JWTs, private keys, Tailscale CGNAT IPs, public IPv4s, and non-synthetic MACs.
- `tools/bootstrap_oci_vm.sh` — Generic OCI Always Free ARM64 + Docker + Tailscale bootstrap helper.

See the **[Services Reference Wiki](https://github.com/OtisPresley/ha-simulator-lab/wiki/Services)** for full parameter documentation.

---

## 🛡️ Companion Tool: HACS Conformance

While **HA Simulator Lab** verifies how your integration or Lovelace card behaves at **runtime** against simulated devices and protocols, **[HACS Conformance](https://github.com/OtisPresley/hacs-conformance)** validates your repository **statically** before every commit, PR, and HACS submission:

- 🎯 **All 6 HACS Categories**: Auto-detects `integration`, `plugin`, `theme`, `template`, `appdaemon`, and `python_script` repos with hybrid JS/TS routing.
- 🕵️ **Transitive Async & Event-Loop Scanner**: Package-wide Python AST call-graph checks for blocking I/O, missing `@callback`, and unsafe background loops.
- 🔒 **Security & Isolation Gate**: Auth bypasses, missing `@websocket_api.require_admin`, `/config/www` media writes, unsafe subprocess/eval/pickle calls, secret exposure, and core/foreign `.storage` access.
- 📏 **IQS, 2024–2027 Deprecations & Frontend XSS**: Flags removed HA APIs, missing unload/reauth/migration hooks, unescaped `innerHTML`, inline `on*` handlers, and broken README assets.
- 🧭 **Strict Cross-Repo Uniformity (`--profile strict`)**: Enforces translation parity, `ruff`/`pytest` CI hygiene, version sync, README/ToC/badge integrity, and companion Wiki consistency.

### Quick GitHub Action Usage

```yaml
- uses: OtisPresley/hacs-conformance@v1
  with:
    category: auto
    profile: hacs   # or 'strict' for repo/README/Wiki uniformity
```

### Quick CLI Usage

```bash
python3 -m hacs_conformance /path/to/repo --profile hacs
python3 -m hacs_conformance /path/to/repo --profile strict --fail-on-warnings
```

Learn more in the **[HACS Conformance repository](https://github.com/OtisPresley/hacs-conformance)** and the **[HACS Conformance Wiki Guide](https://github.com/OtisPresley/ha-simulator-lab/wiki/HACS-Conformance)**.

---

## 🔧 Troubleshooting & Support

### Common Issues Quick Guide

- **Studio UI not updating after upgrade**: Restart Home Assistant and hard-refresh your browser (`Ctrl+Shift+R` / `Cmd+Shift+R`). The card URL includes dynamic `?v=<version>&t=<mtime>` cache-busting.
- **Orchestrator shows unreachable**: Verify the HA OS add-on or `docker compose` container is running and reachable from Home Assistant on port `8099`.
- **Camera previews missing in Virtual Devices**: Confirm Home Assistant exposes `/api/camera_proxy/` for the entity and Pillow is installed (included in official Home Assistant Container and HA OS builds).
- **Local Python venv repair notices**: Running Home Assistant directly in a Python `.venv` triggers HA Core's `deprecated_method` / `orjson` alerts. Use `docker compose up -d --build` for a supported Container environment.

For full diagnostics, see the **[Troubleshooting Wiki](https://github.com/OtisPresley/ha-simulator-lab/wiki/Troubleshooting)**.

---

## 💬 Community & Project Links

- 💬 **[GitHub Discussions](https://github.com/OtisPresley/ha-simulator-lab/discussions)**: Ask questions, share profiles, and join community discussions.
- 🐞 **[GitHub Issues](https://github.com/OtisPresley/ha-simulator-lab/issues)**: Report bugs or request features.
- 📦 **[Changelog](https://github.com/OtisPresley/ha-simulator-lab/blob/main/CHANGELOG.md)**: Full release notes and version history.
- 📘 **[GitHub Wiki](https://github.com/OtisPresley/ha-simulator-lab/wiki)**: Complete documentation and guides.
- 🛡️ **[HACS Conformance](https://github.com/OtisPresley/hacs-conformance)**: Companion static quality gate & GitHub Action for Home Assistant and HACS development.

---

If you find this integration useful and want to support its ongoing development:

[![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors)](https://github.com/sponsors/OtisPresley)
[![Buy Me a Coffee](https://img.shields.io/badge/Support-Buy%20Me%20a%20Coffee-orange)](https://www.buymeacoffee.com/OtisPresley)
[![Donate via PayPal](https://img.shields.io/badge/Donate-PayPal-blue.svg)](https://paypal.me/OtisPresley)
