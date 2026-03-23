"""
WebSocket Handler for Interactive Shell

Provides WebSocket-based TTY access to Docker containers.
Uses docker-py exec with socket for bidirectional communication.
"""

import base64
import select
import threading
from flask import request
from flask_socketio import SocketIO, emit, disconnect, Namespace
from .config import teams_only

# Module-level SocketIO instance — created with no app binding.
# init_app(app) is called from load() in __init__.py.
socketio = SocketIO()

# Active exec sessions: sid -> exec_info dict
_exec_sessions: dict = {}
_exec_lock = threading.Lock()

# Namespace all webshell traffic lives on — keeps it off CTFd's default '/'
SHELL_NS = '/shell'


def setup_websocket(app):
    """
    Attach SocketIO to the already-running CTFd app without replacing the
    WSGI handler.  Called once from __init__.load().
    """
    socketio.init_app(
        app,
        cors_allowed_origins='*',
        async_mode='eventlet',
        ping_timeout=120,
        ping_interval=30,
        # Allow Socket.IO to share the server with regular HTTP — do NOT
        # set socketio.run() or replace app.wsgi_app here.
        logger=False,
        engineio_logger=False,
    )

    # Register all handlers on the /shell namespace
    socketio.on_event('connect',      _handle_connect,      namespace=SHELL_NS)
    socketio.on_event('disconnect',   _handle_disconnect,   namespace=SHELL_NS)
    socketio.on_event('shell_start',  _handle_shell_start,  namespace=SHELL_NS)
    socketio.on_event('shell_input',  _handle_shell_input,  namespace=SHELL_NS)
    socketio.on_event('shell_resize', _handle_shell_resize, namespace=SHELL_NS)

    print(f'[WebSocket] SocketIO initialised on namespace {SHELL_NS}')
    return socketio


# ── Helpers ────────────────────────────────────────────────────────────────

def _emit(event, data, sid=None):
    """Emit on the /shell namespace, optionally to a specific sid."""
    if sid:
        socketio.emit(event, data, room=sid, namespace=SHELL_NS)
    else:
        emit(event, data, namespace=SHELL_NS)


def _resolve_identity(user, team):
    """
    Determines the identity used for container ownership.
    Returns (owner_id, owner_name, mode)

    owner_id is always an int:
      - team mode  → team.id  (positive)
      - solo mode  → -(user.id) (negative, never collides with a team id)
    """

    if teams_only():
        if not team:
            return None, None, 'team_required'
        return team.id, team.name, 'team'

    # Individual mode — prefer team if the user has one
    if team:
        return team.id, team.name, 'team'

    return -(user.id), user.name, 'user'


# ── Event handlers ─────────────────────────────────────────────────────────

def _handle_connect():
    from CTFd.utils.user import get_current_user, get_current_team

    user = get_current_user()
    team = get_current_team()

    if not user:
        disconnect()
        return False

    owner_id, owner_name, mode = _resolve_identity(user, team)

    if mode == 'team_required':
        _emit('error', {
            'type': 'team_required',
            'message': 'You must join or create a team to use the shell'
        })
        disconnect()
        return False

    print(f'[WebSocket] Connect: user={user.id} owner={owner_id} sid={request.sid}')

    _emit('connected', {
        'owner_id': owner_id,
        'owner_name': owner_name,
        'mode': mode
    })


