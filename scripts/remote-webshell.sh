#!/bin/bash
# =============================================================================
# WebShell VM Setup Script
# Run this on the REMOTE VM that will host webshell containers
#
# What this does:
#   1. Installs Docker
#   2. Generates TLS certificates for secure remote Docker access
#   3. Configures Docker daemon to listen on TCP with TLS
#   4. Sets up the webshell isolated network
#   5. Prints the config values you need to paste into CTFd
# =============================================================================

set -euo pipefail

# ── Config ────────────────────────────────────────────────────────────────
REMOTE_VM_IP="${1:-$(curl -s ifconfig.me)}"   # Pass IP as arg or auto-detect
DOCKER_PORT=2376
CERT_DIR="/etc/docker/tls"
DAYS_VALID=3650   # 10 years

echo "=============================================="
echo "  WebShell VM Setup"
echo "  Remote IP: $REMOTE_VM_IP"
echo "=============================================="

# ── Install Docker ────────────────────────────────────────────────────────
if ! command -v docker &>/dev/null; then
    echo "[*] Installing Docker..."
    curl -fsSL https://get.docker.com | sh
    systemctl enable docker
    systemctl start docker
else
    echo "[*] Docker already installed: $(docker --version)"
fi

# ── Generate TLS Certs ────────────────────────────────────────────────────
echo "[*] Generating TLS certificates..."
mkdir -p "$CERT_DIR"
cd "$CERT_DIR"

# CA key + cert
openssl genrsa -out ca-key.pem 4096
openssl req -new -x509 -days $DAYS_VALID \
    -key ca-key.pem \
    -out ca.pem \
    -subj "/CN=docker-ca"

# Server key + cert (signed by CA)
openssl genrsa -out server-key.pem 4096
openssl req -new -key server-key.pem -out server.csr \
    -subj "/CN=$REMOTE_VM_IP"

# SAN extension for the server cert
cat > extfile.cnf << EOF
subjectAltName = IP:$REMOTE_VM_IP,IP:127.0.0.1
extendedKeyUsage = serverAuth
EOF

openssl x509 -req -days $DAYS_VALID \
    -in server.csr \
    -CA ca.pem -CAkey ca-key.pem -CAcreateserial \
    -out server-cert.pem \
    -extfile extfile.cnf

# Client key + cert (used by CTFd to authenticate)
openssl genrsa -out client-key.pem 4096
openssl req -new -key client-key.pem -out client.csr \
    -subj "/CN=ctfd-client"

cat > extfile-client.cnf << EOF
extendedKeyUsage = clientAuth
EOF

openssl x509 -req -days $DAYS_VALID \
    -in client.csr \
    -CA ca.pem -CAkey ca-key.pem -CAcreateserial \
    -out client-cert.pem \
    -extfile extfile-client.cnf

# Lock down permissions
chmod 0400 ca-key.pem server-key.pem client-key.pem
chmod 0444 ca.pem server-cert.pem client-cert.pem

echo "[*] Certificates generated in $CERT_DIR"

# ── Configure Docker Daemon ────────────────────────────────────────────────
echo "[*] Configuring Docker daemon..."

cat > /etc/docker/daemon.json << EOF
{
  "hosts": ["unix:///var/run/docker.sock", "tcp://0.0.0.0:$DOCKER_PORT"],
  "tls": true,
  "tlsverify": true,
  "tlscacert": "$CERT_DIR/ca.pem",
  "tlscert": "$CERT_DIR/server-cert.pem",
  "tlskey": "$CERT_DIR/server-key.pem",
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "3"
  }
}
EOF

# Override systemd unit to remove the -H fd:// flag (conflicts with daemon.json hosts)
mkdir -p /etc/systemd/system/docker.service.d
cat > /etc/systemd/system/docker.service.d/override.conf << EOF
[Service]
ExecStart=
ExecStart=/usr/bin/dockerd
EOF

systemctl daemon-reload
systemctl restart docker
echo "[*] Docker daemon restarted with TLS on port $DOCKER_PORT"

# ── Setup Networks ─────────────────────────────────────────────────────────
echo "[*] Setting up Docker networks..."

# Isolated network for webshell containers (no internet)
if ! docker network inspect webshell_isolated_net &>/dev/null; then
    docker network create \
        --driver bridge \
        --internal \
        --label ctf.managed=true \
        --label ctf.webshell=true \
        webshell_isolated_net
    echo "[*] Created webshell_isolated_net (internal, no internet)"
fi

# Challenge network (for accessing challenge containers)
if ! docker network inspect challenge_net &>/dev/null; then
    docker network create \
        --driver bridge \
        --label ctf.managed=true \
        challenge_net
    echo "[*] Created challenge_net"
fi

# ── Firewall ───────────────────────────────────────────────────────────────
echo "[*] Configuring firewall..."
if command -v ufw &>/dev/null; then
    # Only allow Docker port from CTFd server (replace with your CTFd IP)
    echo "    [!] Remember to run: ufw allow from <CTFD_IP> to any port $DOCKER_PORT"
    ufw allow from 0.0.0.0/0 to any port $DOCKER_PORT comment "Docker TLS - RESTRICT TO CTFD IP"
fi

# ── Output client certs for CTFd ───────────────────────────────────────────
echo ""
echo "=============================================="
echo "  SETUP COMPLETE"
echo "=============================================="
echo ""
echo "Copy these 3 files to your CTFd server and"
echo "put them somewhere safe (e.g. /opt/ctfd-certs/):"
echo ""
echo "  $CERT_DIR/ca.pem"
echo "  $CERT_DIR/client-cert.pem"
echo "  $CERT_DIR/client-key.pem"
echo ""
echo "Then in CTFd Admin → WebShell → Settings, set:"
echo ""
echo "  Docker Host:     tcp://$REMOTE_VM_IP:$DOCKER_PORT"
echo "  CA Cert path:    /opt/ctfd-certs/ca.pem"
echo "  Client Cert:     /opt/ctfd-certs/client-cert.pem"
echo "  Client Key:      /opt/ctfd-certs/client-key.pem"
echo ""
echo "Or copy cert CONTENTS directly into the settings fields."
echo ""

# Print cert contents for easy copy-paste
echo "--- CA CERT (ca.pem) ---"
cat "$CERT_DIR/ca.pem"
echo ""
echo "--- CLIENT CERT (client-cert.pem) ---"
cat "$CERT_DIR/client-cert.pem"
echo ""
echo "--- CLIENT KEY (client-key.pem) ---"
cat "$CERT_DIR/client-key.pem"