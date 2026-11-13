"""«Files»: a person's folder in the browser.

The page draws itself from /files/api/list; what changes something is a
POST of JSON (or a PUT of bytes, for uploads) carrying the CSRF header.
Downloads are plain links, with Range for resuming; a zip of a selection
is a form POST, since a selection does not fit in a link.
"""

import posixpath
from urllib.parse import quote

from flask import (
    Response,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from splent_framework.services.service_locator import service_proxy

from splent_io.splent_feature_file_manager import file_manager_bp
from splent_io.splent_feature_file_manager.files import FilesError

files = service_proxy("FileManagerService")

#: Shown in the browser rather than downloaded. Nothing that can run a
#: script on this site's origin (HTML, SVG) is ever served inline.
INLINE = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
}


def _opened():
    place = files.place_of(current_user)
    if not place.ready:
        raise FilesError("no_folder", 404)
    return place, files.open(place)


def _body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise FilesError("bad_request")
    return data


def _paths(data, key="paths") -> list[str]:
    paths = data.get(key)
    if (
        not isinstance(paths, list)
        or not paths
        or not all(isinstance(p, str) for p in paths)
    ):
        raise FilesError("bad_request")
    return paths


def _text(data, key) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise FilesError("bad_request")
    return value


@file_manager_bp.errorhandler(FilesError)
def refused(exc: FilesError):
    message = files.message(exc.code, **exc.extra)
    if request.path.startswith("/files/api/"):
        return jsonify({**exc.as_dict(), "message": message}), exc.status
    flash(message, "danger")
    parent = posixpath.dirname(request.values.get("path", "").strip("/"))
    return redirect(url_for("file_manager.index", path=parent or None))


# -- the page ------------------------------------------------------------
@file_manager_bp.route("/files", methods=["GET"])
@login_required
def index():
    place = files.place_of(current_user)
    return render_template(
        "file_manager/index.html",
        place=place,
        chunk=current_app.config["FILE_MANAGER_CHUNK_MB"] * 1024 * 1024,
    )


# -- reading -------------------------------------------------------------
@file_manager_bp.route("/files/api/list", methods=["GET"])
@login_required
def api_list():
    place, folder = _opened()
    path = request.args.get("path", "")
    entries = folder.list(path)
    return jsonify(
        {
            "path": path.strip("/"),
            "entries": entries,
            "quota_gb": place.quota_gb,
            "used_gb": place.used_gb,
        }
    )


@file_manager_bp.route("/files/api/preview", methods=["GET"])
@login_required
def api_preview():
    _place, folder = _opened()
    return jsonify(folder.preview(request.args.get("path", "")))


def _send(rel: str, inline: str | None):
    """The file at rel, whole or the Range asked for."""
    _place, folder = _opened()
    start, end = 0, None
    ranged = request.range
    if ranged and ranged.units == "bytes" and len(ranged.ranges) == 1:
        first, stop = ranged.ranges[0]
        if first >= 0:
            start, end = first, stop
    size, pieces = folder.open(rel, start, end)
    if start and start >= size:
        pieces.close()
        return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
    stop = size if end is None else min(end, size)
    name = posixpath.basename(rel.rstrip("/")) or "file"
    disposition = "inline" if inline else "attachment"
    headers = {
        "Content-Length": str(stop - start),
        "Content-Disposition": _disposition(disposition, name),
        "Accept-Ranges": "bytes",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }
    status = 200
    if start or end is not None:
        status = 206
        headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
    return Response(
        pieces,
        status=status,
        headers=headers,
        mimetype=inline or "application/octet-stream",
        direct_passthrough=True,
    )


@file_manager_bp.route("/files/download", methods=["GET"])
@login_required
def download():
    return _send(request.args.get("path", ""), None)


@file_manager_bp.route("/files/view", methods=["GET"])
@login_required
def view():
    rel = request.args.get("path", "")
    kind = INLINE.get(posixpath.splitext(rel.lower())[1])
    return _send(rel, kind)


@file_manager_bp.route("/files/download-zip", methods=["POST"])
@login_required
def download_zip():
    paths = request.form.getlist("paths")
    if not paths:
        raise FilesError("bad_request")
    _place, folder = _opened()
    pieces = folder.zip(paths)
    if len(paths) == 1:
        name = posixpath.basename(paths[0].rstrip("/")) or "files"
    else:
        here = posixpath.dirname(paths[0].rstrip("/"))
        name = posixpath.basename(here) or "files"
    return Response(
        pieces,
        mimetype="application/zip",
        headers={
            "Content-Disposition": _disposition("attachment", name + ".zip"),
            "Cache-Control": "private, no-store",
        },
        direct_passthrough=True,
    )


# -- writing -------------------------------------------------------------
@file_manager_bp.route("/files/api/mkdir", methods=["POST"])
@login_required
def api_mkdir():
    data = _body()
    _place, folder = _opened()
    return jsonify({"path": folder.mkdir(_text(data, "path"), _text(data, "name"))})


@file_manager_bp.route("/files/api/rename", methods=["POST"])
@login_required
def api_rename():
    data = _body()
    _place, folder = _opened()
    return jsonify({"path": folder.rename(_text(data, "path"), _text(data, "name"))})


@file_manager_bp.route("/files/api/move", methods=["POST"])
@login_required
def api_move():
    data = _body()
    _place, folder = _opened()
    return jsonify({"moved": folder.move(_paths(data), _text(data, "dest"))})


@file_manager_bp.route("/files/api/delete", methods=["POST"])
@login_required
def api_delete():
    data = _body()
    _place, folder = _opened()
    return jsonify({"deleted": folder.delete(_paths(data))})


@file_manager_bp.route("/files/api/abort", methods=["POST"])
@login_required
def api_abort():
    data = _body()
    _place, folder = _opened()
    folder.abort(_text(data, "path"), _text(data, "name"))
    return jsonify({"ok": True})


@file_manager_bp.route("/files/api/upload", methods=["PUT"])
@login_required
def api_upload():
    length = request.content_length
    if length is None:
        raise FilesError("no_length", 411)
    try:
        offset = int(request.args.get("offset", "0"))
    except ValueError:
        raise FilesError("bad_request") from None
    _place, folder = _opened()
    result = folder.upload(
        request.args.get("path", ""),
        request.args.get("name", ""),
        offset,
        request.stream,
        length,
        last=request.args.get("last") == "1",
        overwrite=request.args.get("overwrite") == "1",
    )
    return jsonify(result)


def _disposition(kind: str, name: str) -> str:
    plain = name.encode("ascii", "replace").decode().replace('"', "").replace("?", "_")
    return f"{kind}; filename=\"{plain}\"; filename*=UTF-8''{quote(name)}"
