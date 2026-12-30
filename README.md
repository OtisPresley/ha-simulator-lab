# HA Simulator Lab

A generic, vendor-agnostic Home Assistant development and simulation sandbox.

Build complete virtual smart homes directly inside Home Assistant—zero YAML editing, zero restarts, zero bundled personal data, and full support for **13 native Home Assistant entity platforms**.

> Standalone HACS integration (13 native platforms), Live HA API Cloner & file importer, pluggable protocol simulator orchestrator (5 open-standard + 2 opt-in vendor packs), HA OS add-on, isolated `docker compose` stack, CLI bundle exporter, and CI privacy-leak check.

## Studio UI

### Home Builder
![Home Builder tab showing presets, rooms, household simulator, and bulk device generator](docs/images/studio-home-builder.png)

### Virtual Devices & Procedural Camera Previews
![Virtual Devices tab showing live procedural camera preview with person detection overlay and device controls](docs/images/studio-virtual-devices.png)

### Clone & Import
![Clone & Import tab with live HA API cloner and drag-and-drop JSON importer](docs/images/studio-clone-import.png)

### Protocol Packs
![Protocol Packs tab connected to the orchestrator showing open-standard and opt-in vendor packs](docs/images/studio-protocol-packs.png)

## Features

- **13 Native Virtual Platforms:** `light`, `switch`, `binary_sensor`, `sensor`, `lock`, `cover`, `fan`, `media_player`, `camera`, `climate`, `vacuum`, `alarm_control_panel`, and `device_tracker`.
- **Floor & Room Builder:** Start with 1-click presets (`Apartment`, `Suburban Home`, `Smart Office`) or add custom floors and rooms live via HA's registries.
- **Bulk Procedural Device Generator:** Spawn *N* devices per type distributed **evenly** or **randomly** across rooms with context-aware names and optional deterministic seeds.
- **Procedural Virtual Cameras:** Stylized room scenes rendered on the fly with Pillow (day/night skies, live timestamp & `LIVE`/`REC` HUD, and `motion`/`person`/`pet`/`package`/`vehicle` detection overlays) — zero bundled image assets, plus optional custom JPEG overrides in `.storage/ha_simulator_lab/media/`.
- **Dynamic Household Activity Simulator:** Simulates room-to-room movement across your generated motion sensors, lights, and cameras.
- **Live HA API Cloner:** Clone floors, areas, and devices from another Home Assistant instance using an SSRF-safe URL and ephemeral Long-Lived Access Token (never logged, stored, or returned), with domain filtering, dry-run preview, and optional anonymization.
- **Registry & Protocol Snapshot File Importer:** Upload HA `.storage/core.*_registry` JSONs, `states.json`, Simulator Lab profiles, and protocol snapshots (`snmp`, `unifi`, `mqtt`, `modbus`, `http_rest`, `mdns_ssdp`, `av_matrix`) with automatic secret scrubbing and optional IP/MAC/SSID anonymization.
- **Pluggable Protocol Orchestrator (`simulators/`):** Pure-Python dual-mode engine (`isolated_ipam` for Docker Compose or `port_multiplex` for HA OS add-on / local dev) with:
  - **Open-standard packs (enabled by default):** `mqtt`, `http_rest`, `mdns_ssdp`, `modbus`, `snmp`.
  - **Opt-in vendor packs (off by default):** `unifi`, `av_matrix`.
- **Portable JSON Profiles:** Export, share, and re-import entire virtual homes (merge or replace).
- **Studio Sidebar Panel & Lovelace Card:** Admin-gated control UI (`ha-simulator-lab-card.js`).

## Deployment Modes

1. **Standalone HACS Integration** (zero external services — instructions below).
2. **HA OS Add-on (`ha_simulator_orchestrator/`):** Add this repository (`repository.yaml`) in **Settings → Add-ons → Add-on Store → Repositories** to run the orchestrator in `port_multiplex` mode beside HA OS.
3. **Docker Compose (`docker-compose.yml`):** Run `docker compose up -d --build` for an isolated `172.29.0.0/24` lab network (`isolated_ipam` mode) with custom integrations mounted via `./mounts/custom_components/`.
4. **Cloud Example — OCI Always Free + Tailscale:** See **[docs/cloud-oci-tailscale.md](docs/cloud-oci-tailscale.md)** for a complete step-by-step guide to running a $0/month remote sandbox on Oracle Cloud Infrastructure (Ampere ARM64) secured privately with Tailscale.

## CLI Tools

- `tools/export_ha_bundle.py` — Stdlib-only exporter (`--config-dir`, `--ssh-target`, or `--ha-url` + `$HA_TOKEN`) with secret scrubbing and `--anonymize`.
- `tools/check_privacy_leaks.py` — CI scanner checking for tokens, JWTs, private keys, Tailscale CGNAT IPs, public IPv4s, and non-synthetic MACs.
- `tools/bootstrap_oci_vm.sh` — Generic OCI Always Free ARM64 + Docker + Tailscale bootstrap helper.

## Installation (HACS / Manual)

1. Copy `custom_components/ha_simulator_lab/` into your Home Assistant `config/custom_components/` directory (or add this repository in HACS as a custom integration).
2. Restart Home Assistant.
3. Go to **Settings → Devices & Services → Add Integration → HA Simulator Lab**.
4. Configure your default simulated Wi-Fi SSID (defaults to `LabWiFi`) and leave the optional Orchestrator URL blank for standalone mode.
5. Open **Simulator Lab** from the sidebar to build your virtual home.

## Services

- `ha_simulator_lab.apply_preset` — Create floors and rooms from a preset (`apartment`, `suburban_home`, `smart_office`).
- `ha_simulator_lab.add_device` — Add a single virtual device.
- `ha_simulator_lab.generate_devices` — Bulk-generate virtual devices across rooms.
- `ha_simulator_lab.update_device` — Mutate state or metadata on a virtual device.
- `ha_simulator_lab.remove_device` — Remove a virtual device and clean up its registry entries.
- `ha_simulator_lab.reset_devices` — Remove all virtual devices managed by HA Simulator Lab.

## Development

```bash
ruff check .
pytest -v
```
