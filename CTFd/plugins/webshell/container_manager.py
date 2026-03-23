"""
WebShell Container Manager
"""

import docker
import secrets
import hashlib
import tempfile
import os
from datetime import datetime
from threading import Lock, Thread
import time


class ContainerManager:
    """
    Singleton manager for team shell containers.
    Thread-safe.  Supports local Docker socket or remote Docker over TLS.
    """

    _instance = None
    _lock = Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self.client = None
        self.app = None
        self._secret_key = None

        # Container tracking: team_id -> container_info dict
        self._containers: dict = {}
        self._containers_lock = Lock()

        # Per-team creation locks — prevent two simultaneous creates for same team
        self._creation_locks: dict = {}
        self._creation_locks_lock = Lock()

        # Active WebSocket sessions: team_id -> session_count
        self._sessions: dict = {}
        self._sessions_lock = Lock()

        # Connection config
        self._docker_host       = None
        self._tls_ca_cert       = None
        self._tls_client_cert   = None
        self._tls_client_key    = None

        # Container config
        self._network_name      = 'challenge_net'
        self._isolated_network  = 'webshell_isolated_net'
        self._image             = 'ctf-webshell:latest'
        self._max_idle_minutes  = 60
        self._memory_limit      = '256m'
        self._cpu_limit         = 0.5
        self._pids_limit        = 100
        self._challenge_files_volume = 'challenge_files'  # Docker volume → /challenges (ro)

        # Security: does the Docker host support no-new-privileges?
        self._secopt_supported  = None   # None = untested

        # Cleanup thread
        self._cleanup_thread    = None
        self._stop_cleanup      = False

    # ── Initialisation ─────────────────────────────────────────────────────

    def init_app(self, app):
        """Initialise with Flask app context."""
        self.app = app
        self._secret_key = app.config.get('SECRET_KEY', secrets.token_hex(32))

        try:
            from .config import get_setting
            self._image             = get_setting('webshell_image',        'ctf-webshell:latest')
            self._network_name      = get_setting('webshell_challenge_net', 'challenge_net')
            self._isolated_network  = get_setting('webshell_isolated_net', 'webshell_isolated_net')
            self._max_idle_minutes  = int(get_setting('webshell_idle_timeout', 60))
            self._memory_limit      = get_setting('webshell_memory',       '256m')
            self._cpu_limit         = float(get_setting('webshell_cpu',    0.5))
            self._pids_limit        = int(get_setting('webshell_pids',     100))
            self._challenge_files_volume = get_setting('webshell_challenge_files_volume', 'challenge_files')
            self._docker_host       = get_setting('webshell_docker_host',  None)
            self._tls_ca_cert       = get_setting('webshell_tls_ca_cert',  None)
            self._tls_client_cert   = get_setting('webshell_tls_client_cert', None)
            self._tls_client_key    = get_setting('webshell_tls_client_key',  None)
        except Exception:
            self._docker_host     = app.config.get('WEBSHELL_DOCKER_HOST')
            self._tls_ca_cert     = app.config.get('WEBSHELL_TLS_CA_CERT')
            self._tls_client_cert = app.config.get('WEBSHELL_TLS_CLIENT_CERT')
            self._tls_client_key  = app.config.get('WEBSHELL_TLS_CLIENT_KEY')

        try:
            self.client = self._build_docker_client()
            self.client.ping()
            mode = f'remote ({self._docker_host})' if self._docker_host else 'local (unix socket)'
            print(f'[ContainerManager] Connected to Docker — {mode}')

            self._probe_secopt()
            self._ensure_networks()
            self._reconcile_containers()    # ← NEW: recover state after restart

            if self._cleanup_thread is None or not self._cleanup_thread.is_alive():
                self._start_cleanup_thread()

        except Exception as e:
            print(f'[ContainerManager] Warning: could not connect to Docker: {e}')
            self.client = None

    def _probe_secopt(self):
        """
        Check once whether no-new-privileges is supported.
        Old code ran a hello-world container for this — replaced with a
        cheap info() call that inspects the security options in daemon info.
        """
        try:
            info = self.client.info()
            sec = info.get('SecurityOptions', [])
            self._secopt_supported = any('no-new-privileges' in s for s in sec)
        except Exception:
            self._secopt_supported = False
        flag = 'supported' if self._secopt_supported else 'not available'
        print(f'[ContainerManager] no-new-privileges: {flag}')

    def _build_docker_client(self):
        if not self._docker_host:
            return docker.from_env(timeout=None)

        tls_config = None
        has_tls = any([self._tls_ca_cert, self._tls_client_cert, self._tls_client_key])

        if has_tls:
            ca_path   = self._cert_to_file(self._tls_ca_cert,     'ca.pem')
            cert_path = self._cert_to_file(self._tls_client_cert, 'client-cert.pem')
            key_path  = self._cert_to_file(self._tls_client_key,  'client-key.pem')
            tls_config = docker.tls.TLSConfig(
                client_cert=(cert_path, key_path),
                ca_cert=ca_path,
                verify=True,
            )
            print('[ContainerManager] TLS enabled for remote Docker connection')
        else:
            print('[ContainerManager] WARNING: remote Docker host configured WITHOUT TLS — insecure!')

        return docker.DockerClient(
            base_url=self._docker_host,
            tls=tls_config,
            timeout=None,
        )

    @staticmethod
    def _cert_to_file(cert_value, filename):
        if not cert_value:
            return None
        if os.path.exists(cert_value):
            return cert_value
        tmp = tempfile.NamedTemporaryFile(mode='w', suffix=f'_{filename}', delete=False)
        tmp.write(cert_value)
        tmp.flush()
        tmp.close()
        return tmp.name

    def reconnect(self):
        """Re-read settings and reconnect to Docker daemon."""
        try:
            if self.app:
                self._secopt_supported = None
                self.init_app(self.app)
            return True
        except Exception as e:
            print(f'[ContainerManager] Reconnect failed: {e}')
            return False

    # ── State reconciliation ───────────────────────────────────────────────

    def _reconcile_containers(self):
        """
        Scan the Docker host for containers labelled ctf.webshell=true and
        rebuild the in-memory tracking dict from them.  Only containers that
        are actually running are reconciled — exited/created/dead containers
        are removed so they don't block future shell_start attempts.
        """
        if not self.client:
            return
        try:
            # Only list running containers — avoids tracking dead/exited ghosts
            containers = self.client.containers.list(
                filters={'label': 'ctf.webshell=true', 'status': 'running'}
            )
            # Also collect non-running labelled containers so we can remove them
            all_labelled = self.client.containers.list(
                all=True,
                filters={'label': 'ctf.webshell=true'}
            )
            running_ids = {c.id for c in containers}
            for c in all_labelled:
                if c.id not in running_ids:
                    try:
                        c.remove(force=True)
                        print(f'[ContainerManager] Removed dead webshell container {c.name} ({c.status})')
                    except Exception:
                        pass

            recovered = 0
            with self._containers_lock:
                for c in containers:
                    labels = c.labels or {}
                    team_id_str = labels.get('ctf.team_id')
                    if not team_id_str:
                        continue
                    try:
                        team_id = int(team_id_str)
                    except ValueError:
                        continue
                    if team_id in self._containers:
                        continue
                    created_str = labels.get('ctf.created_at')
                    try:
                        created_at = datetime.fromisoformat(created_str) if created_str else datetime.utcnow()
                    except ValueError:
                        created_at = datetime.utcnow()
                    self._containers[team_id] = {
                        'container_id': c.id,
                        'name':         c.name,
                        'team_id':      team_id,
                        'created_at':   created_at,
                        'last_access':  datetime.utcnow(),
                        'team_user':    self._owner_username(team_id),
                        'team_password': self._generate_team_password(team_id),
                        'status':       'running',
                    }
                    recovered += 1
            if recovered:
                print(f'[ContainerManager] Reconciled {recovered} running container(s) from Docker host')
        except Exception as e:
            print(f'[ContainerManager] Reconciliation error (non-fatal): {e}')

    # ── Network setup ──────────────────────────────────────────────────────

    def _ensure_networks(self):
        if not self.client:
            return
        for name, internal, desc in [
            (self._network_name,     False, 'challenge network'),
            (self._isolated_network, True,  'isolated webshell network'),
        ]:
            try:
                self.client.networks.get(name)
                print(f'[ContainerManager] Using {desc}: {name}')
            except docker.errors.NotFound:
                print(f'[ContainerManager] Creating {desc}: {name}')
                self.client.networks.create(
                    name=name, driver='bridge', internal=internal,
                    labels={'ctf.managed': 'true', 'ctf.webshell': 'true'},
                )

    # ── Cleanup thread ─────────────────────────────────────────────────────

    def _start_cleanup_thread(self):
        self._stop_cleanup = False
        self._cleanup_thread = Thread(target=self._cleanup_loop, daemon=True)
        self._cleanup_thread.start()
        print('[ContainerManager] Cleanup thread started')

    def _cleanup_loop(self):
        while not self._stop_cleanup:
            time.sleep(60)
            try:
                self._cleanup_idle_containers()
            except Exception as e:
                print(f'[ContainerManager] Cleanup loop error: {e}')

    def _cleanup_idle_containers(self):
        if not self.client:
            return
        now = datetime.utcnow()
        to_remove = []
        with self._containers_lock:
            for team_id, info in self._containers.items():
                with self._sessions_lock:
                    session_count = self._sessions.get(team_id, 0)
                if session_count > 0:
                    continue
                last_access = info.get('last_access')
                if last_access:
                    idle_minutes = (now - last_access).total_seconds() / 60
                    if idle_minutes > self._max_idle_minutes:
                        to_remove.append(team_id)
        for team_id in to_remove:
            print(f'[ContainerManager] Evicting idle container for team {team_id}')
            self.stop_container(team_id)

    # ── Per-team creation lock ─────────────────────────────────────────────

    def _get_creation_lock(self, team_id):
        with self._creation_locks_lock:
            if team_id not in self._creation_locks:
                self._creation_locks[team_id] = Lock()
            return self._creation_locks[team_id]

    # ── Container lifecycle ────────────────────────────────────────────────

    def _generate_container_name(self, team_id):
        # Negative IDs are solo users (see get_effective_team_id).
        # Docker container names cannot contain minus signs, so encode them.
        if isinstance(team_id, int) and team_id < 0:
            return f'webshell_user_{abs(team_id)}'
        return f'webshell_team_{team_id}'

    def _generate_team_password(self, team_id):
        h = hashlib.sha256()
        h.update((self._secret_key or 'fallback').encode())
        h.update(str(team_id).encode())
        return h.hexdigest()[:16]

    @staticmethod
    def get_effective_team_id(user, team):
        """
        Return the ID that should key a shell container.
        In teams mode this is team.id.
        In solo mode (teams_only=false) we use user.id prefixed with 'u'
        so it never collides with a team id.
        Returns None if neither user nor team is available.
        """
        if team:
            return team.id
        if user:
            # Negative user ids act as a solo-user namespace
            return -(user.id)
        return None

    def get_or_create_container(self, team_id, team_name=''):
        """
        Get existing container or create a new one.
        Uses a per-team lock to prevent duplicate containers when two
        WebSocket connections race on the very first shell_start for a team.
        """
        if not self.client:
            raise RuntimeError('Docker not available — check connection settings in Admin → WebShell → Settings')

        creation_lock = self._get_creation_lock(team_id)
        with creation_lock:
            container_name = self._generate_container_name(team_id)

            # Check in-memory dict first
            with self._containers_lock:
                existing = self._containers.get(team_id)

            if existing:
                try:
                    container = self.client.containers.get(existing['container_id'])
                    if container.status != 'running':
                        container.start()
                        container.reload()
                    if container.status != 'running':
                        raise docker.errors.APIError('Container failed to reach running state')
                    with self._containers_lock:
                        self._containers[team_id]['last_access'] = datetime.utcnow()
                        self._containers[team_id]['status'] = container.status
                    print(f'[ContainerManager] Reusing container for team {team_id}')
                    return self._get_container_info(team_id, container)
                except (docker.errors.NotFound, docker.errors.APIError) as e:
                    print(f'[ContainerManager] Tracked container unusable for team {team_id} ({e}), recreating')
                    # Force-remove the dead container so the name is free for recreation
                    try:
                        container = self.client.containers.get(existing['container_id'])
                        container.remove(force=True)
                    except Exception:
                        pass
                    with self._containers_lock:
                        self._containers.pop(team_id, None)

            # Also check Docker host directly (handles post-restart scenario
            # where reconcile missed a container)
            try:
                container = self.client.containers.get(container_name)
                if container.status != 'running':
                    container.start()
                    container.reload()
                if container.status != 'running':
                    raise docker.errors.APIError('Container failed to reach running state')
                with self._containers_lock:
                    self._containers[team_id] = {
                        'container_id': container.id,
                        'name':         container.name,
                        'team_id':      team_id,
                        'created_at':   datetime.utcnow(),
                        'last_access':  datetime.utcnow(),
                        'team_user':    self._owner_username(team_id),
                        'team_password': self._generate_team_password(team_id),
                        'status':       'running',
                    }
                print(f'[ContainerManager] Adopted existing container {container_name}')
                return self._get_container_info(team_id, container)
            except docker.errors.NotFound:
                pass
            except docker.errors.APIError as e:
                print(f'[ContainerManager] Found container {container_name} but it is unusable ({e}), removing and recreating')
                try:
                    container = self.client.containers.get(container_name)
                    container.remove(force=True)
                except Exception:
                    pass

            return self._create_container(team_id, team_name, container_name)

    def _create_container(self, team_id, team_name, container_name):
        team_password = self._generate_team_password(team_id)
        username = self._owner_username(team_id)
        cpu_quota = int(self._cpu_limit * 100000)
        mem_bytes = self._parse_memory(self._memory_limit)

        security_opts = ['no-new-privileges:true'] if self._secopt_supported else []

        # Build optional volume mounts.
        # challenge_files volume → /challenges read-only.
        # If the volume name is empty the mount is skipped so deployments
        # without static challenge files still work without errors.
        volume_mounts = {}
        if self._challenge_files_volume:
            volume_mounts[self._challenge_files_volume] = {
                'bind': '/challenges',
                'mode': 'ro',
            }

        # Do the slow Docker API call WITHOUT holding containers_lock
        try:
            container = self.client.containers.run(
                self._image,
                name=container_name,
                detach=True,
                stdin_open=True,
                tty=True,
                environment={
                    'TEAM_ID':       str(team_id),
                    'TEAM_NAME':     team_name,
                    'TEAM_USER':     username,
                    'TEAM_PASSWORD': team_password,
                    'TEAM_UID':      str(1000 + abs(team_id)),
                },
                network=self._isolated_network,
                volumes=volume_mounts,
                mem_limit=mem_bytes,
                memswap_limit=mem_bytes,
                cpu_quota=cpu_quota,
                cpu_period=100000,
                pids_limit=self._pids_limit,
                security_opt=security_opts,
                cap_drop=['ALL'],
                cap_add=['CHOWN', 'SETGID', 'SETUID'],
                labels={
                    'ctf.webshell':       'true',
                    'ctf.team_id':        str(team_id),
                    'ctf.container_type': 'webshell',
                    'ctf.created_at':     datetime.utcnow().isoformat(),
                },
                restart_policy={'Name': 'unless-stopped'},
            )
        except docker.errors.APIError as e:
            if 'Conflict' in str(e) or 'already in use' in str(e):
                # Race: another thread created it between our check and now
                try:
                    container = self.client.containers.get(container_name)
                except docker.errors.NotFound:
                    raise
            else:
                raise

        # Connect to challenge network (secondary interface)
        try:
            challenge_net = self.client.networks.get(self._network_name)
            challenge_net.connect(container)
        except Exception as e:
            print(f'[ContainerManager] Warning: could not connect to challenge net: {e}')

        self._setup_team_user(container, team_id, team_password)

        container_info = {
            'container_id':  container.id,
            'name':          container_name,
            'team_id':       team_id,
            'created_at':    datetime.utcnow(),
            'last_access':   datetime.utcnow(),
            'team_user':     username,
            'team_password': team_password,
            'status':        'running',
        }

        # Only lock for the dict update — the slow work is already done
        with self._containers_lock:
            self._containers[team_id] = container_info

        print(f'[ContainerManager] Created container {container_name} for team {team_id}')
        return self._get_container_info(team_id, container)

    @staticmethod
    def _parse_memory(mem_str):
        mem_str = str(mem_str).strip().lower()
        if mem_str.endswith('g'): return int(float(mem_str[:-1]) * 1024 ** 3)
        if mem_str.endswith('m'): return int(float(mem_str[:-1]) * 1024 ** 2)
        if mem_str.endswith('k'): return int(float(mem_str[:-1]) * 1024)
        return int(mem_str)

    def _owner_username(self, team_id):
        """Return the Linux username for a given owner ID (team or solo user)."""
        if isinstance(team_id, int) and team_id < 0:
            return f'user{abs(team_id)}'
        return f'team{team_id}'

    def _setup_team_user(self, container, team_id, password):
        """
        Create a Linux user inside the container for this team/solo-user.
        useradd -m copies /etc/skel into the new home directory, which
        already contains .bashrc (sources /etc/profile.d/ctf_env.sh) and
        .gdbinit — so no manual file writing is needed here.
        """
        try:
            username = self._owner_username(team_id)
            uid = 1000 + abs(team_id)
            container.exec_run(
                f'useradd -m -s /bin/bash -u {uid} {username}',
                user='root',
            )
            container.exec_run(
                f"bash -c 'echo \"{username}:{password}\" | chpasswd'",
                user='root',
            )
            container.exec_run(
                f'usermod -aG challenge {username}',
                user='root',
            )
            # Ensure /challenges is world-readable regardless of what the
            # Docker volume mount set as the ownership.  The mount is read-only
            # so we can only change the mode, not the owner.
            container.exec_run(
                'chmod o+rx /challenges',
                user='root',
            )
        except Exception as e:
            print(f'[ContainerManager] Error setting up user: {e}')

    def _get_container_info(self, team_id, container):
        info = self._containers.get(team_id, {})
        return {
            'container_id':  container.id,
            'name':          container.name,
            'team_id':       team_id,
            'team_user':     info.get('team_user', self._owner_username(team_id)),
            'team_password': info.get('team_password', ''),
            'status':        container.status,
            'created':       info['created_at'].isoformat() if info.get('created_at') else None,
        }

    # ── Public helpers ─────────────────────────────────────────────────────

    def get_container(self, team_id):
        with self._containers_lock:
            if team_id not in self._containers:
                return None
            info = self._containers[team_id]
        if not self.client:
            return None
        try:
            container = self.client.containers.get(info['container_id'])
            return self._get_container_info(team_id, container)
        except docker.errors.NotFound:
            with self._containers_lock:
                self._containers.pop(team_id, None)
            return None

    def _stop_container_internal(self, team_id):
        """Stop and remove container. Caller must NOT hold containers_lock.
        Always purges the in-memory entry even if Docker returns an error,
        so ghost entries cannot persist in the admin panel."""
        with self._containers_lock:
            info = self._containers.get(team_id)
        if not info or not self.client:
            return
        try:
            container = self.client.containers.get(info['container_id'])
            container.stop(timeout=5)
            container.remove(force=True)
            print(f'[ContainerManager] Stopped container for owner {team_id}')
        except docker.errors.NotFound:
            pass  # already gone — still purge the dict entry below
        except docker.errors.APIError as e:
            print(f'[ContainerManager] APIError stopping container for owner {team_id}: {e} — forcing removal')
            try:
                container = self.client.containers.get(info['container_id'])
                container.remove(force=True)
            except Exception:
                pass
        except Exception as e:
            print(f'[ContainerManager] Error stopping container for owner {team_id}: {e}')
        finally:
            # Always remove from tracking regardless of Docker outcome
            with self._containers_lock:
                self._containers.pop(team_id, None)

    def stop_container(self, team_id):
        self._stop_container_internal(team_id)

    def session_connected(self, team_id):
        with self._sessions_lock:
            self._sessions[team_id] = self._sessions.get(team_id, 0) + 1

    def session_disconnected(self, team_id):
        with self._sessions_lock:
            if team_id in self._sessions:
                self._sessions[team_id] = max(0, self._sessions[team_id] - 1)
                if self._sessions[team_id] == 0:
                    del self._sessions[team_id]   # clean removal so idle cleanup works correctly

    def get_session_count(self, team_id):
        with self._sessions_lock:
            return self._sessions.get(team_id, 0)

    def execute_command(self, team_id, command, user=None):
        info = self.get_container(team_id)
        if not info or not self.client:
            return None
        try:
            container = self.client.containers.get(info['container_id'])
            result = container.exec_run(command, user=user or info['team_user'])
            return {
                'exit_code': result.exit_code,
                'output':    result.output.decode('utf-8', errors='replace') if result.output else '',
            }
        except Exception as e:
            print(f'[ContainerManager] Error executing command: {e}')
            return None

    def get_all_containers(self):
        with self._containers_lock:
            result = []
            for team_id, info in self._containers.items():
                result.append({
                    'team_id':     team_id,
                    'container_id': info['container_id'][:12],
                    'name':        info['name'],
                    'team_user':   info.get('team_user', ''),
                    'status':      info.get('status', '?'),
                    'created':     info['created_at'].isoformat() if info.get('created_at') else None,
                    'last_access': info['last_access'].isoformat() if info.get('last_access') else None,
                    'sessions':    self.get_session_count(team_id),
                })
            return result

    def get_container_stats(self, team_id):
        """
        Return live CPU/memory stats for a container.
        Used by the admin panel for real-time resource monitoring.
        """
        info = self.get_container(team_id)
        if not info or not self.client:
            return None
        try:
            container = self.client.containers.get(info['container_id'])
            stats = container.stats(stream=False)
            cpu_delta   = stats['cpu_stats']['cpu_usage']['total_usage'] \
                        - stats['precpu_stats']['cpu_usage']['total_usage']
            sys_delta   = stats['cpu_stats']['system_cpu_usage'] \
                        - stats['precpu_stats'].get('system_cpu_usage', 0)
            num_cpus    = stats['cpu_stats'].get('online_cpus') or \
                          len(stats['cpu_stats']['cpu_usage'].get('percpu_usage', [1]))
            cpu_pct     = (cpu_delta / sys_delta * num_cpus * 100.0) if sys_delta else 0.0
            mem_usage   = stats['memory_stats'].get('usage', 0)
            mem_limit   = stats['memory_stats'].get('limit', 1)
            return {
                'cpu_percent': round(cpu_pct, 2),
                'mem_usage':   mem_usage,
                'mem_limit':   mem_limit,
                'mem_percent': round(mem_usage / mem_limit * 100, 2) if mem_limit else 0,
            }
        except Exception as e:
            print(f'[ContainerManager] Stats error for team {team_id}: {e}')
            return None

    def cleanup_all(self):
        with self._containers_lock:
            team_ids = list(self._containers.keys())
        for team_id in team_ids:
            self._stop_container_internal(team_id)
        print(f'[ContainerManager] Cleaned up {len(team_ids)} containers')
        return len(team_ids)

    def get_connection_status(self):
        if not self.client:
            return {'connected': False, 'mode': 'none', 'host': None, 'error': 'No client'}
        try:
            info = self.client.info()
            return {
                'connected':          True,
                'mode':               'remote' if self._docker_host else 'local',
                'host':               self._docker_host or 'unix:///var/run/docker.sock',
                'docker_version':     info.get('ServerVersion', '?'),
                'containers_running': info.get('ContainersRunning', 0),
            }
        except Exception as e:
            return {'connected': False, 'mode': 'error', 'error': str(e)}


# Global singleton
container_manager = ContainerManager()