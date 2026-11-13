"""file_manager: each person's folder in the browser.

List, upload (in pieces, resumable), download (a file, or a selection as a
zip), preview, create folders, rename, move and delete. Where the folder
is comes from whichever feature keeps folders (signals.py); the work is
done by the folder's owner through filesd when FILE_MANAGER_URL is set.
"""

from flask_babel import lazy_gettext as _l
from splent_framework.blueprints.base_blueprint import create_blueprint
from splent_framework.nav.menu_registry import register_menu_item
from splent_framework.services.service_locator import register_service

from splent_io.splent_feature_file_manager.services import FileManagerService

file_manager_bp = create_blueprint(__name__)


def init_feature(app):
    register_service(app, "FileManagerService", FileManagerService)
    register_menu_item(
        "file_manager",
        _l("Files"),
        endpoint="file_manager.index",
        icon="folder",
        section="main",
        order=40,
    )


def inject_context_vars(app):
    return {}
