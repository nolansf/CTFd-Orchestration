#!/bin/sh
# ============================================================================
# Challenge entrypoint
# Called by the CTFd-Docker-Plugin when a team requests an instance.
#
# The plugin injects the flag as the FLAG environment variable.
# This script writes it to /flag.txt then starts the challenge service.
# ============================================================================

set -e

# ── Write flag ────────────────────────────────────────────────────────────────
# The plugin sets $FLAG to the generated flag string (static or random).
# We write it to /flag.txt owned root:ctf mode 640 so the challenge binary
# (running as uid 1337 / group ctf) can read it, but players cannot read
# it directly even with arbitrary file read (world-unreadable).
FLAG="${FLAG:-flag{MISSING_FLAG_ENV_VAR}}"
printf '%s\n' "$FLAG" > /flag.txt
chown root:ctf /flag.txt
chmod 640 /flag.txt

# ── Start service ─────────────────────────────────────────────────────────────
# Choose ONE block below and delete the others.

# ── pwn / misc: socat wrapper (recommended for TCP binary challenges) ─────────
# fork = new process per connection so a crashing exploit doesn't kill
# the listener for other teams.
# pty,stderr,setsid,sigint,sane = proper TTY for pwntools/nc interaction.
exec socat \
    TCP-LISTEN:4444,reuseaddr,fork \
    EXEC:"/challenge/challenge,pty,stderr,setsid,sigint,sane"         # ← CHANGE binary name/port

# ── pwn: raw binary (single connection at a time, simpler) ───────────────────
# Use this if you want participants to nc directly without socat wrapping.
# exec su -s /bin/sh ctf -c "exec /challenge/challenge"

# ── web: Python / Flask / Django ──────────────────────────────────────────────
# exec su -s /bin/sh ctf -c "exec python3 /challenge/app.py"

# ── web: Gunicorn (production Python web server) ─────────────────────────────
# exec su -s /bin/sh ctf -c "exec gunicorn --bind 0.0.0.0:4444 --workers 2 app:app"

# ── web: Node.js ──────────────────────────────────────────────────────────────
# exec su -s /bin/sh ctf -c "exec node /challenge/server.js"

# ── web: PHP built-in server ──────────────────────────────────────────────────
# exec su -s /bin/sh ctf -c "exec php -S 0.0.0.0:4444 -t /challenge/public"