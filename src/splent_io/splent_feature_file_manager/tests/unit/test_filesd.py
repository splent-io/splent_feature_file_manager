"""filesd: answers only with the token, only for folders under its base,
and as the folder's owner."""

import http.client
import json
import os
import shutil
import tempfile
import threading

import pytest

from splent_io.splent_feature_file_manager import filesd

TOKEN = "filesd-token-for-tests"
ROOT = os.geteuid() == 0
OWNER = 2000 if ROOT else os.geteuid()


@pytest.fixture
def daemon():
    base = tempfile.mkdtemp(prefix="filesd-")
    os.chmod(base, 0o755)
    home = os.path.join(base, "home")
    os.mkdir(home)
    os.chmod(home, 0o755)
    ada = os.path.join(home, "ada")
    os.mkdir(ada, 0o700)
    if ROOT:
        os.chown(ada, OWNER, OWNER)
    settings = filesd.Settings(
        {
            "FILE_MANAGER_TOKEN": TOKEN,
            "FILE_MANAGER_DIR": base,
            "FILE_MANAGER_MIN_UID": "1000" if ROOT else "0",
            "FILE_MANAGER_PORT": "0",
        }
    )
    server = filesd.make_server(settings, host="127.0.0.1")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1], base, ada
    server.shutdown()
    server.server_close()
    shutil.rmtree(base, ignore_errors=True)


def _call(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    conn.request(method, path, body=data, headers=headers or {})
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    try:
        return resp.status, json.loads(raw or b"null")
    except ValueError:
        return resp.status, raw


def _as(folder, uid=OWNER):
    return {
        "Authorization": "Bearer " + TOKEN,
        "X-Folder": folder,
        "X-Uid": str(uid),
        "Content-Type": "application/json",
    }


def test_health_needs_no_token(daemon):
    port, _base, _ada = daemon
    assert _call(port, "GET", "/healthz") == (200, {"ok": True})


def test_without_the_token_nothing(daemon):
    port, _base, ada = daemon
    headers = _as(ada)
    headers["Authorization"] = "Bearer wrong"
    assert _call(port, "GET", "/list?path=", headers=headers)[0] == 401
    del headers["Authorization"]
    assert _call(port, "GET", "/list?path=", headers=headers)[0] == 401


def test_only_folders_under_the_base(daemon):
    port, base, _ada = daemon
    assert _call(port, "GET", "/list", headers=_as("/etc"))[0] == 403
    assert _call(port, "GET", "/list", headers=_as(base))[0] == 403
    escape = os.path.join(base, "home", "ada", "..", "..", "..")
    assert _call(port, "GET", "/list", headers=_as(escape))[0] == 403


@pytest.mark.skipif(not ROOT, reason="owners are checked only when run as root")
def test_the_owner_must_match(daemon):
    port, _base, ada = daemon
    assert _call(port, "GET", "/list", headers=_as(ada, OWNER + 1))[0] == 403
    assert _call(port, "GET", "/list", headers=_as(ada, 0))[0] == 403


def test_a_whole_round_trip(daemon):
    port, _base, ada = daemon
    h = _as(ada)
    assert _call(port, "GET", "/list?path=", headers=h) == (200, {"entries": []})
    assert _call(port, "POST", "/mkdir", {"path": "", "name": "data"}, h)[0] == 200
    up = dict(h, **{"Content-Type": "application/octet-stream"})
    status, body = _call(
        port, "PUT", "/upload?path=data&name=a.txt&offset=0&last=1", b"hola", up
    )
    assert status == 200 and body["done"]
    status, raw = _call(port, "GET", "/read?path=data/a.txt", headers=h)
    assert status == 200 and raw == b"hola"
    if ROOT:  # written by the folder's owner, not by root
        assert os.stat(os.path.join(ada, "data", "a.txt")).st_uid == OWNER
    assert (
        _call(port, "POST", "/rename", {"path": "data/a.txt", "name": "b.txt"}, h)[0]
        == 200
    )
    assert _call(port, "POST", "/delete", {"paths": ["data"]}, h) == (
        200,
        {"deleted": 1},
    )
    assert _call(port, "GET", "/list?path=", headers=h) == (200, {"entries": []})


def test_errors_come_back_as_codes(daemon):
    port, _base, ada = daemon
    status, body = _call(port, "GET", "/list?path=nope", headers=_as(ada))
    assert status == 404 and body["error"] == "not_found"
    status, body = _call(port, "GET", "/list?path=../..", headers=_as(ada))
    assert status == 400 and body["error"] == "bad_path"
