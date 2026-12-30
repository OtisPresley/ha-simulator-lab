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
- Portable JSON Profile Export / Import (merge or replace) and Studio UI (`ha-simulator-lab-card.js`).
