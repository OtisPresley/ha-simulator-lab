# Changelog

All notable changes to **HA Simulator Lab** will be documented in this file.

## [0.1.0] - 2026-12-30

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
- Five selectable open-standard simulator packs (enabled by default): `mqtt` (v3.1.1 broker), `http_rest`, `mdns_ssdp` (SSDP `M-SEARCH` responder + mDNS service table), `modbus` (TCP FC `0x01`–`0x06`, `0x10`), and `snmp` (SNMPv2c `GET`/`GETNEXT`/`GETBULK`/`SET`).
- Two opt-in vendor simulator packs (off by default): `unifi` (generic mock UniFi controller API) and `av_matrix` (generic UDP matrix & TCP JSON DSP amplifier emulators).
- Central HTTP orchestrator (`simulators/orchestrator.py`), HA OS add-on (`ha_simulator_orchestrator/` + `repository.yaml`), isolated `docker-compose.yml` with `./mounts/custom_components/`, admin-gated orchestrator WS proxy, and **Protocol Packs** tab in the Studio UI.
- CLI tools (`tools/export_ha_bundle.py`, `tools/check_privacy_leaks.py`, `tools/bootstrap_oci_vm.sh`), CI privacy-leak check job, and OCI Always Free + Tailscale cloud setup guide (`docs/cloud-oci-tailscale.md`).
