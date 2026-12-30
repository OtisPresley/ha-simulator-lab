# Cloud Example: Deploying HA Simulator Lab on OCI Always Free with Tailscale

Run a **$0/month** remote Home Assistant development sandbox and protocol simulator stack on an **Oracle Cloud Infrastructure (OCI) Always Free ARM64 VM**, secured privately behind **Tailscale** so neither Home Assistant (`:8123`) nor SSH (`:22`) is exposed to the public internet.

This deployment example uses the isolated Docker Compose stack (`docker-compose.yml`) with dedicated virtual IPs (`isolated_ipam` mode on `172.29.0.0/24`).

---

## Architecture & Network Layout

All containers run inside an isolated Docker bridge network (`ha_sim_net`, `172.29.0.0/24`, gateway `172.29.0.250`):

| Service | Static IP | Protocol / Port(s) | Purpose |
| :--- | :--- | :--- | :--- |
| **`ha-sim-orchestrator`** | `172.29.0.5` | HTTP `8099` (`NET_ADMIN`) | Pluggable protocol orchestrator & Smart IPAM pool (`172.29.0.100–240`). Runs open-standard packs (`mqtt`, `http_rest`, `mdns_ssdp`, `modbus`, `snmp`) and opt-in vendor packs (`unifi`, `av_matrix`). |
| **`ha-simulator-lab`** | `172.29.0.10` | TCP `8123` | Home Assistant Core (`ghcr.io/home-assistant/home-assistant:stable`) with `./mounts/custom_components` and `ha_simulator_lab` mounted. |

---

## Step 1: Create the OCI Always Free ARM64 VM

1. Sign in to **Oracle Cloud Infrastructure (OCI)** and go to **Compute → Instances → Create Instance**.
2. **Name & Compartment:** Choose a name such as `ha-simulator-lab`.
3. **Image & Shape (Always Free Eligible):**
   - **Image:** Click **Change Image** → **Canonical Ubuntu** → **Ubuntu 24.04 Minimal (aarch64)** or **Ubuntu 24.04 LTS (aarch64)**.
   - **Shape:** Click **Change Shape** → **Ampere** → **`VM.Standard.A1.Flex`**:
     - **OCPUs:** `4`
     - **Memory (GB):** `24`
     *(Up to 4 OCPUs and 24 GB RAM are included in the OCI Always Free tier.)*
4. **Networking:**
   - Select or create a VCN with a **Public Subnet** and enable **Assign a public IPv4 address**.
   - In the VCN **Security List** (**Networking → Virtual Cloud Networks → Security Lists → Default Security List**):
     - Add an **Ingress Rule** for **TCP port `22`** from your IP (temporarily during initial setup).
     - Leave TCP port **`8123`** closed on the public internet when using Tailscale.
5. **SSH Keys:** Paste your local public key (`~/.ssh/id_ed25519.pub` or `~/.ssh/id_rsa.pub`).
6. **Boot Volume:** Set size to **`100 GB`–`200 GB`** (OCI Always Free includes 200 GB total boot/block storage).
7. Click **Create** and wait 1–2 minutes until the instance is **Running**. Note its **Public IPv4 Address** (`<OCI_PUBLIC_IP>`).

> **Note on OCI Host Firewall:** OCI Ubuntu images include strict default `iptables` rules. Running `tools/bootstrap_oci_vm.sh --install-host` automatically allows traffic on the `tailscale0` interface and TCP port `8123`.

---

## Step 2: Bootstrap Docker, Tailscale & the Simulator Stack

### Option A: Push from Your Local Workstation

From inside your cloned `ha-simulator-lab/` directory:

```bash
chmod +x tools/bootstrap_oci_vm.sh
./tools/bootstrap_oci_vm.sh --remote ubuntu@<OCI_PUBLIC_IP> --ssh-key ~/.ssh/id_ed25519
```

*(Omit `--ssh-key` if your default SSH agent/key already authenticates.)*

This script:
1. Installs `docker`, the `docker compose` plugin, `tailscale`, `rsync`, `jq`, and `python3`.
2. Inserts host `iptables` `ACCEPT` rules for `tailscale0` and TCP `8123`.
3. Syncs `ha-simulator-lab` to `/opt/ha-simulator-lab/` (excluding local state/config).
4. Runs `sudo docker compose up -d --build`.

### Option B: Run Directly on the OCI VM

```bash
git clone https://github.com/OtisPresley/ha-simulator-lab.git /opt/ha-simulator-lab
cd /opt/ha-simulator-lab
sudo ./tools/bootstrap_oci_vm.sh --install-host
sudo docker compose up -d --build
```

