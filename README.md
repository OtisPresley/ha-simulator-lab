# HA Simulator Lab

A generic, vendor-agnostic Home Assistant development and simulation sandbox.

Build complete virtual smart homes directly inside Home Assistant—zero YAML editing, zero restarts, zero bundled personal data, and full support for **13 native Home Assistant entity platforms**.

> **Status:** Phases 1 & 2 complete (standalone virtual smart home core, Live HA API Cloner, and Registry/Snapshot File Importer). Phase 3 (pluggable protocol simulator packs, HA OS add-on, and isolated `docker compose` stack) is next.

## Features

- **13 Native Virtual Platforms:** `light`, `switch`, `binary_sensor`, `sensor`, `lock`, `cover`, `fan`, `media_player`, `camera`, `climate`, `vacuum`, `alarm_control_panel`, and `device_tracker`.
- **Floor & Room Builder:** Start with 1-click presets (`Apartment`, `Suburban Home`, `Smart Office`) or add custom floors and rooms live via HA's registries.
- **Bulk Procedural Device Generator:** Spawn *N* devices per type distributed **evenly** or **randomly** across rooms with context-aware names and optional deterministic seeds.
- **Procedural Virtual Cameras:** Stylized room scenes rendered on the fly with Pillow (day/night skies, live timestamp & `LIVE`/`REC` HUD, and `motion`/`person`/`pet`/`package`/`vehicle` detection overlays) — zero bundled image assets, plus optional custom JPEG overrides in `.storage/ha_simulator_lab/media/`.
- **Dynamic Household Activity Simulator:** Simulates room-to-room movement across your generated motion sensors, lights, and cameras.
- **Live HA API Cloner (Phase 2):** Clone floors, areas, and devices from another Home Assistant instance using an SSRF-safe URL and ephemeral Long-Lived Access Token (never logged, stored, or returned), with domain filtering, dry-run preview, and optional anonymization.
- **Registry & Protocol Snapshot File Importer (Phase 2):** Upload HA `.storage/core.*_registry` JSONs, `states.json`, Simulator Lab profiles, and protocol snapshots (`snmp`, `unifi`, `mqtt`, `modbus`, `http_rest`, `mdns_ssdp`, `av_matrix`) with automatic secret scrubbing and optional IP/MAC/SSID anonymization.
- **Portable JSON Profiles:** Export, share, and re-import entire virtual homes (merge or replace).
- **Studio Sidebar Panel & Lovelace Card:** Admin-gated control UI (`ha-simulator-lab-card.js`).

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
