"""
WebShell Plugin for CTFd
"""

from CTFd.plugins import (
    register_plugin_assets_directory,
    register_plugin_script,
    register_plugin_stylesheet,
    override_template,
)
from CTFd.api import CTFd_API_v1
from CTFd.utils.decorators import admins_only, authed_only
from flask import Blueprint, render_template
from pathlib import Path

from .api import webshell_namespace
from .container_manager import container_manager
from .websocket import setup_websocket
from .config import init_defaults

blueprint = Blueprint(
    'webshell', __name__,
    template_folder='templates',
    static_folder='static',
)

PLUGIN_DIR = Path(__file__).parent.resolve()


@blueprint.route('/plugins/webshell/admin', methods=['GET'])
@admins_only
def admin_webshell():
    return render_template('admin_webshell.html')

@blueprint.route('/webshell', methods=['GET'])
@authed_only
def player_webshell():
    return render_template('webshell.html')


def _register_nav_page(app):
    """
    Create a CTFd Pages entry so CTFd knows about the /webshell route and
    populates Plugins.user_menu_pages with a 'Terminal' entry.
    The actual visibility gating (authed-only) is enforced by the overridden
    navbar template which wraps the pages loop in {% if authed() %}.

    Idempotent: skipped if the entry already exists so admins can rename it.
    """
    try:
        from CTFd.models import db, Pages
        with app.app_context():
            existing = Pages.query.filter_by(route='webshell').first()
            if existing is None:
                page = Pages(
                    title='Terminal',
                    route='webshell',
                    content='',
                    draft=False,
                    hidden=False,
                    auth_required=True,
                )
                db.session.add(page)
                db.session.commit()
                print('[WebShell Plugin] Registered "Terminal" nav link via CTFd Pages')
            else:
                print('[WebShell Plugin] "Terminal" Pages entry already exists — skipping')
    except Exception as e:
        print(f'[WebShell Plugin] Warning: could not register nav page: {e}')


def _override_navbar():
    """
    Replace CTFd's components/navbar.html with our version that gates the
    Plugins.user_menu_pages loop behind {% if authed() %}, so the Terminal
    link is only visible to logged-in users regardless of theme.

    override_template() works by name — CTFd resolves 'components/navbar.html'
    via its theme loader, and our override replaces it in-memory for the
    lifetime of the process.  Theme switches do not undo this because
    override_template() stores the content in CTFd's template cache, which
    is consulted before the filesystem theme loader.
    """
    navbar_path = PLUGIN_DIR / 'templates' / 'navbar.html'
    try:
        navbar_html = navbar_path.read_text(encoding='utf-8')
        override_template('components/navbar.html', navbar_html)
        print('[WebShell Plugin] Overrode components/navbar.html (Terminal link gated to authed users)')
    except FileNotFoundError:
        print(f'[WebShell Plugin] Warning: navbar.html not found at {navbar_path}')
    except Exception as e:
        print(f'[WebShell Plugin] Warning: could not override navbar template: {e}')


def load(app):
    with app.app_context():
        init_defaults()

    CTFd_API_v1.add_namespace(webshell_namespace, path='/webshell')
    app.register_blueprint(blueprint)

    register_plugin_assets_directory(
        app,
        base_path=str(PLUGIN_DIR / 'static') + '/',
    )

    register_plugin_stylesheet(
        '/plugins/webshell/static/widget.css'
    )
    register_plugin_script(
        '/plugins/webshell/static/widget.js'
    )

    container_manager.init_app(app)
    setup_websocket(app)

    # Register the Pages entry that feeds Plugins.user_menu_pages
    _register_nav_page(app)

    # Override the navbar template to gate that entry to authed users only
    _override_navbar()

    print('[WebShell Plugin] Loaded')
    print('[WebShell Plugin] Admin panel  → /admin/webshell')
    print('[WebShell Plugin] REST API     → /api/v1/webshell/')
    print('[WebShell Plugin] Widget CSS   → /plugins/webshell/static/widget.css')
    print('[WebShell Plugin] Widget JS    → /plugins/webshell/static/widget.js')