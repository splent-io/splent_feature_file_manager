"""
file_manager feature configuration.

FILE_MANAGER_URL
    The file manager's own server (filesd), which does the work as each
    folder's owner. Empty: the web app opens the folders itself, as its own
    user (development, tests, a folder nobody else owns).
FILE_MANAGER_TOKEN
    Shared with filesd; every call carries it.
FILE_MANAGER_ROOT
    Where each person's folder is when no other feature says
    (``<root>/<user id>``). Default ``instance/files`` of the app.
FILE_MANAGER_CHUNK_MB
    Size of each piece of an upload, in MB. Default 8: below the 16 MB a
    request may carry, and short enough to resume a broken upload cheaply.
FILE_MANAGER_TIMEOUT
    Seconds to wait for filesd to answer a call that is not a transfer.
    Default 30.
"""

import os


def _int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def inject_config(app):
    app.config.update(
        {
            "FILE_MANAGER_URL": os.getenv("FILE_MANAGER_URL", "").rstrip("/"),
            "FILE_MANAGER_TOKEN": os.getenv("FILE_MANAGER_TOKEN", ""),
            "FILE_MANAGER_ROOT": os.getenv("FILE_MANAGER_ROOT")
            or os.path.join(app.instance_path, "files"),
            "FILE_MANAGER_CHUNK_MB": max(1, _int("FILE_MANAGER_CHUNK_MB", 8)),
            "FILE_MANAGER_TIMEOUT": max(1, _int("FILE_MANAGER_TIMEOUT", 30)),
        }
    )
