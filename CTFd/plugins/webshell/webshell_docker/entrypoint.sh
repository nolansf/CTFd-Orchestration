#!/bin/bash
#
# WebShell Container Entrypoint
#
# Keeps the container alive. All user setup (useradd, chpasswd, bashrc)
# is handled by container_manager.py via docker exec after startup.
# This script must not exit — Docker will restart the container if it does.
#

# Print startup info
echo "[WebShell] Container started at: $(date -Iseconds)"
echo "[WebShell] Waiting for setup via container_manager..."

# Create challenge dir if not mounted
mkdir -p /challenges
chmod 755 /challenges

# Stay alive — container_manager connects and runs exec_run calls
# against this running container to set up the team user
exec sleep infinity