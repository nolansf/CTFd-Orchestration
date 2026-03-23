# CTF WebShell Container
#
# Security model:
#   - Runs as non-root team user (uid 1000+abs(team_id))
#   - cap_drop ALL, cap_add NONE at runtime — zero Linux capabilities
#   - Users created at runtime by _setup_team_user (still needs CHOWN/
#     SETGID/SETUID caps — see container_manager.py note)
#   - /challenges mounted read-only; world-readable so any team user can
#     read challenge files without group membership tricks
#   - /tmp sticky-bit writable scratch space
#   - No internet (webshell_isolated_net internal=true)
#   - challenge_net for reaching challenge containers by hostname
#   - No setuid/setgid binaries
#   - pids_limit/mem_limit/cpu_quota enforced by container_manager

FROM ubuntu:22.04

# Force UTF-8 throughout build and at runtime.
# Without LANG=en_US.UTF-8 the PTY defaults to ASCII and box-drawing
# characters in the MOTD render as garbage (the â,ð mojibake).
ENV DEBIAN_FRONTEND=noninteractive \
    LANG=en_US.UTF-8 \
    LANGUAGE=en_US:en \
    LC_ALL=en_US.UTF-8

# ── System packages ────────────────────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
        locales \
        bash coreutils findutils grep less procps \
        python3 python3-pip \
        gdb binutils \
        file xxd \
        netcat-openbsd socat \
        curl wget \
        git \
        openssl \
        jq \
        vim nano \
    && locale-gen en_US.UTF-8 \
    && update-locale LANG=en_US.UTF-8 \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Common Python CTF libraries
RUN pip3 install --no-cache-dir \
        pwntools \
        pycryptodome \
        requests \
        sympy

# ── Users and groups ───────────────────────────────────────────────────────────
RUN groupadd -r challenge -g 1000 \
 && useradd -m -s /bin/bash -u 1000 -g challenge ctf

# ── Challenge directory ────────────────────────────────────────────────────────
# World-readable (755) so the volume-mounted files are accessible regardless
# of whether the Docker mount overrides the ownership.
RUN mkdir -p /challenges \
 && chown root:root /challenges \
 && chmod 755 /challenges

# ── /tmp ──────────────────────────────────────────────────────────────────────
RUN chmod 1777 /tmp

# ── System-wide shell environment ─────────────────────────────────────────────
RUN cat > /etc/profile.d/ctf_env.sh << 'ENVEOF'
export LANG=en_US.UTF-8
export LC_ALL=en_US.UTF-8
export PS1='\[\033[01;32m\]\u@webshell\[\033[00m\]:\[\033[01;34m\]\w\[\033[00m\]\$ '
alias ll='ls -la --color=auto'
alias la='ls -A --color=auto'
alias l='ls -CF --color=auto'
alias ..='cd ..'
alias ...='cd ../..'
alias challenge='cd /challenges'
alias chal='cd /challenges'
alias pwn='cd /challenges/pwn 2>/dev/null || cd /challenges'
alias web='cd /challenges/web 2>/dev/null || cd /challenges'
alias crypto='cd /challenges/crypto 2>/dev/null || cd /challenges'
alias rev='cd /challenges/rev 2>/dev/null || cd /challenges'
alias forensics='cd /challenges/forensics 2>/dev/null || cd /challenges'
alias py='python3'
alias python='python3'
alias pip='pip3'
export GDBHISTFILE="${HOME}/.gdb_history"
export PATH="${HOME}/.local/bin:${PATH}"
if [ -f /etc/motd ]; then cat /etc/motd; fi
cd /challenges 2>/dev/null || cd ~
ENVEOF

RUN chmod 644 /etc/profile.d/ctf_env.sh

# ── /etc/skel ─────────────────────────────────────────────────────────────────
RUN printf '%s\n' \
    'if [ -f /etc/profile.d/ctf_env.sh ]; then' \
    '    . /etc/profile.d/ctf_env.sh' \
    'fi' > /etc/skel/.bashrc

RUN printf '%s\n' \
    'set history save on' \
    'set history filename ~/.gdb_history' \
    'set history size 10000' \
    'set pagination off' \
    'set confirm off' > /etc/skel/.gdbinit

RUN cp /etc/skel/.bashrc /home/ctf/.bashrc \
 && cp /etc/skel/.gdbinit /home/ctf/.gdbinit \
 && chown ctf:challenge /home/ctf/.bashrc /home/ctf/.gdbinit \
 && chmod 644 /home/ctf/.bashrc /home/ctf/.gdbinit

# ── MOTD — ASCII only, no Unicode box-drawing ─────────────────────────────────
# Unicode characters require the terminal AND the PTY to agree on UTF-8.
# ASCII is unconditionally safe and renders correctly in every terminal.
RUN printf '%s\n' \
    '+------------------------------------------------------------------+' \
    '|           CTF WebShell Environment                               |' \
    '+------------------------------------------------------------------+' \
    '|  Challenge files : /challenges  (read-only)                      |' \
    '|  Home directory  : ~/                                            |' \
    '|  Scratch space   : /tmp                                          |' \
    '|                                                                  |' \
    '|  No internet access.                                             |' \
    '|  Reach challenge containers by hostname on challenge_net.        |' \
    '|                                                                  |' \
    '|  Quick commands:                                                 |' \
    '|    challenge / chal  - cd /challenges                            |' \
    '|    ll                - ls -la                                    |' \
    '|    py                - python3                                   |' \
    '|    pwn/web/crypto/rev/forensics - cd to category folder         |' \
    '+------------------------------------------------------------------+' \
    > /etc/motd

# ── Security hardening ─────────────────────────────────────────────────────────
# Strip setuid and setgid bits from all binaries.
# Combined with cap_drop ALL in container_manager, this means:
#   - su, sudo, passwd, newgrp etc. cannot escalate privileges
#   - ping, traceroute cannot open raw sockets (they need CAP_NET_RAW)
#   - No binary can gain capabilities it wasn't started with
RUN find / -xdev -perm -4000 -type f -exec chmod u-s {} \; 2>/dev/null || true \
 && find / -xdev -perm -2000 -type f -exec chmod g-s {} \; 2>/dev/null || true

# ── Entrypoint ────────────────────────────────────────────────────────────────
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

WORKDIR /challenges
USER root
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["/bin/bash", "-l"]