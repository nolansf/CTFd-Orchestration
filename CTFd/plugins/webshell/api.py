"""
WebShell API Layer

Provides RESTful endpoints for:
- Container status and management
- Shell session information
- Administrative operations
"""

from flask import request, render_template, abort
from flask_restx import Namespace, Resource, fields
from CTFd.utils.decorators import admins_only, authed_only
from CTFd.utils.user import is_admin, get_current_team, get_current_user

from .container_manager import container_manager
from .config import teams_only
from .websocket import get_active_sessions, get_session_info

# Create namespace
webshell_namespace = Namespace('webshell', description='WebShell Operations')


def _resolve_owner():
    """
    Return (owner_id, owner_name, error_response) for the current request.
    owner_id is team.id in teams mode or -(user.id) in solo/admin mode.
    Returns (None, None, (dict, status_code)) on failure.

    Admins always get solo-user resolution (-(user.id)) so they can test
    the shell without needing a team, regardless of the teams_only setting.
    """
    user = get_current_user()
    team = get_current_team()

    if not user:
        return None, None, ({'success': False, 'message': 'Authentication required'}, 401)

    # Admins bypass team requirements entirely
    if is_admin():
        if team:
            return team.id, team.name, None
        return -(user.id), user.name, None

    if teams_only():
        if not team:
            return None, None, ({'success': False, 'message': 'You must be in a team to use the shell'}, 403)
        return team.id, team.name, None

    # Solo mode — prefer team if the user happens to have one
    if team:
        return team.id, team.name, None
    return -(user.id), user.name, None


def _resolve_owner_for_stop():
    """
    Permissive variant used by /stop and /reset.
    Always allows a user to stop/reset their own container regardless of
    team mode — tries team first, then solo user ID.
    This ensures 'Reset Container' always works even if the team setting
    has changed since the container was created.
    """
    user = get_current_user()
    team = get_current_team()

    if not user:
        return None, ({'success': False, 'message': 'Authentication required'}, 401)

    # Return whichever owner_id has a live container, preferring team
    if team:
        if container_manager.get_container(team.id):
            return team.id, None
    solo_id = -(user.id)
    if container_manager.get_container(solo_id):
        return solo_id, None
    # No container found under either identity — fall back to standard resolution
    # so stop() is a clean no-op rather than an error
    if team:
        return team.id, None
    return solo_id, None

# ============================================================================
# API Models
# ============================================================================

container_model = webshell_namespace.model('Container', {
    'team_id': fields.Integer,
    'container_id': fields.String,
    'name': fields.String,
    'status': fields.String,
    'team_user': fields.String,
    'created': fields.DateTime,
})

session_model = webshell_namespace.model('Session', {
    'team_id': fields.Integer,
    'sessions': fields.Integer,
    'container': fields.Nested(container_model),
})

# ============================================================================
# User Endpoints
# ============================================================================

@webshell_namespace.route('/')
class WebShellPage(Resource):
    """Serve the webshell interface page"""
    
    @authed_only
    def get(self):
        """Get the webshell HTML interface"""
        # Return the shell page
        return render_template('webshell.html')


@webshell_namespace.route('/status')
class ShellStatus(Resource):
    """Get current user's shell status"""

    @authed_only
    def get(self):
        """Get shell container status for current user/team"""
        owner_id, owner_name, err = _resolve_owner()
        if err:
            return err

        container = container_manager.get_container(owner_id)
        sessions  = container_manager.get_session_count(owner_id)

        if container:
            return {
                'success': True,
                'has_container': True,
                'container': {
                    'id':      container['container_id'][:12],
                    'name':    container['name'],
                    'status':  container['status'],
                    'user':    container['team_user'],
                    'created': container['created'],
                },
                'active_sessions': sessions,
                'message': 'Container ready' if container['status'] == 'running' else 'Container not running',
            }
        else:
            return {
                'success': True,
                'has_container': False,
                'active_sessions': sessions,
                'message': 'No container. Connect via WebSocket to create one.',
            }


@webshell_namespace.route('/start')
class StartShell(Resource):
    """Start/prepare shell container for current user/team"""

    @authed_only
    def post(self):
        """Create or ensure container exists for current user/team"""
        owner_id, owner_name, err = _resolve_owner()
        if err:
            return err

        try:
            container_info = container_manager.get_or_create_container(
                team_id=owner_id,
                team_name=owner_name,
            )
            return {
                'success': True,
                'message': 'Container ready',
                'container': {
                    'id':     container_info['container_id'][:12],
                    'name':   container_info['name'],
                    'status': container_info['status'],
                    'user':   container_info['team_user'],
                },
                'websocket_url': '/ws/shell',
            }
        except Exception as e:
            return {'success': False, 'message': f'Failed to start container: {e}'}, 500


