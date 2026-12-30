# Community Virtual Home Profiles

Share reusable, sanitized HA Simulator Lab profiles (`schema_version: 1`) here.

## Requirements (Checked Automatically on PRs)

- Valid JSON object with `schema_version: 1`, non-empty `name`, and a `devices` list.
- Every device entry uses a valid `template_id` from `custom_components/ha_simulator_lab/const.py`.
- Zero secrets, tokens, real IPs, Tailscale CGNAT IPs, real MAC addresses, or private paths.
- Use generic SSIDs (e.g. `LabWiFi`) and generic room/device names.

PRs that only touch `profiles/`, `docs/`, or `README.md`, pass all CI checks, and tick the privacy checklist in the PR template are eligible for automatic squash merge.
