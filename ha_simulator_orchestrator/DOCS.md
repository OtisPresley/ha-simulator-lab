# HA Simulator Lab Orchestrator Add-on

Runs the pluggable protocol simulator orchestrator alongside Home Assistant OS using `port_multiplex` mode by default so every spawned simulator binds cleanly on a unique non-privileged port with no extra host privileges.

## Quick Setup

1. Install and start **HA Simulator Lab Orchestrator**.
2. Open **Settings → Devices & Services → HA Simulator Lab → Configure**.
3. Set **Optional Orchestrator URL** to `http://<addon-hostname-or-ip>:8099`.
4. Open **Simulator Lab → Protocol Packs** in the sidebar to enable/disable packs and spawn simulated devices.

## Options

- `network_mode`: `port_multiplex` (default for HA OS) or `isolated_ipam`.
- `enabled_packs`: Open-standard packs enabled at startup (`mqtt`, `http_rest`, `mdns_ssdp`, `modbus`, `snmp`).
- `vendor_packs`: Opt-in vendor packs (empty by default: `unifi`, `av_matrix`).
- `log_level`: `debug`, `info`, `warning`, or `error`.
