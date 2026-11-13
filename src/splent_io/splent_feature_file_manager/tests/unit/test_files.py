"""A person's folder on disk: what can and cannot be done in it."""

import io
import os
import zipfile

import pytest

from splent_io.splent_feature_file_manager.files import Folder, FilesError, valid_name


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "ada"
    root.mkdir()
    return Folder(str(root))


def _put(folder, rel, data=b"hello"):
    full = os.path.join(folder.root, rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(data)


def _code(call, *args, **kwargs):
    with pytest.raises(FilesError) as caught:
        call(*args, **kwargs)
    return caught.value.code


def test_an_empty_folder_lists_nothing(folder):
    assert folder.list("") == []


def test_folders_come_first_then_names(folder):
    _put(folder, "b.txt")
    _put(folder, "A.txt")
    os.mkdir(os.path.join(folder.root, "zeta"))
    _put(folder, ".hidden")
    names = [(e["name"], e["kind"], e["hidden"]) for e in folder.list("")]
    assert names == [
        ("zeta", "dir", False),
        (".hidden", "file", True),
        ("A.txt", "file", False),
        ("b.txt", "file", False),
    ]


@pytest.mark.parametrize("bad", ["..", "../x", "a/../../x", "x\x00y"])
def test_paths_never_leave_the_folder(folder, bad):
    assert _code(folder.list, bad) == "bad_path"


def test_a_link_out_of_the_folder_is_refused(folder, tmp_path):
    outside = tmp_path / "secret"
    outside.mkdir()
    (outside / "key").write_text("no")
    os.symlink(str(outside), os.path.join(folder.root, "out"))
    assert _code(folder.list, "out") == "bad_path"
    assert _code(folder.read, "out/key") == "bad_path"
    # the link itself can still be deleted
    assert folder.delete(["out"]) == 1
    assert (outside / "key").exists()


@pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "x\x00"])
def test_bad_names(bad):
    with pytest.raises(FilesError):
        valid_name(bad)


def test_mkdir_rename_move_delete(folder):
    assert folder.mkdir("", "data") == "data"
    assert _code(folder.mkdir, "", "data") == "exists"
    _put(folder, "notes.txt")
    assert folder.rename("notes.txt", "n.txt") == "n.txt"
    assert folder.move(["n.txt"], "data") == ["data/n.txt"]
    assert [e["name"] for e in folder.list("data")] == ["n.txt"]
    assert _code(folder.move, ["data"], "data") == "into_itself"
    assert folder.delete(["data"]) == 1
    assert folder.list("") == []


def test_rename_and_move_never_overwrite(folder):
    _put(folder, "a.txt")
    _put(folder, "b.txt")
    _put(folder, "sub/a.txt")
    assert _code(folder.rename, "a.txt", "b.txt") == "exists"
    assert _code(folder.move, ["a.txt"], "sub") == "exists"


def test_upload_in_pieces(folder):
    first = folder.upload("", "big.bin", 0, [b"abc"], last=False)
    assert first["received"] == 3 and not first.get("done")
    # the half-uploaded file is not listed
    assert folder.list("") == []
    assert _code(folder.upload, "", "big.bin", 1, [b"x"], last=True) == "bad_offset"
    done = folder.upload("", "big.bin", 3, [b"def"], last=True)
    assert done.get("done")
    assert b"".join(folder.read("big.bin")) == b"abcdef"
    assert b"".join(folder.read("big.bin", 2, 4)) == b"cd"


def test_upload_does_not_replace_unless_asked(folder):
    _put(folder, "a.txt", b"old")
    assert _code(folder.upload, "", "a.txt", 0, [b"new"], last=True) == "exists"
    folder.upload("", "a.txt", 0, [b"new"], last=True, overwrite=True)
    assert b"".join(folder.read("a.txt")) == b"new"


def test_abort_drops_the_piece(folder):
    folder.upload("", "x.bin", 0, [b"abc"], last=False)
    folder.abort_upload("", "x.bin")
    assert os.listdir(folder.root) == []


def test_preview_text_but_not_binary(folder):
    _put(folder, "a.txt", "hola ñ".encode())
    assert folder.preview("a.txt")["text"] == "hola ñ"
    _put(folder, "b.bin", b"\x00\x01")
    assert _code(folder.preview, "b.bin") == "binary"
    assert _code(folder.preview, "") == "not_a_file"


def test_zip_of_a_selection(folder):
    _put(folder, "a.txt", b"A")
    _put(folder, "sub/b.txt", b"B")
    data = b"".join(folder.zip(["a.txt", "sub"]))
    names = sorted(zipfile.ZipFile(io.BytesIO(data)).namelist())
    assert "a.txt" in names and "sub/b.txt" in names