def _handle_disconnect():
    from .container_manager import container_manager
    sid = request.sid

    # Socket.IO 4.x passes the disconnect reason as the first positional
    # argument.  Flask-SocketIO surfaces it via the message parameter on
    # the raw event, but we read it from the environ to be safe.
    reason = 'unknown'
    try:
        reason = request.event.get('args', ['unknown'])[0] if hasattr(request, 'event') else 'unknown'
    except Exception:
        pass

    with _exec_lock:
        session = _exec_sessions.pop(sid, None)

    # If session is None, _read_loop already cleaned this up — do nothing.
    if not session:
        print(f'[WebSocket] Disconnect ({reason}): sid={sid} (already cleaned up by reader)')
        return

    owner_id = session.get('owner_id')

    # Map the Engine.IO reason string to a human-readable terminal message.
    # These are the reason values Socket.IO 4.x / Engine.IO 6.x produces:
    #   "ping timeout"          — server never got a pong within ping_timeout
    #   "transport close"       — TCP connection closed (nginx timeout, network drop)
    #   "transport error"       — low-level transport error
    #   "io server disconnect"  — server called socket.disconnect() explicitly
    #   "io client disconnect"  — client called socket.disconnect() (tab close, reconnect btn)
    reason_messages = {
        'ping timeout':         ('Session timed out',    '\r\n\x1b[33m[Session timed out — no ping response]\x1b[0m\r\n'),
        'transport close':      ('Connection closed',    '\r\n\x1b[33m[Connection closed by network or proxy]\x1b[0m\r\n'),
        'transport error':      ('Connection error',     '\r\n\x1b[31m[Transport error — connection lost]\x1b[0m\r\n'),
        'io server disconnect': ('Server disconnected',  '\r\n\x1b[33m[Disconnected by server]\x1b[0m\r\n'),
        'io client disconnect': (None, None),   # voluntary — no message needed
    }
    display_title, terminal_msg = reason_messages.get(reason, ('Disconnected', f'\r\n\x1b[33m[Disconnected: {reason}]\x1b[0m\r\n'))

    # Emit shell_closed so the terminal writes the reason before the overlay
    # appears. Use socketio.emit (not emit()) since we're outside a request ctx.
    if display_title and terminal_msg:
        try:
            socketio.emit(
                'shell_closed',
                {'message': display_title, 'reason': reason, 'terminal': terminal_msg},
                room=sid,
                namespace=SHELL_NS,
            )
        except Exception:
            pass

    # Clean up the bash process
    try:
        client = container_manager.client
        if client:
            pid = session.get('exec_pid', 0)
            if not pid:
                try:
                    exec_info = client.api.exec_inspect(session['exec_id'])
                    pid = exec_info.get('Pid', 0)
                except Exception:
                    pass
            if pid:
                container = client.containers.get(session['container_id'])
                container.exec_run(f'kill -9 {pid}', user='root', detach=True)
                print(f'[WebSocket] Killed bash pid={pid} on disconnect ({reason}) sid={sid}')
    except Exception as e:
        print(f'[WebSocket] exec cleanup error: {e}')

    try:
        session['socket'].close()
    except Exception:
        pass

    if owner_id is not None:
        container_manager.session_disconnected(owner_id)
    print(f'[WebSocket] Disconnect ({reason}): owner={owner_id} sid={sid}')


def _handle_shell_start(data):
    from CTFd.utils.user import get_current_user, get_current_team
    from .container_manager import container_manager

    user = get_current_user()
    team = get_current_team()

    if not user:
        _emit('error', {'message': 'Authentication required'})
        return

    owner_id, owner_name, mode = _resolve_identity(user, team)

    if mode == 'team_required':
        _emit('error', {'message': 'Team required'})
        return

    if owner_id is None:
        _emit('error', {'message': 'Could not resolve identity'})
        return

    sid = request.sid

    try:
        # Enforce max concurrent sessions per owner
        from .config import get_setting
        max_sessions = int(get_setting('webshell_max_sessions', 5))
        current_sessions = container_manager.get_session_count(owner_id)
        if current_sessions >= max_sessions:
            _emit('error', {
                'message': f'Session limit reached ({current_sessions}/{max_sessions}). '
                           f'Close an existing terminal tab and reconnect.'
            })
            return

        container_info = container_manager.get_or_create_container(
            team_id=owner_id,
            team_name=owner_name,
        )
        if not container_info:
            _emit('error', {'message': 'Failed to create container'})
            return

        container_manager.session_connected(owner_id)

        client    = container_manager.client
        container = client.containers.get(container_info['container_id'])

        exec_cmd = container.client.api.exec_create(
            container.id,
            ['/bin/bash', '-l'],
            user=container_info['team_user'],
            stdin=True, stdout=True, stderr=True, tty=True,
            environment={
                'TERM':    'xterm-256color',
                'LANG':    'en_US.UTF-8',
                'LC_ALL':  'en_US.UTF-8',
                'COLUMNS': str(data.get('cols', 80)),
                'LINES':   str(data.get('rows', 24)),
            },
        )

        exec_id   = exec_cmd['Id']
        exec_sock = container.client.api.exec_start(
            exec_id, socket=True, tty=True,
        )

        # Strip any inherited timeout from the exec socket.
        # docker.from_env() defaults to a 60-second timeout which gets
        # inherited by every socket the client creates, including this one.
        # A timeout on the exec socket means recv() raises socket.timeout
        # after 60 idle seconds, killing the shell session.  None = block
        # indefinitely; the select-based read loop in _read_loop handles
        # keepalives and clean shutdown without needing a recv deadline.
        try:
            exec_sock._sock.settimeout(None)
        except Exception as e:
            print(f'[WebSocket] Could not clear exec socket timeout: {e}')

        # Capture the PID immediately after exec_start while it's guaranteed
        # to be running. exec_inspect returns Pid=0 once the process exits,
        # so we must store it now rather than looking it up later in cleanup.
        exec_pid = 0
        try:
            exec_info = container.client.api.exec_inspect(exec_id)
            exec_pid  = exec_info.get('Pid', 0)
        except Exception as e:
            print(f'[WebSocket] Could not get exec PID for sid={sid}: {e}')

        with _exec_lock:
            _exec_sessions[sid] = {
                'owner_id':     owner_id,
                'container_id': container_info['container_id'],
                'exec_id':      exec_id,
                'exec_pid':     exec_pid,        # stored at creation, reliable in cleanup
                'socket':       exec_sock,
                'user':         container_info['team_user'],
            }

        # Background reader thread — forwards container output to the browser
        threading.Thread(
            target=_read_loop,
            args=(sid, exec_sock),
            daemon=True,
        ).start()

        _emit('shell_ready', {
            'owner_id':     owner_id,
            'user':         container_info['team_user'],
            'container_id': container_info['container_id'][:12],
            'message':      f'Connected as {container_info["team_user"]}',
        })
        print(f'[WebSocket] Shell started: owner={owner_id} sid={sid}')

    except Exception as e:
        print(f'[WebSocket] shell_start error: {e}')
        _emit('error', {'message': f'Failed to start shell: {e}'})


