# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The pipeline's own files: working copies and renders, and uploaded artwork.

Each job runs in its private ``work_dir/job-<id>``, which the worker removes
once the job has finished. What must outlast a job lives beside them, under
``work_dir/media/recording-<id>/``, one folder per recording, made ``0700``:

- ``audio.<ext>``, the **working copy**: the source audio as downloaded, never
  changed afterwards. ``recordings.working_copy`` holds its path relative to
  ``work_dir`` and ``recordings.working_copy_hash`` its content hash (REC-6).
- ``thumbnail``, the source's thumbnail as the download fetched it, if it did.
- ``render/``, the files the render job made for the publish job: each named
  ``<rendition>-<hash>.<ext>`` from its content, so a name never stands for
  two contents. The publish job removes them, and the folder, once it has
  succeeded; a failed publish leaves them for its retry (REC-6).

The image an operator uploads as a performance's artwork (PUB-3) is not in
the work directory: a working copy can be downloaded again, but the upload is
the only copy of what the operator gave, and an operator may put the work
directory on a scratch disk or leave it out of a backup. So it lives in the
data directory, in ``data_dir/artwork/performance-<id>/``, made ``0700``, as
``artwork-<first 16 hex digits of its hash>``, the bytes as uploaded.
``performances.artwork`` holds its path relative to ``data_dir`` and
``performances.artwork_hash`` its content hash (revision ``0008``). It outlasts
every publish, as the working copy does; purging the performance removes the
folder (REC-8, work package 6.6).

Every file appears by a rename, so none is ever seen half written under its
final name. Paths are built from integer ids and fixed names only: no value
from a source, a tracklist or a person reaches them (SEC-8). A path read back
from the database is checked to stay inside ``work_dir`` (or ``data_dir``), and a file a plugin
returns is checked to be a regular file inside the job's own directory.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import stat
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Final

from ..private_files import make_private_dir
from ..storage.atomic import fsync_dir, make_tmp_sibling
from .errors import UnsafeMediaPath

__all__ = [
    "ARTWORK_DIR",
    "ARTWORK_PREFIX",
    "MEDIA_DIR",
    "empty_dir",
    "file_in_job",
    "file_in_work_dir",
    "move_into",
    "performance_dir",
    "recording_dir",
    "relative",
    "remove_artwork",
    "remove_files",
    "sha256_bytes",
    "sha256_file",
    "store_artwork",
]

#: The folder in ``work_dir`` that holds every recording's folder.
MEDIA_DIR: Final = "media"
#: The folder in ``data_dir`` that holds every performance's uploaded artwork.
ARTWORK_DIR: Final = "artwork"
#: The start of an uploaded artwork's name in its performance's folder.
ARTWORK_PREFIX: Final = "artwork-"

_CHUNK = 1024 * 1024
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


def recording_dir(work_dir: Path, recording_id: int) -> Path:
    """The recording's folder in ``work_dir``, made ``0700`` if it is missing."""
    path = work_dir / MEDIA_DIR / f"recording-{int(recording_id)}"
    make_private_dir(path)
    return path


def performance_dir(data_dir: Path, performance_id: int, *, make: bool = True) -> Path:
    """The performance's artwork folder in ``data_dir``, made ``0700`` if missing and ``make``."""
    path = data_dir / ARTWORK_DIR / f"performance-{int(performance_id)}"
    if make:
        make_private_dir(path)
    return path


def store_artwork(data_dir: Path, performance_id: int, data: bytes, digest: str) -> str:
    """Put an uploaded artwork in the performance's folder; its path relative to ``data_dir``.

    ``digest`` is ``data``'s ``sha256:`` hash. The bytes are written to a hidden
    sibling, flushed to disk and renamed to ``artwork-<hash>``, so the file is
    never seen half written under its name. Every other artwork in the folder
    is removed: call it while the performance's row is locked, so that no other
    upload is between storing its file and recording it.
    """
    folder = performance_dir(data_dir, performance_id)
    final = folder / f"{ARTWORK_PREFIX}{digest.removeprefix('sha256:')[:16]}"
    tmp = make_tmp_sibling(final)
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, final)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        raise
    fsync_dir(folder)
    remove_artwork(data_dir, performance_id, keep=final.name)
    return relative(data_dir, final)


