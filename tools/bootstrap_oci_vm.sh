#!/bin/bash
# ==============================================================================
# Generic OCI Always Free ARM64 VM Bootstrap Script for HA Simulator Lab
# ==============================================================================
# Supports two modes:
#   1. Directly on the OCI Ubuntu 24.04 ARM64 VM:
#        sudo ./tools/bootstrap_oci_vm.sh --install-host
#
#   2. From your local workstation:
#        ./tools/bootstrap_oci_vm.sh --remote ubuntu@<OCI_PUBLIC_IP> [--ssh-key ~/.ssh/id_ed25519]
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REMOTE_TARGET=""
SSH_KEY=""
REMOTE_LAB_DIR="/opt/ha-simulator-lab"

usage() {
    echo "Usage:"
    echo "  On OCI VM directly: sudo $0 --install-host"
    echo "  From workstation:   $0 --remote <user@oci-ip-or-tailscale-host> [--ssh-key <path>]"
    exit 1
}

install_host_dependencies() {
    echo "Installing Docker, Docker Compose plugin, Tailscale, and helper tools..."
    export DEBIAN_FRONTEND=noninteractive
    sudo apt-get update -y
    sudo apt-get install -y ca-certificates curl gnupg lsb-release rsync jq python3

    if ! command -v docker &>/dev/null; then
        curl -fsSL https://get.docker.com | sudo sh
        sudo usermod -aG docker "${SUDO_USER:-$USER}" || true
    fi

    if ! command -v tailscale &>/dev/null; then
        curl -fsSL https://tailscale.com/install.sh | sh
    fi

    sudo mkdir -p "$REMOTE_LAB_DIR"
    sudo chown -R "${SUDO_USER:-$USER}:${SUDO_USER:-$USER}" "$REMOTE_LAB_DIR"

    # Permit Tailscale interface and HA port on OCI Ubuntu default iptables
    if command -v iptables &>/dev/null; then
        sudo iptables -I INPUT -i tailscale0 -j ACCEPT 2>/dev/null || true
        sudo iptables -I INPUT -p tcp --dport 8123 -j ACCEPT 2>/dev/null || true
    fi

    echo "Host dependencies installed. Next: run 'sudo tailscale up' and 'docker compose up -d --build'."
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --remote)
            REMOTE_TARGET="$2"
            shift 2
            ;;
        --ssh-key)
            SSH_KEY="$2"
            shift 2
            ;;
        --install-host)
            install_host_dependencies
            exit 0
            ;;
        *)
            usage
            ;;
    esac
done

if [[ -z "$REMOTE_TARGET" ]]; then
    usage
fi

SSH_OPTS="-o StrictHostKeyChecking=accept-new"
if [[ -n "$SSH_KEY" ]]; then
    SSH_OPTS="$SSH_OPTS -i $SSH_KEY"
fi

REMOTE_USER="${REMOTE_TARGET%@*}"
REMOTE_HOST="${REMOTE_TARGET#*@}"
if [[ "$REMOTE_USER" == "$REMOTE_HOST" ]]; then
    REMOTE_USER="ubuntu"
fi

scp $SSH_OPTS "$SCRIPT_DIR/bootstrap_oci_vm.sh" "${REMOTE_USER}@${REMOTE_HOST}:/tmp/bootstrap_oci_vm.sh"
ssh $SSH_OPTS "${REMOTE_USER}@${REMOTE_HOST}" "chmod +x /tmp/bootstrap_oci_vm.sh && /tmp/bootstrap_oci_vm.sh --install-host"

ssh $SSH_OPTS "${REMOTE_USER}@${REMOTE_HOST}" "mkdir -p ${REMOTE_LAB_DIR}"
rsync -avz --progress -e "ssh $SSH_OPTS" \
    --exclude='.git/' \
    --exclude='__pycache__/' \
    --exclude='*.pyc' \
    --exclude='ha_config/' \
    --exclude='sim_state/' \
    "$REPO_DIR/" "${REMOTE_USER}@${REMOTE_HOST}:${REMOTE_LAB_DIR}/"

ssh $SSH_OPTS "${REMOTE_USER}@${REMOTE_HOST}" "cd ${REMOTE_LAB_DIR} && sudo docker compose up -d --build"

echo "HA Simulator Lab is running on ${REMOTE_HOST}:8123"
echo "Secure it with Tailscale: ssh ${REMOTE_USER}@${REMOTE_HOST} 'sudo tailscale up && tailscale ip -4'"
