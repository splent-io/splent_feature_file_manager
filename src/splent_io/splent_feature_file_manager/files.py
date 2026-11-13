"""What the file manager does in one person's folder.

Only the standard library: filesd.py runs it in a container of its own.

Every path comes from the browser relative to the folder ("", "results",
"results/run1/log.txt") and is resolved here; none may leave the folder,
not with "..", not through a symbolic link made from a notebook. On the
machines the work is done by the folder's owner (see filesd.py), so the
kernel holds the quota and the permissions too; this module never relies
on that alone.

Uploads come in pieces, so a large file needs no request longer than a
piece and a broken one carries on where it stopped: a piece at offset 0
starts a hidden ".<name>.upload" beside the file, each following one must
start where the last ended, and the last one puts the file in its place.
"""

from __future__ import annotations

import errno
import os
import shutil
import stat
import zipfile

#: Bytes read or written at a time.
CHUNK = 1024 * 1024
#: What a part being uploaded is called, beside the file it will be.
PART_PREFIX, PART_SUFFIX = ".", ".upload"
#: Longest text shown in a preview.
PREVIEW_BYTES = 256 * 1024


class FilesError(Exception):
    """Something the person can be told: a code the UI words, an HTTP
    status, and what goes with it (the size reached by an upload)."""

    def __init__(self, code: str, status: int = 400, **extra):
        super().__init__(code)
        self.code = code
        self.status = status
        self.extra = extra

    def as_dict(self) -> dict:
        return {"error": self.code, **self.extra}


def valid_name(name: str) -> str:
    """A file or folder name typed by someone: one level, nothing odd."""
    name = (name or "").strip()
    if (
        not name
        or name in (".", "..")
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or any(ord(c) < 32 for c in name)
        or len(name.encode("utf-8")) > 255
    ):
        raise FilesError("bad_name")
    if name.startswith(PART_PREFIX) and name.endswith(PART_SUFFIX):
        raise FilesError("bad_name")
    return name


def _translate(exc: OSError) -> FilesError:
    if exc.errno in (errno.EDQUOT, errno.ENOSPC):
        return FilesError("full", 507)
    if exc.errno == errno.ENOENT:
        return FilesError("not_found", 404)
    if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
        return FilesError("exists", 409)
    if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return FilesError("denied", 403)
    if exc.errno == errno.ENAMETOOLONG:
        return FilesError("bad_name")
    return FilesError("failed", 500)


