"""The file manager's own server: does the work as the folder's owner.

The web app runs as a user of its own, and the folders belong to the people
(each its uid, its quota). This server is the only piece that may become
them: it runs as root with no capability but SETUID and SETGID, and every
request is served by a process forked for it that becomes the folder's
owner before it touches anything, and dies after. So the kernel applies
that person's permissions and quota, and a request can never act as root.

It answers only the web app, which sends the shared token; nothing outside
the containers' network reaches it. Each request names the folder
(X-Folder) and its owner (X-Uid); the server refuses a folder outside
FILE_MANAGER_DIR, an owner below FILE_MANAGER_MIN_UID, and a folder whose
owner on disk is someone else.

    GET  /healthz
    GET  /list?path=            GET /preview?path=
    GET  /read?path=&start=&end=
    POST /zip      {"paths": [...]}
    POST /mkdir    {"path", "name"}     POST /rename {"path", "name"}
    POST /move     {"paths", "dest"}    POST /delete {"paths"}
    POST /abort    {"path", "name"}
    PUT  /upload?path=&name=&offset=&last=1&overwrite=1   (the bytes)

Environment: FILE_MANAGER_TOKEN (required), FILE_MANAGER_DIR (default
/warehouse), FILE_MANAGER_MIN_UID (default 2000), FILE_MANAGER_PORT (8070),
FILE_MANAGER_HOST (the address to listen on, default 0.0.0.0),
FILE_MANAGER_CREATE (create a missing folder; for development).

Run it with ``python -m splent_io.splent_feature_file_manager.filesd`` or by
the path of this file; it needs only the standard library.
"""

from __future__ import annotations

import hmac
import json
import os
import socketserver
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

try:  # as part of the package
    from .files import CHUNK, Folder, FilesError
except ImportError:  # run by its path, beside files.py
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from files import CHUNK, Folder, FilesError  # type: ignore[no-redef]

MAX_JSON = 1024 * 1024


class Settings:
    def __init__(self, env=os.environ):
        self.token = env.get("FILE_MANAGER_TOKEN", "")
        self.base = os.path.realpath(env.get("FILE_MANAGER_DIR", "/warehouse"))
        self.min_uid = int(env.get("FILE_MANAGER_MIN_UID", "2000"))
        self.port = int(env.get("FILE_MANAGER_PORT", "8070"))
        self.host = env.get("FILE_MANAGER_HOST", "0.0.0.0")
        self.create = env.get("FILE_MANAGER_CREATE", "").lower() in ("1", "true", "yes")