@webshell_namespace.route('/stop')
class StopShell(Resource):
    """Stop (and reset) shell container for current user/team"""

    @authed_only
    def post(self):
        """Stop the shell container — always permitted for the container's owner"""
        owner_id, err = _resolve_owner_for_stop()
        if err:
            return err

        try:
            container_manager.stop_container(owner_id)
            return {'success': True, 'message': 'Container stopped'}
        except Exception as e:
            return {'success': False, 'message': str(e)}, 500


@webshell_namespace.route('/exec')
class ExecCommand(Resource):
    """Execute a command in user/team's container"""

    @authed_only
    def post(self):
        """Execute a command in the shell container"""
        owner_id, _, err = _resolve_owner()
        if err:
            return err

        data = request.get_json()
        if not data or 'command' not in data:
            return {'success': False, 'message': 'Command required'}, 400

        command = data['command']

        # Security: whitelist safe commands only
        # This is for simple operations, interactive shell goes through WebSocket
        allowed_prefixes = [
            'ls', 'cat', 'pwd', 'echo', 'head', 'tail', 'less', 'more',
            'file', 'strings', 'grep', 'find', 'cd', 'id', 'whoami',
        ]

        cmd_base = command.split()[0] if command else ''
        if cmd_base not in allowed_prefixes:
            return {
                'success': False,
                'message': 'Command not allowed. Use the interactive shell for this operation.',
            }, 403

        result = container_manager.execute_command(owner_id, command)

        if result:
            return {
                'success':   True,
                'exit_code': result['exit_code'],
                'output':    result['output'],
            }
        return {'success': False, 'message': 'Failed to execute command'}, 500


@webshell_namespace.route('/files')
class ListFiles(Resource):
    """List files in challenges directory"""

    @authed_only
    def get(self):
        """List files available in /challenges"""
        owner_id, _, err = _resolve_owner()
        if err:
            return err

        path = request.args.get('path', '/challenges')

        # Security: ensure path is within allowed directories
        allowed_prefixes = ['/challenges', '/home', '/tmp']
        if not any(path.startswith(p) for p in allowed_prefixes):
            return {'success': False, 'message': 'Access denied'}, 403

        result = container_manager.execute_command(
            owner_id,
            f"ls -la {path} 2>&1 || echo 'Directory not found'",
        )

        if result:
            return {'success': True, 'path': path, 'listing': result['output']}
        return {'success': False, 'message': 'Failed to list files'}, 500


# ============================================================================
# Admin Endpoints
# ============================================================================

@webshell_namespace.route('/admin/containers')
class AdminContainers(Resource):
    """Admin: List all webshell containers"""
    
    @admins_only
    def get(self):
        """Get all webshell containers"""
        containers = container_manager.get_all_containers()
        return {
            'success': True,
            'containers': containers,
            'count': len(containers)
        }


@webshell_namespace.route('/admin/sessions')
class AdminSessions(Resource):
    """Admin: List active WebSocket sessions"""
    
    @admins_only
    def get(self):
        """Get active WebSocket sessions"""
        sessions = get_session_info()
        return {
            'success': True,
            'sessions': sessions,
            'count': len(sessions)
        }


@webshell_namespace.route('/admin/containers/<int:team_id>')
class AdminContainerDetail(Resource):
    """Admin: Manage specific team's container"""
    
    @admins_only
    def get(self, team_id):
        """Get container details for a team"""
        container = container_manager.get_container(team_id)
        sessions = container_manager.get_session_count(team_id)
        
        if not container:
            return {
                'success': False,
                'message': 'Container not found'
            }, 404
        
        return {
            'success': True,
            'container': container,
            'active_sessions': sessions
        }
    
    def delete(self, team_id):
        """Stop a team's container"""
        if not is_admin():
            abort(403)
            abort(403)
        try:
            container_manager.stop_container(team_id)
            return {
                'success': True,
                'message': f'Container for team {team_id} stopped'
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }, 500