class Folder:
    """One person's folder, by its path on this machine."""

    def __init__(self, root: str):
        self.root = os.path.realpath(root)
        if not os.path.isdir(self.root):
            raise FilesError("no_folder", 404)

    # -- paths -----------------------------------------------------------
    def clean(self, rel: str) -> str:
        """The relative path as the folder spells it: a/b, never /a/ or ./a."""
        parts = []
        for part in (rel or "").replace("\\", "/").split("/"):
            if part in ("", "."):
                continue
            if part == ".." or "\x00" in part:
                raise FilesError("bad_path")
            parts.append(part)
        return "/".join(parts)

    def path(self, rel: str, *, follow: bool = True) -> str:
        """Where rel is on this machine, refused if it leaves the folder.

        follow=False keeps the last part as it is (a link is the link, not
        what it points at): what a rename, a move or a deletion acts on.
        """
        rel = self.clean(rel)
        full = os.path.join(self.root, rel) if rel else self.root
        if follow:
            real = os.path.realpath(full)
        else:
            head, tail = os.path.split(full)
            real = os.path.join(os.path.realpath(head), tail) if rel else self.root
        if real != self.root and not real.startswith(self.root + os.sep):
            raise FilesError("bad_path")
        return real

    def _dir(self, rel: str) -> str:
        full = self.path(rel)
        if not os.path.isdir(full):
            raise FilesError("not_found", 404)
        return full

    # -- reading ---------------------------------------------------------
    def list(self, rel: str = "") -> list[dict]:
        """The folder's entries, folders first, then by name."""
        full = self._dir(rel)
        entries = []
        try:
            with os.scandir(full) as it:
                for entry in it:
                    if entry.name.startswith(PART_PREFIX) and entry.name.endswith(
                        PART_SUFFIX
                    ):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISLNK(st.st_mode):
                        kind = "link"
                        try:
                            target = os.stat(entry.path)
                            if stat.S_ISDIR(target.st_mode):
                                kind = "dir"
                        except OSError:
                            pass
                    elif stat.S_ISDIR(st.st_mode):
                        kind = "dir"
                    elif stat.S_ISREG(st.st_mode):
                        kind = "file"
                    else:
                        continue
                    entries.append(
                        {
                            "name": entry.name,
                            "kind": kind,
                            "size": st.st_size if kind == "file" else None,
                            "mtime": int(st.st_mtime),
                            "hidden": entry.name.startswith("."),
                        }
                    )
        except OSError as exc:
            raise _translate(exc) from exc
        entries.sort(key=lambda e: (e["kind"] != "dir", e["name"].lower()))
        return entries

    def file(self, rel: str) -> tuple[str, int]:
        """A file to download: where it is and how big."""
        full = self.path(rel)
        try:
            st = os.stat(full)
        except OSError as exc:
            raise _translate(exc) from exc
        if not stat.S_ISREG(st.st_mode):
            raise FilesError("not_a_file")
        return full, st.st_size

    def read(self, rel: str, start: int = 0, end: int | None = None):
        """The bytes of a file, piece by piece, from start up to end."""
        full, size = self.file(rel)
        end = size if end is None else min(end, size)
        try:
            f = open(full, "rb")
        except OSError as exc:
            raise _translate(exc) from exc

        def pieces():
            with f:
                f.seek(start)
                left = end - start
                while left > 0:
                    data = f.read(min(CHUNK, left))
                    if not data:
                        break
                    left -= len(data)
                    yield data

        return pieces()

    def preview(self, rel: str) -> dict:
        """The start of a text file, or why it cannot be shown."""
        full, size = self.file(rel)
        try:
            with open(full, "rb") as f:
                data = f.read(PREVIEW_BYTES)
        except OSError as exc:
            raise _translate(exc) from exc
        if b"\x00" in data[:8192]:
            raise FilesError("binary")
        text = data.decode("utf-8", errors="replace")
        return {"text": text, "size": size, "cut": size > len(data)}

    def zip(self, rels: list[str]):
        """A zip of files and folders, written as it is read: nothing is
        kept whole in memory or on disk. Links are left out."""
        targets = []
        for rel in rels:
            full = self.path(rel, follow=False)
            if not os.path.lexists(full):
                raise FilesError("not_found", 404)
            targets.append(full)

        sink = _Sink()

        def pieces():
            with zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
                for full in targets:
                    base = os.path.dirname(full)
                    for path in _walk(full):
                        arc = os.path.relpath(path, base)
                        if os.path.isdir(path):
                            zf.writestr(zipfile.ZipInfo(arc + "/"), b"")
                            continue
                        try:
                            src = open(path, "rb")
                        except OSError:
                            continue
                        info = zipfile.ZipInfo.from_file(path, arc)
                        with src, zf.open(info, "w", force_zip64=True) as dst:
                            while data := src.read(CHUNK):
                                dst.write(data)
                                if sink.waiting():
                                    yield sink.take()
                        if sink.waiting():
                            yield sink.take()
            if sink._size:
                yield sink.take()

        return pieces()

    # -- writing ---------------------------------------------------------
    def mkdir(self, rel: str, name: str) -> str:
        full = os.path.join(self._dir(rel), valid_name(name))
        try:
            os.mkdir(full)
        except OSError as exc:
            raise _translate(exc) from exc
        return self._rel(full)

    def rename(self, rel: str, name: str) -> str:
        src = self._existing(rel)
        name = valid_name(name)
        dst = os.path.join(os.path.dirname(src), name)
        if os.path.lexists(dst):
            raise FilesError("exists", 409, name=name)
        try:
            os.rename(src, dst)
        except OSError as exc:
            raise _translate(exc) from exc
        return self._rel(dst)

    def move(self, rels: list[str], dest: str) -> list[str]:
        """Into another folder of the same person; nothing is overwritten,
        and a folder never goes into itself."""
        target = self._dir(dest)
        sources = [self._existing(rel) for rel in rels]
        for src in sources:
            dst = os.path.join(target, os.path.basename(src))
            if src == dst:
                continue
            if os.path.isdir(src) and not os.path.islink(src):
                if target == src or target.startswith(src + os.sep):
                    raise FilesError("into_itself")
            if os.path.lexists(dst):
                raise FilesError("exists", 409, name=os.path.basename(src))
        moved = []
        for src in sources:
            dst = os.path.join(target, os.path.basename(src))
            if src == dst:
                continue
            try:
                os.rename(src, dst)
            except OSError as exc:
                raise _translate(exc) from exc
            moved.append(self._rel(dst))
        return moved

    def delete(self, rels: list[str]) -> int:
        """Gone for good: there is no bin and no backup."""
        targets = [self._existing(rel) for rel in rels]
        for full in targets:
            try:
                if os.path.isdir(full) and not os.path.islink(full):
                    shutil.rmtree(full)
                else:
                    os.unlink(full)
            except OSError as exc:
                raise _translate(exc) from exc
        return len(targets)

    def upload(
        self,
        rel: str,
        name: str,
        offset: int,
        pieces,
        *,
        last: bool,
        overwrite: bool = False,
        length: int | None = None,
    ) -> dict:
        """One piece of a file going into folder rel. pieces yields bytes,
        length of them if it is given.

        Answers how much of the file has arrived, and done once it is in
        its place. A piece cut short is kept, and refused as "short" with
        what arrived: the file is never put in place incomplete.
        """
        folder = self._dir(rel)
        name = valid_name(name)
        final = os.path.join(folder, name)
        part = os.path.join(folder, PART_PREFIX + name + PART_SUFFIX)
        if offset < 0:
            raise FilesError("bad_offset")
        if offset == 0:
            if os.path.lexists(final) and not overwrite:
                raise FilesError("exists", 409, name=name)
            if os.path.isdir(final) and not os.path.islink(final):
                raise FilesError("exists", 409, name=name)
            mode = "wb"
        else:
            have = os.path.getsize(part) if os.path.isfile(part) else 0
            if have != offset:
                raise FilesError("bad_offset", 409, received=have)
            mode = "r+b"
        received = offset
        try:
            with open(part, mode) as f:
                f.seek(offset)
                for data in pieces:
                    f.write(data)
                    received += len(data)
                f.flush()
                os.fsync(f.fileno())
        except OSError as exc:
            error = _translate(exc)
            if error.code == "full":
                _remove(part)
            raise error from exc
        if length is not None and received != offset + length:
            raise FilesError("short", 400, received=received)
        if last:
            try:
                os.replace(part, final)
            except OSError as exc:
                raise _translate(exc) from exc
            return {"received": received, "done": True, "path": self._rel(final)}
        return {"received": received, "done": False}

    def abort_upload(self, rel: str, name: str) -> None:
        folder = self._dir(rel)
        _remove(os.path.join(folder, PART_PREFIX + valid_name(name) + PART_SUFFIX))

    # -- helpers ---------------------------------------------------------
    def _existing(self, rel: str) -> str:
        if not self.clean(rel):
            raise FilesError("bad_path")
        full = self.path(rel, follow=False)
        if not os.path.lexists(full):
            raise FilesError("not_found", 404)
        return full

    def _rel(self, full: str) -> str:
        return os.path.relpath(full, self.root)


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _walk(top: str):
    """top and everything under it, folders before what they hold; links
    are not followed and not listed."""
    if os.path.islink(top):
        return
    yield top
    if not os.path.isdir(top):
        return
    for root, dirs, files in os.walk(top, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(root, d)))
        for d in dirs:
            yield os.path.join(root, d)
        for name in sorted(files):
            path = os.path.join(root, name)
            if not os.path.islink(path):
                yield path


class _Sink:
    """Where zipfile writes, emptied by whoever streams the zip."""

    def __init__(self):
        self._parts: list[bytes] = []
        self._size = 0
        self._pos = 0

    def write(self, data) -> int:
        data = bytes(data)
        self._parts.append(data)
        self._size += len(data)
        self._pos += len(data)
        return len(data)

    def tell(self) -> int:
        return self._pos

    def flush(self) -> None:
        pass

    def waiting(self) -> bool:
        return self._size >= CHUNK

    def take(self) -> bytes:
        data = b"".join(self._parts)
        self._parts, self._size = [], 0
        return data
