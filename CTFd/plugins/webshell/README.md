# CTFd WebShell Plugin

An interactive, browser-based terminal plugin for CTFd that gives each team a persistent, isolated shell environment running inside a Docker container. Teams can work on challenge files, run exploit scripts, and use CTF tooling directly from their browser — no SSH or local setup required

## Features

- Gives every CTF team one persistent Docker container running as their personal shell
- Container survives tab closes and reconnections — work is not lost between sessions
- Shell is delivered entirely through the browser via WebSocket + XTerm.js — no client software needed
- Containers have no internet access but can reach challenge containers on the internal challenge network
- Admins can monitor all running shells, execute commands in any container, and configure resource limits from the CTFd admin panel
- Supports running shell containers on either the same host as CTFd or a dedicated remote VM — switchable at runtime from the admin panel without restarting CTFd

## Structure

```
Webshell/
├── __init__.py              # Plugin entry point — registers routes, API, WebSocket
├── api.py                   # REST API endpoints for container/session/settings management
├── container_manager.py     # Docker client — creates, tracks, and destroys containers
├── websocket.py             # WebSocket handlers — proxies TTY between browser and container
├── config.py                # Persistent settings stored in CTFd's database
├── config.json
├── requirements.txt         # Python dependencies
├── REAME.md                 # This file
│
├── templates/
│   ├── webshell.html        # Player-facing terminal UI (XTerm.js)
│   └── admin_webshell.html  # Admin panel UI
│
└── webshell_docker/
    ├── Dockerfile           # Image definition for team shell containers
    └── entrypoint.sh        # Container startup script (creates team user, drops privileges)
```

## Architecture

```
Browser (XTerm.js)
      │
      │  WebSocket  (/socket.io)
      ▼
   nginx  (reverse proxy)
      │
      ▼
  CTFd container  (flask-socketio)
      │
      │  docker exec  (via Docker socket or TCP+TLS)
      ▼
  webshell_team_N  container
      │
      ▼
  /bin/bash  (running as teamN user, no root)
```

1. When a team member opens the shell page, their browser connects via WebSocket to CTFd
2. CTFd creates (or reconnects to) that team's Docker container via the Docker API
3. CTFd opens an exec session inside the container with a TTY and proxies all input/output between the browser and the container process
4. The container runs as an unprivileged team-specific user, has no internet access, and is resource-limited

## Installation

### Step 1 — Copy the plugin into CTFd
Place the ctfd_shell_plugin folder inside your CTFd plugins directory:
```
your-project/
└── CTFd/
    └── plugins/
        └── ctfd_shell_plugin/   ← plugin goes here
```

Your Dockerfile.ctfd already copies the entire CTFd/plugins/ directory into the image:

```dockerfile
COPY CTFd/plugins /opt/CTFd/CTFd/plugins
```
No changes to the Dockerfile are required.

### Step 2 — Build the webshell container image
The shell containers run from a separate image. Build it on the host where containers will run:

```bash
# Same-host setup — build on the CTFd host
docker build -t ctf-webshell:latest CTFd/plugins/ctfd_shell_plugin/webshell_docker/

# Remote-host setup — build on the remote VM
scp -r CTFd/plugins/ctfd_shell_plugin/webshell_docker/ user@remote-vm:~/
ssh user@remote-vm "docker build -t ctf-webshell:latest ~/webshell_docker/"
```

### Step 3 — Start CTFd

```bash
./scripts/setup.sh
# or
docker compose up -d --build
```

CTFd will automatically load the plugin on startup. You will see this in the logs if it loaded successfully:

```
[WebShell Plugin] Loaded successfully
[WebShell Plugin] Admin panel  → /admin/webshell
[WebShell Plugin] API          → /api/v1/webshell/
[WebShell Plugin] WebSocket    → /ws/shell
```

## Configuration

All settings can be changed at runtime from **Admin Panel → Plugins → WebShell** without restarting CTFd. Settings are stored in the CTFd database and persist across restarts.

### Same-Host Setup

This is the default configuration. Webshell containers run on the same Docker host as CTFd. No extra infrastructure is needed.

**docker-compose.yml requirements** (already handled in the provided compose file):

```yaml
ctfd:
  volumes:
    - /var/run/docker.sock:/var/run/docker.sock  # Required — gives CTFd access to Docker
    - challenge_files:/challenges:ro              # Optional — mounts challenge files into shells
  group_add:
    - "${DOCKER_GID}"                             # Required — lets CTFd use the Docker socket
  networks:
    - ctfd_net
    - challenge_net          # Required — so CTFd can reach challenge containers
    - webshell_isolated_net  # Required — so CTFd can reach webshell containers
```

**In the admin panel, leave Docker Host blank:**

```
Docker Host URL:  (empty)
```

When the Docker Host field is empty, the plugin uses `unix:///var/run/docker.sock` automatically.

**Networks** (defined in docker-compose.yml):

| Network | Purpose | Internet access |
|---|---|---|
| `ctfd_net` | CTFd ↔ DB ↔ Redis ↔ Nginx | No |
| `challenge_net` | CTFd + challenge containers + webshell containers | Configurable |
| `webshell_isolated_net` | Webshell containers only | No (internal) |

Each webshell container is connected to **both** `webshell_isolated_net` (primary, no internet) and `challenge_net` (secondary, for reaching challenge services), giving teams shell access to challenges without internet access.

---

### Remote-Host Setup

Run webshell containers on a dedicated VM to keep them isolated from the CTFd infrastructure. The plugin connects to the remote Docker daemon over TCP with mutual TLS authentication.

#### Step 1 — Prepare the remote VM

Copy `setup_webshell_vm.sh` to the remote VM and run it:

```bash
scp setup_webshell_vm.sh user@remote-vm:~/
ssh user@remote-vm "sudo bash ~/setup_webshell_vm.sh "
```

This script will:
- Install Docker if not present
- Generate a CA certificate and client/server TLS certificate pairs
- Configure the Docker daemon to listen on TCP port 2376 with TLS verification
- Create the `challenge_net` and `webshell_isolated_net` networks on the remote host
- Print the certificate contents to copy to the CTFd host

#### Step 2 — Copy certificates to the CTFd host

```bash
# On the remote VM, the certs are at /etc/docker/tls/
# Copy these three files to your CTFd server:
scp user@remote-vm:/etc/docker/tls/ca.pem          /opt/ctfd-certs/
scp user@remote-vm:/etc/docker/tls/client-cert.pem /opt/ctfd-certs/
scp user@remote-vm:/etc/docker/tls/client-key.pem  /opt/ctfd-certs/

chmod 600 /opt/ctfd-certs/client-key.pem
```

#### Step 3 — Mount the certs into the CTFd container

Add a volume to your `docker-compose.yml` so the certs are accessible inside CTFd:

```yaml
ctfd:
  volumes:
    - /var/run/docker.sock:/var/run/docker.sock  # Still needed for ctfd_docker_plugin
    - /opt/ctfd-certs:/opt/ctfd-certs:ro         # TLS certs for remote webshell VM
```

#### Step 4 — Configure the plugin via the admin panel

Navigate to **Admin Panel → Plugins → WebShell → Settings** and fill in:

| Field | Example value |
|---|---|
| Docker Host URL | `tcp://192.168.1.50:2376` |
| TLS CA Certificate | `/opt/ctfd-certs/ca.pem` *(file path)* or paste PEM content directly |
| TLS Client Certificate | `/opt/ctfd-certs/client-cert.pem` |
| TLS Client Key | `/opt/ctfd-certs/client-key.pem` |

Click **Test Connection** to verify. You should see:

```
✔ Connected — Docker 24.x.x, 0 containers running
```

Click **Save**. The plugin reconnects to the remote host immediately — no CTFd restart needed.

#### Step 5 — Build the webshell image on the remote VM

```bash
scp -r CTFd/plugins/ctfd_shell_plugin/webshell_docker/ user@remote-vm:~/
ssh user@remote-vm "docker build -t ctf-webshell:latest ~/webshell_docker/"
```

#### Firewall

Restrict port 2376 on the remote VM to only accept connections from the CTFd server IP:

```bash
# On the remote VM
ufw allow from  to any port 2376
ufw deny 2376
```

---

## Admin Panel

Access at: **Admin Panel → Plugins → WebShell**

### Containers tab

Shows all currently running team shell containers with their status, user, session count, creation time, and last access time. Each row has a **Stop** button and an **Exec** shortcut that pre-fills the team ID in the command panel.

**Stop All Containers** terminates every running shell container. Teams will be disconnected and their containers recreated fresh on next connection.

### Sessions tab

Shows all active WebSocket connections (live browser connections to shells).

### Command Exec tab

Run an arbitrary command inside any team's container as either the team user or root. Useful for debugging, checking file permissions, or investigating suspicious activity.

### Settings tab

| Setting | Description | Default |
|---|---|---|
| Docker Image | Image used for new shell containers | `ctf-webshell:latest` |
| Memory Limit | Max RAM per container | `256m` |
| CPU Limit | Max CPU cores per container | `0.5` |
| PID Limit | Max processes per container | `100` |
| Idle Timeout | Minutes before an idle container is stopped | `60` |
| Max Sessions per Team | Max simultaneous WebSocket connections per team | `5` |
| Challenge Network | Docker network for challenge access | `challenge_net` |
| Isolated Network | Docker network with no internet (for shell containers) | `webshell_isolated_net` |
| Enable WebShell | Allow participants to access the shell | `true` |
| Require Team Membership | Block solo users without a team | `true` |
| Docker Host URL | Remote Docker TCP address, or blank for local socket | *(blank)* |
| TLS CA / Client Cert / Key | Certificates for remote Docker TLS auth | *(blank)* |

Changes to resource limits (memory, CPU, PIDs) apply to **new containers only**. Use **Stop All Containers** then let teams reconnect to apply new limits to everyone.

---

## Player Experience

Players access the shell at `/api/v1/webshell/` or through a link you add to the CTFd navbar.

The shell interface includes:
- A full terminal powered by XTerm.js with copy/paste support
- A collapsible sidebar with container info, quick-navigation shortcuts, and CTF tool shortcuts
- Terminal search (Ctrl+F)
- A **Reset Container** button that stops and recreates their container (useful if they break something)
- A persistent connection — refreshing the browser or closing the tab does not destroy their container or running processes

**Challenge files** are available at `/challenges` inside the shell if the `challenge_files` Docker volume is mounted (configured in `docker-compose.yml`).

---

## Security Model

| Control | Implementation |
|---|---|
| No internet access | Shell containers run on `webshell_isolated_net` which is an `internal: true` Docker network |
| No root in shell | Containers run as an unprivileged `teamN` user created by `entrypoint.sh` |
| Dropped capabilities | `cap_drop: ALL`, only `CHOWN`, `SETGID`, `SETUID` re-added for user setup |
| Resource limits | Configurable memory, CPU, and PID caps enforced by Docker |
| One container per team | Teams cannot affect each other's containers |
| TLS on remote host | Mutual TLS with client certificates prevents unauthorised access to the remote Docker daemon |
| Auth required for shell | WebSocket connection is rejected if the user is not logged in and in a team |

