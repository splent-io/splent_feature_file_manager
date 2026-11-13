"""Whose folder, and who opens it.

``place_of(user)`` says where a person's folder is (asking the features
that keep folders, see signals.py); ``backend_for(place)`` opens it, either
here (``Local``) or through filesd (``Remote``) when FILE_MANAGER_URL is
set. Both answer the same calls and raise the same FilesError.
"""

from __future__ import annotations

import http.client
import json
import os
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from flask import current_app

from splent_io.splent_feature_file_manager.files import CHUNK, Folder, FilesError


@dataclass
class Place:
    path: str | None = None
    uid: int | None = None
    quota_gb: float | None = None
    used_gb: float | None = None
    #: Why there is no folder yet, to say so on the page.
    waiting: str | None = None

    @property
    def ready(self) -> bool:
        return bool(self.path) and not self.waiting


def place_of(user) -> Place:
    from splent_io.splent_feature_file_manager.signals import folder_wanted

    for _receiver, answer in folder_wanted.send(
        current_app._get_current_object(), user=user
    ):
        if not answer:
            continue
        if answer.get("waiting"):
            return Place(waiting=str(answer["waiting"]))
        return Place(
            path=answer["path"],
            uid=answer.get("uid"),
            quota_gb=answer.get("quota_gb"),
            used_gb=answer.get("used_gb"),
        )
    root = current_app.config["FILE_MANAGER_ROOT"]
    return Place(path=os.path.join(root, str(user.id)))


def backend_for(place: Place):
    if current_app.config.get("FILE_MANAGER_URL"):
        return Remote(
            current_app.config["FILE_MANAGER_URL"],
            current_app.config.get("FILE_MANAGER_TOKEN", ""),
            place,
            current_app.config.get("FILE_MANAGER_TIMEOUT", 30),
        )
    return Local(place)


class Local:
    """The folder opened by the web app itself. Its own folder (the default
    place) is created on first use."""

    def __init__(self, place: Place):
        if place.uid is None:
            os.makedirs(place.path, mode=0o700, exist_ok=True)
        self.folder = Folder(place.path)

    def list(self, rel):
        return self.folder.list(rel)

    def preview(self, rel):
        return self.folder.preview(rel)

    def open(self, rel, start=0, end=None):
        """(size of the file, its bytes from start to end)."""
        _full, size = self.folder.file(rel)
        end = size if end is None else min(end, size)
        return size, self.folder.read(rel, start, end)

    def zip(self, rels):
        return self.folder.zip(rels)

    def mkdir(self, rel, name):
        return self.folder.mkdir(rel, name)

    def rename(self, rel, name):
        return self.folder.rename(rel, name)

    def move(self, rels, dest):
        return self.folder.move(rels, dest)

    def delete(self, rels):
        return self.folder.delete(rels)

    def abort(self, rel, name):
        self.folder.abort_upload(rel, name)

    def upload(self, rel, name, offset, stream, length, *, last, overwrite):
        return self.folder.upload(
            rel,
            name,
            offset,
            _pieces(stream, length),
            last=last,
            overwrite=overwrite,
            length=length,
        )


class Remote:
    """The folder opened by filesd, as its owner."""

    def __init__(self, url, token, place: Place, timeout):
        parts = urlsplit(url)
        self.host = parts.hostname or "localhost"
        self.port = parts.port or 80
        self.token = token
        self.place = place
        self.timeout = timeout

    # -- the wire --------------------------------------------------------
    def _headers(self, extra=None):
        headers = {
            "Authorization": "Bearer " + self.token,
            "X-Folder": self.place.path,
            "X-Uid": "" if self.place.uid is None else str(self.place.uid),
        }
        headers.update(extra or {})
        return headers

    def _connect(self, timeout=None):
        return http.client.HTTPConnection(
            self.host, self.port, timeout=timeout or self.timeout
        )

    def _call(self, method, path, query=None, body=None, *, stream=False):
        """The response, open, once filesd said yes; FilesError if not."""
        target = path + ("?" + urlencode(query) if query else "")
        data = None if body is None else json.dumps(body).encode()
        headers = self._headers({"Content-Type": "application/json"} if data else None)
        conn = self._connect(self.timeout * 10 if stream else None)
        try:
            conn.request(method, target, body=data, headers=headers)
            resp = conn.getresponse()
        except OSError:
            conn.close()
            raise FilesError("unavailable", 503) from None
        if resp.status >= 400:
            raise _refusal(resp, conn)
        return conn, resp

    def _json(self, method, path, query=None, body=None):
        conn, resp = self._call(method, path, query, body)
        try:
            return json.loads(resp.read() or b"{}")
        except (OSError, ValueError):
            raise FilesError("unavailable", 503) from None
        finally:
            conn.close()

    # -- the calls -------------------------------------------------------
    def list(self, rel):
        return self._json("GET", "/list", {"path": rel})["entries"]

    def preview(self, rel):
        return self._json("GET", "/preview", {"path": rel})

    def open(self, rel, start=0, end=None):
        query = {"path": rel, "start": start}
        if end is not None:
            query["end"] = end
        conn, resp = self._call("GET", "/read", query, stream=True)
        size = int(resp.getheader("X-Size") or resp.getheader("Content-Length") or 0)
        return size, _drain(conn, resp)

    def zip(self, rels):
        conn, resp = self._call("POST", "/zip", body={"paths": rels}, stream=True)
        return _drain(conn, resp)

    def mkdir(self, rel, name):
        return self._json("POST", "/mkdir", body={"path": rel, "name": name})["path"]

    def rename(self, rel, name):
        return self._json("POST", "/rename", body={"path": rel, "name": name})["path"]

    def move(self, rels, dest):
        return self._json("POST", "/move", body={"paths": rels, "dest": dest})["moved"]

    def delete(self, rels):
        return self._json("POST", "/delete", body={"paths": rels})["deleted"]

    def abort(self, rel, name):
        self._json("POST", "/abort", body={"path": rel, "name": name})

    def upload(self, rel, name, offset, stream, length, *, last, overwrite):
        query = {"path": rel, "name": name, "offset": offset}
        if last:
            query["last"] = "1"
        if overwrite:
            query["overwrite"] = "1"
        conn = self._connect(self.timeout * 10)
        try:
            conn.putrequest("PUT", "/upload?" + urlencode(query))
            for key, value in self._headers(
                {
                    "Content-Length": str(length),
                    "Content-Type": "application/octet-stream",
                }
            ).items():
                conn.putheader(key, value)
            conn.endheaders()
            try:
                for data in _pieces(stream, length):
                    conn.send(data)
            except OSError:
                pass  # filesd answered before reading it all: its answer says why
            resp = conn.getresponse()
        except OSError:
            conn.close()
            raise FilesError("unavailable", 503) from None
        if resp.status >= 400:
            raise _refusal(resp, conn)
        try:
            return json.loads(resp.read() or b"{}")
        finally:
            conn.close()


def _refusal(resp, conn) -> FilesError:
    try:
        body = json.loads(resp.read() or b"{}")
    except (OSError, ValueError):
        body = {}
    finally:
        conn.close()
    code = body.pop("error", None) or "failed"
    if resp.status == 401:  # the token: the portal's fault, not the person's
        return FilesError("unavailable", 503)
    return FilesError(code, resp.status, **body)


def _drain(conn, resp):
    try:
        while data := resp.read(CHUNK):
            yield data
    finally:
        conn.close()


def _pieces(stream, length):
    """The body of a request, piece by piece, no more than it said."""
    left = length
    while left > 0:
        data = stream.read(min(CHUNK, left))
        if not data:
            break
        left -= len(data)
        yield data
