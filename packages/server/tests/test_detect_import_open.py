# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Import-dir scanning on filesystems without entry types, and opening what was found.

The scan returns paths; by the time an import copies one, it may have been
swapped for a symlink or a FIFO. :func:`open_import_file` walks from the root
again without following anything, and the copy reads from that fd.
"""

import errno
import os
import signal
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from boardtape.builtin.storage_local.detect import (
    find_by_source_id,
    index_by_source_id,
    open_import_file,
)
from boardtape.storage.atomic import UnsafePathError, stage_copy_fd


@pytest.fixture
def imports(tmp_path: Path) -> Path:
    root = tmp_path / "import"
    (root / "Uploader").mkdir(parents=True)
    (root / "Uploader" / "Set [SyntheticZ9].m4a").write_bytes(b"audio")
    (root / "Loose [SyntheticZ9].m4a").write_bytes(b"loose")
    return root


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    secret = tmp_path / "data" / "boardtape.db"
    secret.parent.mkdir()
    secret.write_bytes(b"secret")
    return secret


@contextmanager
def _deadline(seconds: int = 5) -> Iterator[None]:
    """Fail instead of hanging forever if something blocks (a FIFO open or read)."""

    def expire(*_a):
        raise TimeoutError("blocked")

    old = signal.signal(signal.SIGALRM, expire)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


# ---- scanning where readdir doesn't say what an entry is ---------------------------


class _UnknownTypeEntry:
    """A DirEntry on a filesystem that reports DT_UNKNOWN: every type check stats."""

    def __init__(self, entry: os.DirEntry, dir_fd: int):
        self.name = entry.name
        self._dir_fd = dir_fd

    def _mode(self, follow_symlinks: bool) -> int:
        return os.stat(self.name, dir_fd=self._dir_fd, follow_symlinks=follow_symlinks).st_mode

    def is_dir(self, *, follow_symlinks: bool = True) -> bool:
        return stat.S_ISDIR(self._mode(follow_symlinks))

    def is_file(self, *, follow_symlinks: bool = True) -> bool:
        return stat.S_ISREG(self._mode(follow_symlinks))

    def is_symlink(self) -> bool:
        return stat.S_ISLNK(self._mode(False))


class _UnknownTypeScandir:
    def __init__(self, dir_fd: int, real):
        self._it = real(dir_fd)
        self._dir_fd = dir_fd

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._it.close()

    def __iter__(self):
        return (_UnknownTypeEntry(e, self._dir_fd) for e in self._it)


def test_entries_are_classified_while_the_directory_is_open(
    imports: Path, monkeypatch: pytest.MonkeyPatch
):
    """With DT_UNKNOWN, is_file() stats relative to the directory fd: it must still be open."""
    real_scandir = os.scandir
    monkeypatch.setattr(os, "scandir", lambda fd: _UnknownTypeScandir(fd, real_scandir))
    expected = [imports / "Loose [SyntheticZ9].m4a", imports / "Uploader" / "Set [SyntheticZ9].m4a"]
    assert find_by_source_id(imports, "SyntheticZ9") == expected
    assert index_by_source_id(imports) == {"SyntheticZ9": expected}


def test_an_entry_that_cannot_be_classified_is_skipped(
    imports: Path, monkeypatch: pytest.MonkeyPatch
):
    real_scandir = os.scandir

    class Flaky(_UnknownTypeEntry):
        def _mode(self, follow_symlinks: bool) -> int:
            if self.name.startswith("Loose"):
                raise OSError(errno.EIO, "I/O error")
            return super()._mode(follow_symlinks)

    class FlakyScandir(_UnknownTypeScandir):
        def __iter__(self):
            return (Flaky(e, self._dir_fd) for e in self._it)

    monkeypatch.setattr(os, "scandir", lambda fd: FlakyScandir(fd, real_scandir))
    assert find_by_source_id(imports, "SyntheticZ9") == [
        imports / "Uploader" / "Set [SyntheticZ9].m4a"
    ]


# ---- opening what the scan found ------------------------------------------------------


def _read_all(fd: int) -> bytes:
    chunks = []
    while chunk := os.read(fd, 65536):
        chunks.append(chunk)
    return b"".join(chunks)


@pytest.mark.parametrize("how", ["relative", "found"])
def test_open_import_file_opens_a_found_file(imports: Path, how: str):
    (found,) = find_by_source_id(imports, "SyntheticZ9")[1:]
    path = found.relative_to(imports) if how == "relative" else found
    fd = open_import_file(imports, path)
    try:
        assert os.get_blocking(fd)
        assert _read_all(fd) == b"audio"
    finally:
        os.close(fd)


def test_a_symlinked_root_is_fine(imports: Path, tmp_path: Path):
    link = tmp_path / "import-link"
    link.symlink_to(imports, target_is_directory=True)
    fd = open_import_file(link, "Uploader/Set [SyntheticZ9].m4a")
    os.close(fd)


def test_a_file_swapped_for_a_symlink_after_the_scan_is_refused(imports: Path, outside: Path):
    (found,) = find_by_source_id(imports, "SyntheticZ9")[1:]
    found.unlink()
    found.symlink_to(outside)
    with pytest.raises(UnsafePathError, match="symlink") as info:
        open_import_file(imports, found)
    assert info.value.errno == errno.ELOOP
    assert info.value.filename == "Uploader/Set [SyntheticZ9].m4a"


def test_a_file_swapped_for_a_fifo_is_refused_without_blocking(imports: Path):
    (found,) = find_by_source_id(imports, "SyntheticZ9")[1:]
    found.unlink()
    os.mkfifo(found)
    with _deadline(), pytest.raises(UnsafePathError, match="not a regular file"):
        open_import_file(imports, found)


def test_a_file_swapped_for_a_symlink_to_a_fifo_is_refused(imports: Path, tmp_path: Path):
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    (found,) = find_by_source_id(imports, "SyntheticZ9")[1:]
    found.unlink()
    found.symlink_to(fifo)
    with _deadline(), pytest.raises(UnsafePathError, match="symlink"):
        open_import_file(imports, found)


def test_an_uploader_dir_swapped_for_a_symlink_is_refused(imports: Path, outside: Path):
    (found,) = find_by_source_id(imports, "SyntheticZ9")[1:]
    (outside.parent / found.name).write_bytes(b"secret")
    (imports / "Uploader").rename(imports / "moved")
    (imports / "Uploader").symlink_to(outside.parent, target_is_directory=True)
    with pytest.raises(UnsafePathError, match="symlink"):
        open_import_file(imports, found)


@pytest.mark.parametrize("path", ["../data/boardtape.db", "Uploader/../../data/boardtape.db"])
def test_dot_dot_is_refused(imports: Path, outside: Path, path: str):
    with pytest.raises(UnsafePathError, match=r"'\.\.'"):
        open_import_file(imports, path)


def test_a_path_outside_the_import_dir_is_refused(imports: Path, outside: Path):
    with pytest.raises(UnsafePathError, match="not inside"):
        open_import_file(imports, outside)


def test_the_import_dir_itself_is_not_a_file(imports: Path):
    with pytest.raises(UnsafePathError):
        open_import_file(imports, ".")


def test_a_missing_file_names_the_relative_path(imports: Path):
    with pytest.raises(FileNotFoundError) as info:
        open_import_file(imports, "Uploader/Gone [SyntheticZ9].m4a")
    assert info.value.filename == "Uploader/Gone [SyntheticZ9].m4a"


def test_a_directory_is_not_a_file(imports: Path):
    with pytest.raises(UnsafePathError, match="not a regular file"):
        open_import_file(imports, "Uploader")


def test_no_fd_is_left_open_on_failure(imports: Path, outside: Path):
    fd_dir = "/proc/self/fd" if Path("/proc/self/fd").is_dir() else "/dev/fd"
    before = len(os.listdir(fd_dir))
    (imports / "Uploader" / "Link [x].m4a").symlink_to(outside)
    os.mkfifo(imports / "Uploader" / "Fifo [x].m4a")
    for path in ("Uploader/Link [x].m4a", "Uploader/Fifo [x].m4a", "Uploader/Gone", "Uploader"):
        with pytest.raises(OSError):
            open_import_file(imports, path)
    assert len(os.listdir(fd_dir)) == before


def test_the_import_copies_the_file_it_opened(imports: Path, outside: Path, tmp_path: Path):
    """Phase 1 import: scan, open, then copy from the fd; a later swap changes nothing."""
    library = tmp_path / "library"
    library.mkdir()
    (found,) = find_by_source_id(imports, "SyntheticZ9")[1:]
    fd = open_import_file(imports, found)
    try:
        found.unlink()
        found.symlink_to(outside)
        stage_copy_fd(fd, library / "Artist" / "Set.m4a", root=library)
    finally:
        os.close(fd)
    assert (library / "Artist" / "Set.m4a").read_bytes() == b"audio"