def _handle_shell_input(data):
    sid = request.sid
    with _exec_lock:
        session = _exec_sessions.get(sid)

    if not session:
        _emit('error', {'message': 'No active shell session'})
        return

    try:
        raw = data.get('data', '') if isinstance(data, dict) else data
        payload = raw.encode('utf-8') if isinstance(raw, str) else raw
        session['socket']._sock.send(payload)
    except Exception as e:
        print(f'[WebSocket] input error: {e}')
        _emit('error', {'message': 'Connection error'})


def _handle_shell_resize(data):
    sid = request.sid
    with _exec_lock:
        session = _exec_sessions.get(sid)

    if not session:
        return

    try:
        from .container_manager import container_manager
        container_manager.client.api.exec_resize(
            session['exec_id'],
            height=data.get('rows', 24),
            width=data.get('cols', 80),
        )
    except Exception as e:
        print(f'[WebSocket] resize error: {e}')


# ── Background reader ──────────────────────────────────────────────────────

def _read_loop(sid: str, sock):
    """
    Runs in a daemon thread.  Reads raw bytes from the Docker exec socket
    and forwards them base64-encoded to the browser via Socket.IO.

    Tracks why the loop exited so it can emit a descriptive shell_closed
    event — the same format _handle_disconnect uses — before cleanup runs.
    This means the terminal always shows a coloured reason line and the
    overlay always has a human-readable title, regardless of how the
    session ended.
    """
    from .container_manager import container_manager

    # Exit reason tracked inside the loop; set before breaking so the
    # finally block can emit the right message.
    # (title, terminal_escape_sequence)
    exit_reason = ('Shell session ended', '\r\n\x1b[33m[Shell session ended]\x1b[0m\r\n')

    # How often (seconds) to send a keepalive through the PTY when idle.
    # Docker's exec session has a server-side idle timeout (~60s on most
    # installations). Sending an invisible null byte every 30 seconds keeps
    # the exec socket alive without producing any visible output in the
    # terminal (\x00 is ignored by the terminal emulator).
    KEEPALIVE_INTERVAL = 30

    # Optional hard limit on session duration (Admin → WebShell → Settings:
    # webshell_max_session_minutes).  0 = no limit.
    # When the deadline is reached the session is closed gracefully and the
    # user is prompted to reconnect.  The container is NOT stopped.
    import time as _time
    _max_mins = 0
    try:
        from flask import current_app
        from .config import get_setting as _get_setting
        _app = current_app._get_current_object()
        with _app.app_context():
            _max_mins = int(_get_setting('webshell_max_session_minutes', '0') or '0')
    except Exception:
        _max_mins = 0
    session_deadline = (_time.monotonic() + _max_mins * 60) if _max_mins > 0 else None

    try:
        raw_sock = sock._sock
        raw_sock.setblocking(False)

        while True:
            try:
                # Poll with a timeout so we can send keepalives when idle.
                # select() returns the socket in readable[] when data arrives
                # or when the remote end closes the connection.
                readable, _, exceptional = select.select(
                    [raw_sock], [], [raw_sock], KEEPALIVE_INTERVAL
                )

                if exceptional:
                    exit_reason = (
                        'Connection error',
                        '\r\n\x1b[31m[Connection error on exec socket]\x1b[0m\r\n',
                    )
                    break

                if not readable:
                    # Timeout — no data for KEEPALIVE_INTERVAL seconds.

                    # Check max session duration before sending keepalive.
                    if session_deadline and _time.monotonic() >= session_deadline:
                        exit_reason = (
                            'Session time limit reached',
                            f'\r\n\x1b[33m[Session limit reached ({_max_mins} min) — reconnect to continue]\x1b[0m\r\n',
                        )
                        break

                    # Send a null byte through the PTY to reset Docker's
                    # exec session idle timer.  \x00 is invisible to the
                    # terminal and produces no output.
                    try:
                        raw_sock.send(b'\x00')
                    except Exception:
                        # Socket is dead — exit cleanly
                        exit_reason = (
                            'Connection closed',
                            '\r\n\x1b[33m[Connection closed — click Reconnect to resume]\x1b[0m\r\n',
                        )
                        break
                    continue

                # Data is available — read it
                try:
                    chunk = raw_sock.recv(4096)
                except BlockingIOError:
                    continue

                if not chunk:
                    # Empty read = bash exited cleanly (user typed exit/logout)
                    exit_reason = (
                        'Shell exited',
                        '\r\n\x1b[32m[Shell process exited — click Reconnect for a new shell]\x1b[0m\r\n',
                    )
                    break

                encoded = base64.b64encode(chunk).decode('utf-8')
                socketio.emit('shell_output', {'data': encoded},
                              room=sid, namespace=SHELL_NS)

            except Exception as e:
                err_str = str(e).lower()
                if 'timed out' in err_str or 'timeout' in err_str:
                    exit_reason = (
                        'Connection timed out',
                        '\r\n\x1b[33m[Connection timed out — click Reconnect to resume]\x1b[0m\r\n',
                    )
                elif 'connection reset' in err_str or 'broken pipe' in err_str or 'econnreset' in err_str:
                    exit_reason = (
                        'Connection reset',
                        '\r\n\x1b[33m[Connection reset by network — click Reconnect to resume]\x1b[0m\r\n',
                    )
                elif 'closed' in err_str or 'eof' in err_str:
                    exit_reason = (
                        'Connection closed',
                        '\r\n\x1b[33m[Connection closed — click Reconnect to resume]\x1b[0m\r\n',
                    )
                else:
                    exit_reason = (
                        'Connection error',
                        f'\r\n\x1b[31m[Connection error: {e}]\x1b[0m\r\n',
                    )
                print(f'[WebSocket] read error sid={sid}: {e}')
                break
    finally:
        title, terminal_msg = exit_reason

        # Emit shell_closed BEFORE cleanup so the terminal writes the reason
        # line and the overlay appears while the connection is still technically
        # open.  Use socketio.emit (not emit()) — we're in a daemon thread,
        # not a Socket.IO event handler, so there is no implicit context.
        try:
            socketio.emit(
                'shell_closed',
                {'message': title, 'terminal': terminal_msg},
                room=sid,
                namespace=SHELL_NS,
            )
        except Exception:
            pass

        # Pop the session entry — get it before removing so we can clean up
        with _exec_lock:
            session = _exec_sessions.pop(sid, None)

        if session:
            owner_id = session.get('owner_id')

            # Kill the orphaned bash process.
            try:
                client = container_manager.client
                if client:
                    pid = session.get('exec_pid', 0)

                    if not pid:
                        try:
                            info = client.api.exec_inspect(session['exec_id'])
                            pid  = info.get('Pid', 0)
                        except Exception:
                            pass

                    if pid:
                        try:
                            container = client.containers.get(session['container_id'])
                            container.exec_run(
                                f'kill -9 {pid}',
                                user='root', detach=True,
                            )
                            print(f'[WebSocket] Killed bash pid={pid} for sid={sid}')
                        except Exception as e:
                            print(f'[WebSocket] kill -9 {pid} failed: {e}')
                    else:
                        try:
                            container = client.containers.get(session['container_id'])
                            username  = session.get('user', '')
                            if username:
                                container.exec_run(
                                    f'pkill -9 -u {username} -x bash',
                                    user='root', detach=True,
                                )
                                print(f'[WebSocket] pkill bash for user={username} sid={sid}')
                        except Exception as e:
                            print(f'[WebSocket] pkill fallback failed: {e}')
            except Exception as e:
                print(f'[WebSocket] exec cleanup error in reader sid={sid}: {e}')

            # Close the docker exec socket
            try:
                sock.close()
            except Exception:
                pass

            # Always decrement the session counter
            if owner_id is not None:
                container_manager.session_disconnected(owner_id)

        print(f'[WebSocket] reader ended sid={sid} reason="{title}"')


# ── Info helpers (used by api.py) ──────────────────────────────────────────

def get_active_sessions() -> int:
    with _exec_lock:
        return len(_exec_sessions)


def get_session_info() -> list:
    with _exec_lock:
        return [
            {
                'sid':          sid[:8] + '…',
                'owner_id':     s.get('owner_id'),
                'user':         s['user'],
                'container_id': s['container_id'][:12],
            }
            for sid, s in _exec_sessions.items()
        ]