The exact workflow to get a challenge visible in the plugin

Step 1 — structure your challenge directory:
```
challenges/my-pwn/
├── Dockerfile          ← renamed from Dockerfile.challenge
├── entrypoint.sh       ← renamed from entrypoint.challenge.sh
└── challenge/
    └── vuln            ← your compiled binary
```

Step 2 — build the image on the Docker host:
```bash
cd challenges/my-pwn
docker build -t my-pwn-chal:latest .
```
The image must be built on the same host that CTFd's Docker socket connects to (the host running ctfd in your compose stack). The plugin calls client.images.get('my-pwn-chal:latest') — if the image isn't there, the challenge will fail to spawn.

Step 3 — register it in CTFd:
- Admin → Challenges → New Challenge → type: Container
- Name, category, description, points as normal
- Image: `my-pwn-chal:latest` (exactly the tag from step 2)
- Internal Port: `4444` (must match your `EXPOSE` and what `socat` listens on)
- Command: leave empty — your `ENTRYPOINT` handles everything
- Connection type: `tcp` for pwn/misc, `http` for web
- Flag pattern: `CTF{static_flag}` for static, or `CTF{prefix_<ran_16>}` for per-team random flags

Step 4 — adding challenges after the CTF is running:
```bash
# Build the new image on the host
docker build -t new-web-chal:latest challenges/new-web/

# Then register it in CTFd admin — no restart needed
```

The plugin queries client.images.list() to populate the image dropdown in the admin UI, so your newly built image appears there immediately without restarting anything.