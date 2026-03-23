# CTFd Infrastructure & Challenge Orchestration

A streamlined, production-ready setup for deploying **CTFd with Docker-based challenge orchestration**, supporting per-team isolated containers and dynamic flags.

---

## 🚀 Features

* Per-team challenge isolation (Docker containers)
* Dynamic flag generation
* Automatic container lifecycle & cleanup
* Web-based interactive shells
* Nginx reverse proxy (HTTP/HTTPS ready)
* Fully automated deployment (VM + Docker + CTFd)

---

## 📦 Requirements

### Option A — Local VM / Server

* Docker (20.10+)
* Docker Compose (v2)

### Option B — Proxmox Deployment

* Proxmox host
* SSH key configured
* Internet access

---

## ⚡ Quick Start (Already have Docker)

```bash
git clone https://github.com/YOUR_USERNAME/ctfd-orchestration.git
cd ctfd-orchestration/scripts

chmod +x setup.sh
./setup.sh
```

Access:

```
http://localhost
```

---

## 🖥️ Automated VM Deployment (Proxmox)

This project supports **fully automated deployment** on Proxmox:

### 1. Run deploy script on Proxmox host

```bash
chmod +x deploy-vm.sh
./deploy-vm.sh
```

### 2. What happens automatically

* Creates a Debian VM
* Installs Docker + dependencies
* Clones this repository
* Runs `setup.sh`
* Starts all services

### 3. Output

At the end, you’ll get:

```
VM ID: <id>
IP: <vm-ip>
```

Access:

```
http://<vm-ip>
```

---

## 📁 Project Structure

```
ctfd-orchestration/
├── docker-compose.yml
├── scripts/
│   └── setup.sh
├── CTFd/
├── challenges/
└── nginx/
```

---

## ⚙️ Setup Script

The `setup.sh` script:

* Generates secrets
* Creates `.env`
* Configures nginx
* Builds Docker images
* Starts all services
* Automatically configures CTFd

---

## 🔐 HTTPS (Optional)

```bash
cd scripts
./https.sh
```

Or manually:

```bash
docker compose run --rm certbot certonly \
  --webroot -w /var/www/certbot -d your-domain.com
```

---

## 🧪 Useful Commands

```bash
docker compose ps
docker compose logs -f
docker compose down
docker compose restart
```

---

## 🛠 Troubleshooting

```bash
docker compose ps
docker logs ctfd
docker logs ctfd-nginx
```

---

## 📌 Notes

* Default admin credentials are printed during setup
* Ports 80/443 must be available
* Docker socket is required for challenge containers

---

## TODO

- [ ] Swicthing Nginx/Certbot to Traefik/Cloudflare
- [ ] Allow themes to update wihtout bugging out UI with Webshells Plugin
- [ ] Adding additional Chellenges
- [ ] Test HTTPS script

---

## 📄 License

MIT
