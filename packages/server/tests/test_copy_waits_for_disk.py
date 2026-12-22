# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A whole-file copy waits for the disk as it goes, not only at the end (PRD-0001 PERF-5).

A page that is being written to disk cannot be freed, and a copy at memory speed
onto a slower disk can fill a container's memory with such pages until the
kernel kills a process. So every copy of a recording waits for the disk every
:data:`~boardtape.storage.atomic.COPY_FLUSH_BYTES`. The memory itself is checked
in CI by ``.github/scripts/larger-than-memory.sh``; these tests check the copies.
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import sys
from pathlib import Path

import pytest

from boardtape.renditions.tags import ALBUM, apply_tags
from boardtape.storage import atomic
from boardtape.storage.atomic import copy_fd, copy_file, stage_copy_fd

WINDOW = 64 * 1024


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Make the window small, and record each wait for the disk as the fd's size then."""
    monkeypatch.setattr(atomic, "COPY_FLUSH_BYTES", WINDOW)
    monkeypatch.setattr(atomic, "_COPY_CHUNK", 16 * 1024)
    seen: list[int] = []
    monkeypatch.setattr(atomic, "_datasync", lambda fd: seen.append(os.fstat(fd).st_size))
    return seen


def _data(size: int) -> bytes:
    return bytes(i % 251 for i in range(size))


@pytest.mark.parametrize("size", [0, 1, WINDOW - 1, WINDOW, 3 * WINDOW + 5])
def test_copy_fd_copies_every_byte_and_waits_once_a_window(
    tmp_path: Path, waits: list[int], size: int
):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.write_bytes(_data(size))
    digest = hashlib.sha256()
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        assert copy_fd(fin.fileno(), fout.fileno(), on_chunk=digest.update) == size
    assert dst.read_bytes() == src.read_bytes()
    assert digest.hexdigest() == hashlib.sha256(src.read_bytes()).hexdigest()
    assert waits == [WINDOW * n for n in range(1, size // WINDOW + 1)]


def test_copy_fd_drops_each_part_from_the_cache_once_it_is_on_disk(
    tmp_path: Path, waits: list[int], monkeypatch: pytest.MonkeyPatch
):
    if sys.platform != "linux":
        pytest.skip("posix_fadvise is Linux's")
    advice: list[tuple[int, int, int]] = []
    monkeypatch.setattr(os, "posix_fadvise", lambda fd, off, n, how: advice.append((off, n, how)))
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.write_bytes(_data(2 * WINDOW + 7))
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        fout.write(b"head")
        fout.flush()
        copy_fd(fin.fileno(), fout.fileno())
    dropped = os.POSIX_FADV_DONTNEED
    assert advice == [(4, WINDOW, dropped), (4 + WINDOW, WINDOW, dropped)]
    assert dst.read_bytes() == b"head" + src.read_bytes()


def test_a_filesystem_that_cannot_sync_still_gets_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(atomic, "COPY_FLUSH_BYTES", WINDOW)

    def unsupported(_fd: int) -> None:
        raise OSError(errno.EINVAL, "Invalid argument")

    monkeypatch.setattr(atomic, "_datasync", unsupported)
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.write_bytes(_data(3 * WINDOW))
    copy_file(src, dst)
    assert dst.read_bytes() == src.read_bytes()


def test_a_disk_error_while_waiting_is_raised(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(atomic, "COPY_FLUSH_BYTES", WINDOW)

    def failed(_fd: int) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(atomic, "_datasync", failed)
    src = tmp_path / "src"
    src.write_bytes(_data(2 * WINDOW))
    with pytest.raises(OSError, match="Input/output error"):
        copy_file(src, tmp_path / "dst")


def test_copy_file_keeps_shutil_copyfiles_meaning(tmp_path: Path):
    src = tmp_path / "src"
    src.write_bytes(b"audio")
    link = tmp_path / "link"
    link.symlink_to(src)
    copy_file(link, tmp_path / "copied-link")
    assert os.readlink(tmp_path / "copied-link") == str(src)  # copied as a link, not followed
    with pytest.raises(shutil.SameFileError):
        copy_file(src, link)
    assert src.read_bytes() == b"audio"


def test_the_library_copy_waits_for_the_disk(tmp_path: Path, waits: list[int]):
    lib = tmp_path / "lib"
    lib.mkdir()
    src = tmp_path / "Set.m4a"
    src.write_bytes(_data(2 * WINDOW + 1))
    fd = os.open(src, os.O_RDONLY)
    try:
        stage_copy_fd(fd, lib / "A" / "Set.m4a", root=lib)
    finally:
        os.close(fd)
    assert waits == [WINDOW, 2 * WINDOW]
    assert (lib / "A" / "Set.m4a").read_bytes() == src.read_bytes()


def test_the_tags_copy_waits_for_the_disk(
    tiny_m4a: Path, tmp_path: Path, waits: list[int], monkeypatch: pytest.MonkeyPatch
):
    window = 4 * 1024  # the recording is a few tens of KiB
    monkeypatch.setattr(atomic, "COPY_FLUSH_BYTES", window)
    monkeypatch.setattr(atomic, "_COPY_CHUNK", 1024)
    work = tmp_path / "Synthetic.m4a"
    shutil.copyfile(tiny_m4a, work)
    apply_tags(work, {ALBUM: "Synthetic Album"})
    assert os.path.getsize(tiny_m4a) >= 2 * window
    assert waits[:2] == [window, 2 * window]