---

## Step 3: Secure Private Access with Tailscale

Keep Home Assistant (`:8123`) and SSH (`:22`) completely off the public internet:

1. Authenticate Tailscale on the OCI VM:
   ```bash
   ssh ubuntu@<OCI_PUBLIC_IP> "sudo tailscale up"
   ```
   Open the printed authorization URL in your browser and approve the node.

2. Check the VM's Tailscale IPv4 address:
   ```bash
   ssh ubuntu@<OCI_PUBLIC_IP> "tailscale ip -4"
   ```
   Use this `<TAILSCALE_IP>` for all future SSH and browser access.

3. *(Recommended)* In the OCI Console VCN **Security List**, remove or restrict the public **TCP `22`** ingress rule once SSH access over `<TAILSCALE_IP>` is verified.

---

## Step 4: Drop Custom Integrations Under Testing

Mount any custom integrations you want to test into `./mounts/custom_components/` on the OCI VM:

```bash
rsync -avz --delete \
  --exclude='__pycache__/' \
  ./custom_components/my_integration/ \
  ubuntu@<TAILSCALE_IP>:/opt/ha-simulator-lab/mounts/custom_components/my_integration/

ssh ubuntu@<TAILSCALE_IP> "sudo docker restart ha-simulator-lab"
```

---

## Step 5: Configure Home Assistant & Enable Protocol Packs

1. Open **`http://<TAILSCALE_IP>:8123`** in your browser and finish Home Assistant onboarding.
2. Go to **Settings → Devices & Services → Add Integration → HA Simulator Lab**.
3. Configure:
   - **Default simulated Wi-Fi SSID:** `LabWiFi` (or any synthetic lab name)
   - **Optional Orchestrator URL:** `http://172.29.0.5:8099`
   - **Show Simulator Lab in the sidebar:** `true`
4. Open **Simulator Lab → Protocol Packs** in the sidebar to enable/disable packs and spawn simulated devices.

### Opting Into Vendor Packs (Off by Default)

Open-standard packs (`mqtt`, `http_rest`, `mdns_ssdp`, `modbus`, `snmp`) are enabled by default. To also enable opt-in vendor packs (`unifi`, `av_matrix`) at startup, pass `SIM_PACKS` in `.env` next to `docker-compose.yml`:

```bash
cat > /opt/ha-simulator-lab/.env <<'EOF'
TZ=UTC
SIM_NETWORK_MODE=isolated_ipam
SIM_PACKS=mqtt,http_rest,mdns_ssdp,modbus,snmp,unifi,av_matrix
EOF

sudo docker compose up -d
```

You can also toggle any pack live from **Simulator Lab → Protocol Packs** or via the Orchestrator HTTP API (`http://172.29.0.5:8099/api/packs/<pack_id>/enable`).

---

## Step 6: Seed Devices (Procedural, Live Clone, or Sanitized Bundle)

You have three ways to populate your cloud sandbox without committing personal data:

1. **Zero-Config Home Builder:** Apply a 1-click preset (`Apartment`, `Suburban Home`, `Smart Office`) and run the **Bulk Procedural Device Generator**.
2. **Live HA API Cloner:** In **Simulator Lab → Clone & Import**, enter your source HA URL and an ephemeral Long-Lived Access Token (never persisted), enable anonymization, preview, and clone.
3. **CLI Bundle Exporter:** Run `tools/export_ha_bundle.py` locally and upload the resulting scrubbed JSON files in **Clone & Import**:
   ```bash
   python3 tools/export_ha_bundle.py --config-dir /path/to/ha/config --out-dir ./bundle --anonymize
   # or over SSH:
   python3 tools/export_ha_bundle.py --ssh-target user@ha-host --out-dir ./bundle --anonymize
   # or via HA REST API:
   HA_TOKEN=<your-token> python3 tools/export_ha_bundle.py --ha-url http://ha.local:8123 --out-dir ./bundle --anonymize
   ```

---

## Operations & Verification

```bash
# Check container health
ssh ubuntu@<TAILSCALE_IP> "cd /opt/ha-simulator-lab && sudo docker compose ps"

# Tail orchestrator logs
ssh ubuntu@<TAILSCALE_IP> "sudo docker logs -f ha-sim-orchestrator"

# Verify orchestrator health from inside the Docker network
ssh ubuntu@<TAILSCALE_IP> "sudo docker exec ha-simulator-lab curl -s http://172.29.0.5:8099/api/health"
```