def remove_artwork(data_dir: Path, performance_id: int, *, keep: str | None = None) -> None:
    """Remove the performance's uploaded artwork files, but ``keep``; never through a link."""
    folder = performance_dir(data_dir, performance_id, make=False)
    if not folder.is_dir():
        return
    for entry in os.scandir(folder):
        if entry.name.startswith(ARTWORK_PREFIX) and entry.name != keep:
            with contextlib.suppress(FileNotFoundError, IsADirectoryError, PermissionError):
                if not entry.is_dir(follow_symlinks=False):
                    os.unlink(entry.path)


def relative(work_dir: Path, path: Path) -> str:
    """``path`` relative to ``work_dir``, with ``/`` between folders, as the database keeps it."""
    return path.relative_to(work_dir).as_posix()


def file_in_work_dir(work_dir: Path, stored: str) -> Path:
    """The path a stored relative path names, refused if it would leave ``work_dir``."""
    parts = PurePosixPath(stored).parts
    if not parts or PurePosixPath(stored).is_absolute() or ".." in parts or "\\" in stored:
        raise UnsafeMediaPath(
            "A stored path in the work directory is not a plain relative path.",
            hint="Download the recording again.",
        )
    return work_dir.joinpath(*parts)


def file_in_job(job_dir: Path, path: Path, what: str) -> Path:
    """``path``, which a plugin returned, if it is a regular file inside ``job_dir`` (SEC-8).

    Refuses a symbolic link, anything but a regular file, and a path that
    leads outside ``job_dir`` by ``..`` or through a linked folder.
    """
    refusal = UnsafeMediaPath(
        f"The source plugin returned a {what} that is not a file in the job's work directory.",
        hint="This is a bug in the source plugin: report it to its authors.",
    )
    candidate = path if path.is_absolute() else job_dir / path
    try:
        st = os.lstat(candidate)
        real = candidate.resolve(strict=True)
        inside = real.is_relative_to(job_dir.resolve(strict=True))
    except (OSError, RuntimeError, ValueError):
        raise refusal from None
    if not stat.S_ISREG(st.st_mode) or not inside:
        raise refusal
    return real


def sha256_file(path: Path) -> str:
    """``sha256:`` and the hex SHA-256 of the regular file at ``path``; never through a link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | _CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", str(path))
        digest = hashlib.sha256()
        while chunk := os.read(fd, _CHUNK):
            digest.update(chunk)
    finally:
        os.close(fd)
    return "sha256:" + digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    """``sha256:`` and the hex SHA-256 of ``data``, as ``sha256_file`` gives a file's."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def empty_dir(path: Path) -> None:
    """Remove everything inside ``path``, which stays; links are removed, never followed."""
    if not path.is_dir():
        return
    for entry in os.scandir(path):
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path, ignore_errors=True)
        else:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(entry.path)


def remove_files(paths: Iterable[Path]) -> None:
    """Remove each file, then each folder it was in that is left empty; never through a link."""
    folders: set[Path] = set()
    for path in paths:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        folders.add(path.parent)
    for folder in folders:
        with contextlib.suppress(OSError):  # not empty: a later render's files are in it
            folder.rmdir()


def move_into(src: Path, dest: Path) -> None:
    """Put ``src`` at ``dest`` by a rename, replacing what was there, and make it durable.

    Within one filesystem this is one ``os.replace``. If ``dest`` is on another
    one, ``src`` is copied to a hidden sibling of ``dest`` first, then renamed,
    so ``dest`` is never seen half written either way.
    """
    try:
        os.replace(src, dest)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        tmp = make_tmp_sibling(dest)
        try:
            shutil.copyfile(src, tmp, follow_symlinks=False)
            with open(tmp, "rb+") as fh:
                os.fsync(fh.fileno())
            os.replace(tmp, dest)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                tmp.unlink()
            raise
        src.unlink()
    fsync_dir(dest.parent)