def become(uid: int, gid: int) -> None:
    """For good: this process never acts as anyone else again."""
    os.setgroups([gid])
    os.setgid(gid)
    os.setuid(uid)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "filesd"
    settings: Settings  # set on the server's class

    # -- plumbing --------------------------------------------------------
    def log_message(self, fmt, *args):  # one line per request on stderr
        sys.stderr.write("filesd %s %s\n" % (self.address_string(), fmt % args))

    def _send_json(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self, exc: FilesError) -> None:
        self._send_json(exc.status, exc.as_dict())

    def _query(self) -> dict:
        q = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        return {k: v[-1] for k, v in q.items()}

    def _body_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_JSON:
            raise FilesError("too_big", 413)
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise FilesError("bad_request") from None
        if not isinstance(data, dict):
            raise FilesError("bad_request")
        return data

    def _body_pieces(self):
        left = int(self.headers.get("Content-Length") or 0)
        while left > 0:
            data = self.rfile.read(min(CHUNK, left))
            if not data:
                break
            left -= len(data)
            yield data

    def _stream(self, pieces, content_type: str, size=None, headers=None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        if size is not None:
            self.send_header("Content-Length", str(size))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        for data in pieces:
            self.wfile.write(data)

    # -- who and where ---------------------------------------------------
    def _authorised(self) -> bool:
        sent = self.headers.get("Authorization", "")
        want = "Bearer " + self.settings.token
        return bool(self.settings.token) and hmac.compare_digest(sent, want)

    def _folder(self) -> Folder:
        s = self.settings
        path = os.path.realpath(self.headers.get("X-Folder", "") or "/nonexistent")
        if path == s.base or not path.startswith(s.base + os.sep):
            raise FilesError("bad_folder", 403)
        uid_header = self.headers.get("X-Uid", "")
        uid = int(uid_header) if uid_header.isdigit() else None
        if os.geteuid() == 0:
            if uid is None or uid < s.min_uid:
                raise FilesError("bad_owner", 403)
            if not os.path.isdir(path) and s.create:
                os.makedirs(path, mode=0o700, exist_ok=True)
                os.chown(path, uid, uid)
            try:
                st = os.stat(path)
            except OSError:
                raise FilesError("no_folder", 404) from None
            if st.st_uid != uid:
                raise FilesError("bad_owner", 403)
            become(uid, st.st_gid)
        elif not os.path.isdir(path) and s.create:
            os.makedirs(path, mode=0o700, exist_ok=True)
        return Folder(path)

    # -- requests --------------------------------------------------------
    def _handle(self, method: str) -> None:
        route = urlsplit(self.path).path
        if method == "GET" and route == "/healthz":
            return self._send_json(200, {"ok": True})
        if not self._authorised():
            return self._send_json(401, {"error": "unauthorised"})
        try:
            folder = self._folder()
            q = self._query()
            if method == "GET" and route == "/list":
                return self._send_json(200, {"entries": folder.list(q.get("path", ""))})
            if method == "GET" and route == "/preview":
                return self._send_json(200, folder.preview(q.get("path", "")))
            if method == "GET" and route == "/read":
                rel = q.get("path", "")
                _full, size = folder.file(rel)
                start = int(q.get("start") or 0)
                end = int(q["end"]) if q.get("end") else size
                start, end = max(0, start), min(end, size)
                pieces = folder.read(rel, start, end)
                return self._stream(
                    pieces,
                    "application/octet-stream",
                    max(0, end - start),
                    {"X-Size": str(size)},
                )
            if method == "PUT" and route == "/upload":
                if self.headers.get("Content-Length") is None:
                    raise FilesError("no_length", 411)
                pieces = self._body_pieces()
                try:
                    result = folder.upload(
                        q.get("path", ""),
                        q.get("name", ""),
                        int(q.get("offset") or 0),
                        pieces,
                        last=q.get("last") == "1",
                        overwrite=q.get("overwrite") == "1",
                        length=int(self.headers["Content-Length"]),
                    )
                except FilesError:
                    for _rest in pieces:  # read it all, so the answer arrives
                        pass
                    raise
                return self._send_json(200, result)
            if method == "POST":
                body = self._body_json()
                if route == "/zip":
                    pieces = folder.zip(list(body.get("paths") or []))
                    return self._stream(pieces, "application/zip")
                if route == "/mkdir":
                    return self._send_json(
                        200,
                        {
                            "path": folder.mkdir(
                                body.get("path", ""), body.get("name", "")
                            )
                        },
                    )
                if route == "/rename":
                    return self._send_json(
                        200,
                        {
                            "path": folder.rename(
                                body.get("path", ""), body.get("name", "")
                            )
                        },
                    )
                if route == "/move":
                    moved = folder.move(
                        list(body.get("paths") or []), body.get("dest", "")
                    )
                    return self._send_json(200, {"moved": moved})
                if route == "/delete":
                    return self._send_json(
                        200, {"deleted": folder.delete(list(body.get("paths") or []))}
                    )
                if route == "/abort":
                    folder.abort_upload(body.get("path", ""), body.get("name", ""))
                    return self._send_json(200, {"ok": True})
            return self._send_json(404, {"error": "no_such_call"})
        except FilesError as exc:
            return self._error(exc)
        except (ValueError, KeyError):
            return self._send_json(400, {"error": "bad_request"})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")


class Server(socketserver.ForkingMixIn, HTTPServer):
    """One process per request: what one becomes, the next is not."""

    allow_reuse_address = True
    block_on_close = False


def make_server(settings: Settings, host: str = "0.0.0.0") -> Server:
    handler = type("BoundHandler", (Handler,), {"settings": settings})
    return Server((host, settings.port), handler)


def main() -> None:
    settings = Settings()
    if not settings.token:
        sys.exit("filesd: FILE_MANAGER_TOKEN is not set")
    server = make_server(settings, settings.host)
    sys.stderr.write(
        f"filesd: serving {settings.base} on {settings.host}:{settings.port}\n"
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
