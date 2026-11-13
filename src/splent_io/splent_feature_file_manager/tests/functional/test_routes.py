"""«Files» in the browser: the page, and every call it makes."""

import io
import os
import zipfile

import pytest

from splent_framework.db import db
from splent_framework.helpers.test_helpers_auth import login
from splent_io.splent_feature_auth.models import User
from splent_io.splent_feature_file_manager import backend


@pytest.fixture
def home(test_app, monkeypatch, tmp_path):
    """Each person's folder is tmp_path/<id>, whatever else is installed."""
    monkeypatch.setitem(test_app.config, "FILE_MANAGER_URL", "")
    monkeypatch.setattr(
        backend,
        "place_of",
        lambda user: backend.Place(
            path=str(tmp_path / str(user.id)), quota_gb=100, used_gb=1.5
        ),
    )
    return tmp_path


@pytest.fixture
def ada(test_client, home):
    with test_client.application.app_context():
        user = User(email="ada@us.es", active=True, role="user")
        user.set_password("test1234")
        db.session.add(user)
        db.session.commit()
        uid = user.id
    login(test_client, "ada@us.es", "test1234")
    folder = home / str(uid)
    folder.mkdir()
    yield folder
    test_client.get("/logout", follow_redirects=True)


def _post(client, url, **body):
    return client.post(url, json=body)


def _names(client, path=""):
    answer = client.get("/files/api/list", query_string={"path": path})
    assert answer.status_code == 200, answer.get_json()
    return [e["name"] for e in answer.get_json()["entries"]]


def test_files_need_signing_in(test_client, home):
    assert test_client.get("/files").status_code == 302
    assert test_client.get("/files/api/list").status_code in (302, 401)


def test_an_empty_folder_still_shows_the_manager(test_client, ada):
    page = test_client.get("/files")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'class="table fm-table"' in html and 'id="fm-waiting"' not in html
    answer = test_client.get("/files/api/list").get_json()
    assert answer["entries"] == []
    assert answer["quota_gb"] == 100 and answer["used_gb"] == 1.5


def test_its_own_folder_is_made_on_first_use(test_client, ada):
    ada.rmdir()
    assert _names(test_client) == []
    assert ada.is_dir()


def test_waiting_for_the_folder(test_client, ada, monkeypatch):
    monkeypatch.setattr(backend, "place_of", lambda user: backend.Place(waiting="soon"))
    assert "soon" in test_client.get("/files").get_data(as_text=True)
    answer = test_client.get("/files/api/list")
    assert answer.status_code == 404 and answer.get_json()["error"] == "no_folder"


def test_folders_rename_move_delete(test_client, ada):
    assert _post(test_client, "/files/api/mkdir", path="", name="data").get_json() == {
        "path": "data"
    }
    assert (
        _post(test_client, "/files/api/mkdir", path="", name="old").status_code == 200
    )
    again = _post(test_client, "/files/api/mkdir", path="", name="data")
    assert again.status_code == 409 and again.get_json()["message"]
    assert (
        _post(test_client, "/files/api/rename", path="old", name="new").status_code
        == 200
    )
    moved = _post(test_client, "/files/api/move", paths=["new"], dest="data").get_json()
    assert moved == {"moved": ["data/new"]}
    assert _names(test_client) == ["data"]
    assert _names(test_client, "data") == ["new"]
    assert _post(test_client, "/files/api/delete", paths=["data"]).get_json() == {
        "deleted": 1
    }
    assert _names(test_client) == []


def test_bad_requests_are_refused(test_client, ada):
    assert test_client.post("/files/api/mkdir", data="x").status_code == 400
    assert _post(test_client, "/files/api/delete", paths=[]).status_code == 400
    assert _post(test_client, "/files/api/delete", paths="a").status_code == 400
    escape = test_client.get("/files/api/list", query_string={"path": "../.."})
    assert escape.status_code == 400 and escape.get_json()["error"] == "bad_path"


