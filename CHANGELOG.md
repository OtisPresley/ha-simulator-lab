# Changelog

All notable changes to **HA Simulator Lab** will be documented in this file.

## [0.1.0-beta.1] - 2026-12-30

### ✨ Added
- Initial standalone HACS-installable Home Assistant integration (`ha_simulator_lab`) with zero external dependencies.
- 13 native Home Assistant platforms: `light`, `switch`, `binary_sensor`, `sensor`, `lock`, `cover`, `fan`, `media_player`, `camera`, `climate`, `vacuum`, `alarm_control_panel`, and `device_tracker`.
- Procedural Pillow camera renderer (day/night rooms, live HUD timestamp, `LIVE`/`REC` badge, and detection overlays) with zero bundled media assets and optional `.storage/ha_simulator_lab/media/` overrides.
- Floor & Room Builder with 1-click generic home presets (`Apartment`, `Suburban Home`, `Smart Office`) and custom room creation.
- Bulk Procedural Device Generator supporting even or random room distribution, context-aware naming, and deterministic seeds.
- Dynamic Household Activity Simulator (room-to-room motion, lighting, and camera `person` overlays).
- Portable JSON Profile Export / Import (merge or replace) and Studio UI (`ha-simulator-lab-card.js`) with single-source dynamic `?v=` versioning from `manifest.json`, live procedural camera previews in Virtual Devices, device search filtering, narrow-viewport sidebar menu button, keyboard/backdrop modal handling, profile JSON copy/download, and two-step reset confirmation.
- Live HA API Cloner (`cloner.py`) using SSRF-safe URL validation, ephemeral in-memory Long-Lived Access Tokens, WebSocket registry fetch with `states_only` fallback, domain filtering, anonymization, and dry-run preview.
- Multi-file JSON importer for HA `.storage/core.*_registry` exports, `states.json`, Simulator Lab profiles, and protocol snapshots (`snmp`, `unifi`, `mqtt`, `modbus`, `http_rest`, `mdns_ssdp`, `av_matrix`) with secret scrubbing, IP/MAC/SSID anonymization, and contained `.storage/ha_simulator_lab/snapshots/` persistence.
- Admin-gated WebSocket commands (`clone_live_ha`, `import_files`, `remove_snapshot`) and the **Clone & Import** tab in the Studio UI.
- Pluggable pure-Python protocol simulator engine (`simulators/`) with `BaseSimulatorPack` and dual-mode `NetworkAllocator` (`isolated_ipam` / `port_multiplex`).
- Five selectable open-standard simulator packs (enabled by default): `mqtt` (v3.1.1 broker), `http_rest`, `mdns_ssdp` (SSDP `M-SEARCH` responder + mDNS service table), `modbus` (TCP FC `0x01`–`0x06`, `0x10`), and `snmp` (full-fidelity SNMPv1/v2c/v3 with `.snmprec` replay, IF-MIB/ifXTable, PoE budgets, LLDP/Bridge/ARP tables, chassis health, and live `ifAdminStatus`/`pethPsePortAdminEnable` SET coupling).
- Two opt-in vendor simulator packs (off by default): `unifi` (HTTPS/TLS + RFC 6455 WSS mock UniFi Network Controller with `/proxy/network` routes, `stamgr`/`devmgr`, roaming, and wireless mesh parent-to-child cascading) and `av_matrix` (Control4 UDP `:8750`, Episode `\x00`-framed TCP JSON `:8080`, and SDDP `:1902` discovery).
- Cross-simulator orchestrator event bus (`simulators/orchestrator.py`): SNMP port/PoE drops cascade to UniFi APs, mesh children, clients, switch FDB / gateway ARP purges, and `PingResponderManager` `/32` ICMP detachment.
- `PingResponderManager` (`isolated_ipam` + `NET_ADMIN`) for real ICMP ping replies/timeouts, read-only Smart IPAM preview (`POST /api/ipam/preview`), 4 persisted generic chaos engines (**Auto-Roam**, **Auto-Outage**, **Telemetry Drift**, **Port Error/Flap Stress**), and 7 generic 1-click multi-simulator scenarios.
- Coordinated HA **Battery Sleep** (`asleep`/`awake`) and **Mobile GPS Presence** (`away`/`home`) simulators (`device_presence_sim.py`) with MAC-bound `SensorEntity` and GPS `TrackerEntity` entities (no deprecated `location_name`/`battery_level` overrides).
- Full Studio UI parity in `ha-simulator-lab-card.js`: interactive SNMP port/PoE/`+25 Err` controls, Control4/Episode zone controls, UniFi AP/client online & roaming controls, chaos/presence engine controls, 1-click Scenarios, Smart IPAM preview, Recent Events strip, and **"Load into Pack"** on Saved Protocol Snapshots.
- Central HTTP orchestrator (`simulators/orchestrator.py`), HA OS add-on (`ha_simulator_orchestrator/` + `repository.yaml`), isolated `docker-compose.yml` with `./mounts/custom_components/`, admin-gated orchestrator WS proxy, and **Protocol Packs** tab in the Studio UI.
- CLI tools (`tools/export_ha_bundle.py`, `tools/check_privacy_leaks.py`, `tools/bootstrap_oci_vm.sh`), CI privacy-leak check job, and OCI Always Free + Tailscale cloud setup guide (`docs/cloud-oci-tailscale.md`).

### 🐛 Fixed
- Studio UI live-tested polish: instant `Domains (X/13):` checkbox counter update in **Clone & Import**, 8-zone default display on **AV Matrix** cards (matching SNMP port rows), controlled profile import textarea that preserves pasted JSON across re-renders, non-destructive in-place toast dismissal, and an 8-second two-step reset confirmation labeled **Reset Virtual HA Devices**.
