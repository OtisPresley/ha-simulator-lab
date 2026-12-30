#!/bin/sh
set -eu

OPTIONS_FILE="/data/options.json"
if [ -f "$OPTIONS_FILE" ]; then
  eval "$(python3 - "$OPTIONS_FILE" <<'PY'
import json, shlex, sys
opts = json.load(open(sys.argv[1], encoding="utf-8"))
mode = str(opts.get("network_mode") or "port_multiplex")
open_packs = [str(p) for p in opts.get("enabled_packs") or []]
vendor_packs = [str(p) for p in opts.get("vendor_packs") or []]
packs = ",".join(dict.fromkeys(open_packs + vendor_packs))
print(f"export SIM_NETWORK_MODE={shlex.quote(mode)}")
print(f"export SIM_PACKS={shlex.quote(packs)}")
PY
)"
fi

exec python3 -m simulators.orchestrator \
  --host 0.0.0.0 \
  --port 8099 \
  --network-mode "${SIM_NETWORK_MODE:-port_multiplex}" \
  --packs "${SIM_PACKS:-mqtt,http_rest,mdns_ssdp,modbus,snmp}" \
  --persist-dir /data/state \
  --snapshots-dir /data/snapshots
