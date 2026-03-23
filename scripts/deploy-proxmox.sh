#!/usr/bin/env bash
set -Eeuo pipefail

# ============================================================================
# CONFIG
# ============================================================================

IMAGE_NAME="debian-12-genericcloud-amd64.qcow2"
IMAGE_URL="https://cloud.debian.org/images/cloud/bookworm/latest/${IMAGE_NAME}"

IMAGE_STORAGE="/var/lib/vz/template/qcow2"
SNIPPET_STORAGE="/var/lib/vz/snippets"

STORAGE="local-lvm"
BRIDGE="vmbr0"

VM_MEMORY=4096
VM_CORES=2
VM_DISK_SIZE="40G"
VM_NAME_PREFIX="docker-vm"

SSH_KEY="/root/.ssh/id_rsa.pub"

APP_DIR_LOCAL="$(pwd)"

LOG_FILE="/var/log/proxmox-deploy.log"

# ============================================================================
# LOGGING
# ============================================================================

exec > >(tee -a "$LOG_FILE") 2>&1

# ============================================================================
# PRECHECKS
# ============================================================================

echo "==> Checking required files"

command -v qm >/dev/null || { echo "qm not found"; exit 1; }
command -v pvesh >/dev/null || { echo "pvesh not found"; exit 1; }
command -v ssh >/dev/null || { echo "ssh not found"; exit 1; }
command -v scp >/dev/null || { echo "scp not found"; exit 1; }

[[ -f "$SSH_KEY" ]] || { echo "Missing SSH key"; exit 1; }

mkdir -p "$IMAGE_STORAGE" "$SNIPPET_STORAGE"

# ============================================================================
# CLEANUP ON FAILURE
# ============================================================================

cleanup() {
  echo "[!] Error occurred. Cleaning up VM $VMID"
  qm destroy "$VMID" --purge >/dev/null 2>&1 || true
}
trap cleanup ERR

# ============================================================================
# DOWNLOAD IMAGE
# ============================================================================

if [[ ! -f "${IMAGE_STORAGE}/${IMAGE_NAME}" ]]; then
  echo "==> Downloading Debian cloud image"
  wget -q -O "${IMAGE_STORAGE}/${IMAGE_NAME}" "$IMAGE_URL"
else
  echo "==> Cloud image exists"
fi

# ============================================================================
# VM ID
# ============================================================================

echo "==> Finding available VMID"
VMID=$(pvesh get /cluster/nextid)
VM_NAME="${VM_NAME_PREFIX}-${VMID}"

echo "==> VMID: $VMID"

# ============================================================================
# CLOUD-INIT CONFIG
# ============================================================================

USER_DATA="${SNIPPET_STORAGE}/user-${VMID}.yml"

cat > "$USER_DATA" <<EOF
#cloud-config
hostname: ${VM_NAME}

users:
  - name: debian
    groups: sudo
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys:
      - $(cat ${SSH_KEY})

package_update: true
package_upgrade: true

packages:
  - docker.io
  - docker-compose-plugin
  - git

runcmd:
  - systemctl enable docker
  - systemctl start docker
EOF

# ============================================================================
# CREATE VM
# ============================================================================

echo "==> Creating VM"

qm create "$VMID" \
  --name "$VM_NAME" \
  --memory "$VM_MEMORY" \
  --cores "$VM_CORES" \
  --net0 virtio,bridge="$BRIDGE"

# ============================================================================
# IMPORT DISK
# ============================================================================

echo "==> Importing VM"

qm importdisk "$VMID" \
  "${IMAGE_STORAGE}/${IMAGE_NAME}" \
  "$STORAGE"

qm set "$VMID" \
  --scsihw virtio-scsi-pci \
  --scsi0 "${STORAGE}:vm-${VMID}-disk-0" \
  --ide2 "${STORAGE}:cloudinit" \
  --boot order=scsi0 \
  --serial0 socket \
  --vga serial0 \
  --ipconfig0 ip=dhcp \
  --cicustom "user=local:snippets/$(basename $USER_DATA)" \
  --sshkeys "$SSH_KEY"

# Resize disk
qm resize "$VMID" scsi0 "$VM_DISK_SIZE"

# ============================================================================
# START VM
# ============================================================================

echo "==> Starting VM"
qm start "$VMID"

# ============================================================================
# WAIT FOR IP
# ============================================================================

echo "==> Waiting for VM IP..."

for i in {1..60}; do
  VM_IP=$(qm guest cmd "$VMID" network-get-interfaces 2>/dev/null | \
    jq -r '.. | .["ip-addresses"]? // empty | .[]? | select(.["ip-address-type"]=="ipv4") | .["ip-address"]' | head -n1)

  if [[ -n "$VM_IP" ]]; then
    break
  fi
  sleep 5
done

[[ -z "$VM_IP" ]] && { echo "Failed to get IP"; exit 1; }

echo "==> VM IP: $VM_IP"

# ============================================================================
# WAIT FOR SSH
# ============================================================================

echo "==> Waiting for SSH..."

until ssh -o StrictHostKeyChecking=no -o ConnectTimeout=5 debian@"$VM_IP" "echo ready" &>/dev/null; do
  sleep 5
done

echo "==> SSH is ready"

# ============================================================================
# DEPLOY APPLICATION
# ============================================================================

echo "==> Deploying application"

ssh debian@"$VM_IP" "mkdir -p /opt/app"

scp "$COMPOSE_FILE" debian@"$VM_IP":/opt/app/docker-compose.yml
scp "$SETUP_SCRIPT" debian@"$VM_IP":/opt/app/setup.sh

ssh debian@"$VM_IP" <<EOF
set -e

# Clone repo
git clone https://github.com/nolansf/ctfd-orchestration.git /opt/ctfd

cd /opt/ctfd/scripts

chmod +x setup.sh

# Run setup
./setup.sh
EOF

# ============================================================================
# DONE
# ============================================================================

echo "================================================="
echo " VM READY"
echo " ID: $VMID"
echo " IP: $VM_IP"
echo " NAME: $VM_NAME"
echo "================================================="