@webshell_namespace.route('/admin/cleanup')
class AdminCleanup(Resource):
    """Admin: Cleanup operations"""
    
    def post(self):
        """Stop all webshell containers"""
        if not is_admin():
            abort(403)
            abort(403)
        try:
            count = container_manager.cleanup_all()
            return {
                'success': True,
                'message': f'Cleaned up {count} containers'
            }
        except Exception as e:
            return {
                'success': False,
                'message': str(e)
            }, 500


@webshell_namespace.route('/admin/exec/<int:team_id>')
class AdminExec(Resource):
    """Admin: Execute command in team's container"""
    
    def post(self, team_id):
        """Execute command as root in team's container"""
        if not is_admin():
            abort(403)
            abort(403)
        data = request.get_json()
        if not data or 'command' not in data:
            return {
                'success': False,
                'message': 'Command required'
            }, 400
        
        command = data['command']
        
        result = container_manager.execute_command(team_id, command, user='root')
        
        if result:
            return {
                'success': True,
                'exit_code': result['exit_code'],
                'output': result['output']
            }
        else:
            return {
                'success': False,
                'message': 'Failed to execute command'
            }, 500


# ============================================================================
# Health Check
# ============================================================================

@webshell_namespace.route('/health')
class HealthCheck(Resource):
    """Health check endpoint"""
    
    def get(self):
        """Check webshell system health"""
        try:
            active_sessions = get_active_sessions()
            total_containers = len(container_manager.get_all_containers())
            
            return {
                'success': True,
                'status': 'healthy',
                'active_sessions': active_sessions,
                'total_containers': total_containers,
            }
        except Exception as e:
            return {
                'success': False,
                'status': 'unhealthy',
                'error': str(e)
            }, 503


# ============================================================================
# Settings + Docker-Test Endpoints 
# ============================================================================

from .config import get_all_settings, save_settings as _save_settings

@webshell_namespace.route('/admin/settings')
class AdminSettings(Resource):
    """Admin: Get / update webshell configuration"""

    @admins_only
    def get(self):
        return {'success': True, 'settings': get_all_settings()}

    def post(self):
        if not is_admin():
            abort(403)
        data = request.get_json()
        if not data:
            return {'success': False, 'message': 'No data provided'}, 400

        saved = _save_settings(data)

        # Hot-reload runtime settings into container manager
        from .container_manager import container_manager
        if 'webshell_image'         in saved: container_manager._image             = saved['webshell_image']
        if 'webshell_idle_timeout'  in saved:
            try: container_manager._max_idle_minutes = int(saved['webshell_idle_timeout'])
            except ValueError: pass
        if 'webshell_challenge_net' in saved: container_manager._network_name      = saved['webshell_challenge_net']
        if 'webshell_isolated_net'  in saved: container_manager._isolated_network  = saved['webshell_isolated_net']
        if 'webshell_memory'        in saved: container_manager._memory_limit       = saved['webshell_memory']
        if 'webshell_cpu'           in saved:
            try: container_manager._cpu_limit = float(saved['webshell_cpu'])
            except ValueError: pass
        if 'webshell_pids'          in saved:
            try: container_manager._pids_limit = int(saved['webshell_pids'])
            except ValueError: pass
        if 'webshell_challenge_files_volume' in saved:
            container_manager._challenge_files_volume = saved['webshell_challenge_files_volume'] or ''

        # If Docker host / TLS settings changed, reconnect
        docker_keys = {'webshell_docker_host', 'webshell_tls_ca_cert',
                       'webshell_tls_client_cert', 'webshell_tls_client_key'}
        if docker_keys & set(saved.keys()):
            container_manager._docker_host      = saved.get('webshell_docker_host') or None
            container_manager._tls_ca_cert      = saved.get('webshell_tls_ca_cert') or None
            container_manager._tls_client_cert  = saved.get('webshell_tls_client_cert') or None
            container_manager._tls_client_key   = saved.get('webshell_tls_client_key') or None
            container_manager.reconnect()

        return {'success': True, 'message': f'Saved {len(saved)} setting(s)', 'saved': saved}


@webshell_namespace.route('/admin/docker-test')
class AdminDockerTest(Resource):
    """Admin: Test Docker daemon connectivity with current settings"""

    def post(self):
        if not is_admin():
            abort(403)
        from .container_manager import container_manager
        status = container_manager.get_connection_status()
        if status['connected']:
            return {
                'success': True,
                'mode':              status['mode'],
                'host':              status['host'],
                'docker_version':    status['docker_version'],
                'containers_running':status['containers_running'],
            }
        else:
            return {
                'success': False,
                'message': status.get('error', 'Could not connect to Docker daemon'),
            }, 503