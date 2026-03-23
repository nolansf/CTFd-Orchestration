"""
WebShell Plugin - Persistent Configuration
"""
from CTFd.utils import get_config, set_config

DEFAULTS = {
    'webshell_image':                  'ctf-webshell:latest',
    'webshell_memory':                 '256m',
    'webshell_cpu':                    '0.5',
    'webshell_pids':                   '100',
    'webshell_idle_timeout':           '60',
    'webshell_max_sessions':           '5',
    'webshell_challenge_net':          'challenge_net',
    'webshell_isolated_net':           'webshell_isolated_net',
    'webshell_enabled':                'true',
    # When false, solo users (no team) are also allowed a shell
    'webshell_teams_only':             'true',
    # Maximum duration of a single shell session in minutes.
    # 0 = no limit (session lasts until the browser tab is closed).
    'webshell_max_session_minutes': '0',
    # Name of the Docker volume holding static challenge files.
    # Mounted read-only at /challenges inside every webshell container.
    # Set to empty string to disable the mount (no challenge files).
    'webshell_challenge_files_volume': 'challenge_files',
    # Remote Docker host (empty = use local socket)
    'webshell_docker_host':            '',
    'webshell_tls_ca_cert':            '',
    'webshell_tls_client_cert':        '',
    'webshell_tls_client_key':         '',
}

def get_all_settings():
    result = {}
    for key, default in DEFAULTS.items():
        val = get_config(key)
        result[key] = val if val is not None else default
    return result

def save_settings(data: dict):
    saved = {}
    for key in DEFAULTS:
        if key in data:
            set_config(key, data[key])
            saved[key] = data[key]
    return saved

def init_defaults():
    for key, default in DEFAULTS.items():
        if get_config(key) is None:
            set_config(key, default)

def get_setting(key, fallback=None):
    val = get_config(key)
    if val is not None:
        return val if val != '' else fallback
    return DEFAULTS.get(key, fallback)

def is_enabled():
    """Returns True if the webshell feature is enabled."""
    return get_setting('webshell_enabled', 'true') == 'true'

def teams_only():
    """Returns True if a team is required to use the shell."""
    return get_setting('webshell_teams_only', 'true') == 'true'