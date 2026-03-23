#!/bin/bash
set -e

echo "Attempting Docker convenience install..."

if curl -fsSL https://get.docker.com | sh; then
    echo "Docker installed successfully via convenience script"

else
    echo "Convenience script failed, attempting manual Debian install"

    # Remove conflicting packages
    sudo apt remove -y docker.io docker-compose docker-doc podman-docker containerd runc || true

    # Install prerequisites
    sudo apt update
    sudo apt install -y ca-certificates curl

    lsb_dist="$(. /etc/os-release && echo "$ID")"

    # Add Docker GPG key
    sudo install -m 0755 -d /etc/apt/keyrings
    sudo curl -fsSL https://download.docker.com/linux/$lsb_dist/gpg -o /etc/apt/keyrings/docker.asc
    sudo chmod a+r /etc/apt/keyrings/docker.asc

    # Add repository
    sudo tee /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/$lsb_dist
Suites: $(. /etc/os-release && echo "$VERSION_CODENAME")
Components: stable
Signed-By: /etc/apt/keyrings/docker.asc
EOF

    sudo apt update
    sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

sudo systemctl enable docker
sudo systemctl start docker