def test_upload_in_pieces_then_download(test_client, ada):
    url = "/files/api/upload"
    first = test_client.put(
        url, query_string={"name": "a.txt", "offset": 0}, data=b"hola "
    )
    assert first.get_json() == {"received": 5, "done": False}
    assert _names(test_client) == []  # not there until it is whole
    wrong = test_client.put(
        url, query_string={"name": "a.txt", "offset": 2, "last": 1}, data=b"x"
    )
    assert wrong.status_code == 409 and wrong.get_json()["received"] == 5
    done = test_client.put(
        url, query_string={"name": "a.txt", "offset": 5, "last": 1}, data=b"mundo"
    )
    assert done.get_json()["done"]
    assert _names(test_client) == ["a.txt"]

    whole = test_client.get("/files/download", query_string={"path": "a.txt"})
    assert whole.status_code == 200 and whole.data == b"hola mundo"
    assert "attachment" in whole.headers["Content-Disposition"]
    part = test_client.get(
        "/files/download", query_string={"path": "a.txt"}, headers={"Range": "bytes=5-"}
    )
    assert part.status_code == 206 and part.data == b"mundo"
    beyond = test_client.get(
        "/files/download",
        query_string={"path": "a.txt"},
        headers={"Range": "bytes=50-"},
    )
    assert beyond.status_code == 416
    assert (
        test_client.get(
            "/files/api/preview", query_string={"path": "a.txt"}
        ).get_json()["text"]
        == "hola mundo"
    )


def test_uploads_do_not_replace_unless_asked(test_client, ada):
    url = "/files/api/upload"
    test_client.put(url, query_string={"name": "a.txt", "last": 1}, data=b"old")
    again = test_client.put(url, query_string={"name": "a.txt", "last": 1}, data=b"new")
    assert again.status_code == 409 and again.get_json()["error"] == "exists"
    test_client.put(
        url, query_string={"name": "a.txt", "last": 1, "overwrite": 1}, data=b"new"
    )
    assert (ada / "a.txt").read_bytes() == b"new"


def test_an_abandoned_upload_leaves_nothing(test_client, ada):
    test_client.put(
        "/files/api/upload", query_string={"name": "big", "offset": 0}, data=b"abc"
    )
    assert (
        _post(test_client, "/files/api/abort", path="", name="big").status_code == 200
    )
    assert os.listdir(ada) == []


def test_only_media_opens_in_the_browser(test_client, ada):
    (ada / "pic.png").write_bytes(b"\x89PNG")
    (ada / "page.html").write_text("<script>alert(1)</script>")
    pic = test_client.get("/files/view", query_string={"path": "pic.png"})
    assert pic.headers["Content-Disposition"].startswith("inline")
    page = test_client.get("/files/view", query_string={"path": "page.html"})
    assert page.headers["Content-Disposition"].startswith("attachment")


def test_a_selection_downloads_as_a_zip(test_client, ada):
    (ada / "a.txt").write_text("A")
    (ada / "sub").mkdir()
    (ada / "sub" / "b.txt").write_text("B")
    answer = test_client.post("/files/download-zip", data={"paths": ["a.txt", "sub"]})
    assert answer.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(answer.data)).namelist()
    assert "a.txt" in names and "sub/b.txt" in names


def test_a_missing_download_goes_back_with_a_message(test_client, ada):
    answer = test_client.get("/files/download", query_string={"path": "nope/x.txt"})
    assert answer.status_code == 302
    assert "path=nope" in answer.headers["Location"]


def test_each_person_sees_only_their_folder(test_client, ada, home):
    (ada / "mine.txt").write_text("ada")
    other = home / "999"
    other.mkdir()
    (other / "theirs.txt").write_text("no")
    assert _names(test_client) == ["mine.txt"]
    escape = test_client.get(
        "/files/download", query_string={"path": "../999/theirs.txt"}
    )
    assert escape.status_code == 302
