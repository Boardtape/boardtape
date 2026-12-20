# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Import-dir detection: find audio files that carry a source id in their name.

``[`` and ``]`` are glob metacharacters, so ``glob('*[id].m4a')`` would silently
match the wrong files. Matching is plain string comparison instead.

The import dir is a shared folder, so symlinks in it are never followed: a
planted ``Leak [id].m4a -> /data/...`` or a symlinked uploader directory would
otherwise let an import copy files from outside it. Only the root may be a
symlink.

The scan returns paths, and a path can be swapped for a symlink (or a FIFO)
after the scan. An import therefore opens what it found with
:func:`open_import_file`, which walks from the root again without following
anything, and copies from that fd (:func:`boardtape.storage.atomic.stage_copy_fd`).
"""

from __future__ import annotations

import errno
import logging
import os
import stat
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath

from ...storage.atomic import UnsafePathError

log = logging.getLogger(__name__)

AUDIO_SUFFIXES = (".m4a",)

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC
#: A FIFO swapped in for a file must not block the open (fstat then refuses it).
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC


def _entries(dir_fd: int) -> list[tuple[str, bool]]:
    """``(name, is_dir)`` for the regular files and directories in ``dir_fd``, by name.

    Symlinks and anything else are left out. Entries are classified while
    ``dir_fd`` is still open: where the filesystem doesn't report entry types
    (``DT_UNKNOWN`` on some network and FUSE filesystems), ``DirEntry`` stats the
    name relative to that fd. An entry that can't be classified is skipped.
    """
    found: list[tuple[str, bool]] = []
    with os.scandir(dir_fd) as it:
        for entry in it:
            try:
                if entry.is_dir(follow_symlinks=False):
                    found.append((entry.name, True))
                elif entry.is_file(follow_symlinks=False):
                    found.append((entry.name, False))
            except OSError as exc:
                log.debug("skipping %r: %s", entry.name, exc.strerror or exc)
    found.sort()
    return found


def _files(root: Path) -> Iterator[Path]:
    """Regular, non-hidden files at the top of ``root`` and one directory down.

    Sorted by name at each level; symlinks (to files or directories) are skipped.
    Subdirectories that can't be listed are skipped with a warning; an
    unreadable ``root`` raises.
    """
    if not root.is_dir():
        return
    root_fd = os.open(root, _DIR_FLAGS & ~os.O_NOFOLLOW)  # the root may be a symlink
    try:
        for name, is_dir in _entries(root_fd):
            if is_dir:
                yield from _subdir_files(root, root_fd, name)
            elif not name.startswith("."):
                yield root / name
    finally:
        os.close(root_fd)


def _subdir_files(root: Path, root_fd: int, name: str) -> Iterator[Path]:
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=root_fd)  # O_NOFOLLOW: not swapped for a link
        try:
            entries = _entries(fd)
        finally:
            os.close(fd)
    except OSError as exc:
        log.warning("skipping unreadable directory %r: %s", str(root / name), exc.strerror or exc)
        return
    for entry, is_dir in entries:
        if not is_dir and not entry.startswith("."):
            yield root / name / entry


def _import_parts(root: Path, path: Path | str) -> tuple[str, ...]:
    """``path`` (relative to ``root``, or under it) as names; refuses ``..`` and outside."""
    if ".." in PurePath(path).parts:
        raise UnsafePathError(errno.EINVAL, "'..' is not allowed in an import path", str(path))
    full = os.path.abspath(os.path.join(root, path))
    try:
        parts = Path(full).relative_to(os.path.abspath(root)).parts
    except ValueError:
        raise UnsafePathError(errno.EINVAL, "not inside the import dir", str(path)) from None
    if not parts:
        raise UnsafePathError(errno.EINVAL, "the import dir itself is not a file", str(path))
    return parts


def _open_error(dir_fd: int, name: str, shown: str, exc: OSError) -> OSError:
    """What to raise when opening ``name`` failed: a symlink is unsafe, else name the path."""
    try:
        mode = os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
    except OSError:
        mode = 0
    if stat.S_ISLNK(mode):
        return UnsafePathError(errno.ELOOP, "refusing to follow a symlink in the import dir", shown)
    return type(exc)(exc.errno, exc.strerror, shown)


def open_import_file(root: Path, path: Path | str) -> int:
    """Open a file under the import dir ``root`` for reading; return the fd (caller closes it).

    ``path`` is relative to ``root``, or a path :func:`find_by_source_id` returned.
    Every directory below ``root`` is opened relative to its parent with
    ``O_NOFOLLOW``, and so is the file (with ``O_NONBLOCK``, so a FIFO can't
    hang the open); then the open file must be a regular file. A file swapped
    for a symlink or anything else after the scan is refused with
    :class:`~boardtape.storage.atomic.UnsafePathError`; other failures raise
    ``OSError`` as usual. The returned fd is blocking again.
    """
    parts = _import_parts(root, path)
    shown = "/".join(parts)
    fd = os.open(root, _DIR_FLAGS & ~os.O_NOFOLLOW)  # the root may be a symlink
    try:
        for name in parts[:-1]:
            try:
                child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            except OSError as exc:
                raise _open_error(fd, name, shown, exc) from None
            os.close(fd)
            fd = child
        try:
            leaf = os.open(parts[-1], _FILE_FLAGS, dir_fd=fd)
        except OSError as exc:
            raise _open_error(fd, parts[-1], shown, exc) from None
    finally:
        os.close(fd)
    try:
        if not stat.S_ISREG(os.fstat(leaf).st_mode):
            raise UnsafePathError(errno.EINVAL, "not a regular file in the import dir", shown)
        os.set_blocking(leaf, True)
    except BaseException:
        os.close(leaf)
        raise
    return leaf


@dataclass(frozen=True)
class ScannedFile:
    """A regular file an import scan found, and what it was when the scan saw it.

    ``path`` is relative to the import root. ``device``, ``inode``, ``size`` and
    ``mtime_ns`` let the import job tell the file it opens from one that
    replaced it since (IMP-4).
    """

    path: PurePosixPath
    size: int
    mtime_ns: int
    device: int
    inode: int


def _open_dir(root: Path, parts: tuple[str, ...]) -> int:
    """An fd on ``root``/``parts``: the root may be a symlink, nothing below it may be."""
    shown = "/".join(parts) or "."
    fd = os.open(root, _DIR_FLAGS & ~os.O_NOFOLLOW)
    try:
        for name in parts:
            try:
                child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            except OSError as exc:
                raise _open_error(fd, name, shown, exc) from None
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _scanned(dir_fd: int, name: str, path: PurePosixPath) -> ScannedFile | None:
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError as exc:
        log.debug("skipping %r: %s", str(path), exc.strerror or exc)
        return None
    if not stat.S_ISREG(st.st_mode):
        return None  # swapped for something else since it was listed
    return ScannedFile(path, st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino)


def scan_import_dir(root: Path, directory: PurePath | str = ".") -> list[ScannedFile]:
    """The regular, non-hidden files in ``directory`` of the import root, and one level below.

    ``directory`` is relative to ``root`` (``"."`` for the root itself); it is
    opened from the root one directory at a time without following a link, so
    a directory swapped for a symlink is refused with
    :class:`~boardtape.storage.atomic.UnsafePathError`. Symlinks, special files
    and hidden entries in it are skipped, as :func:`index_by_source_id` skips
    them, and so are hidden directories. A subdirectory that can't be listed is
    skipped with a warning; ``directory`` itself unreadable raises ``OSError``.
    Sorted by path.
    """
    parts = () if PurePath(directory) == PurePath(".") else _import_parts(root, str(directory))
    start = PurePosixPath(*parts)
    found: list[ScannedFile] = []
    fd = _open_dir(root, parts)
    try:
        for name, is_dir in _entries(fd):
            if name.startswith("."):
                continue
            if not is_dir:
                if (file := _scanned(fd, name, start / name)) is not None:
                    found.append(file)
                continue
            try:
                sub = os.open(name, _DIR_FLAGS, dir_fd=fd)
            except OSError as exc:
                log.warning("skipping unreadable directory %r: %s", name, exc.strerror or exc)
                continue
            try:
                for entry, entry_is_dir in _entries(sub):
                    if entry_is_dir or entry.startswith("."):
                        continue
                    if (file := _scanned(sub, entry, start / name / entry)) is not None:
                        found.append(file)
            except OSError as exc:
                log.warning("skipping unreadable directory %r: %s", name, exc.strerror or exc)
            finally:
                os.close(sub)
    finally:
        os.close(fd)
    found.sort(key=lambda file: str(file.path))
    return found


def _normalise(suffixes: str | Iterable[str]) -> tuple[str, ...]:
    return (suffixes,) if isinstance(suffixes, str) else tuple(suffixes)


def _source_ids(name: str, suffixes: tuple[str, ...]) -> set[str]:
    """Every ``id`` for which ``name`` ends with ``[<id>]<suffix>``."""
    ids: set[str] = set()
    for suffix in suffixes:
        if not name.endswith(suffix):
            continue
        stem = name[: len(name) - len(suffix)]
        if not stem.endswith("]"):
            continue
        start = stem.find("[")
        while start != -1:
            ids.add(stem[start + 1 : -1])
            start = stem.find("[", start + 1)
    return ids


def index_by_source_id(
    root: Path, suffixes: str | Iterable[str] = AUDIO_SUFFIXES
) -> dict[str, list[Path]]:
    """Every ``*[<id>]<suffix>`` under ``root`` in one pass, by id.

    Same files, order and rules as :func:`find_by_source_id` (an id can match
    several files, e.g. one per uploader), so an import over many ids scans the
    tree once instead of once per id.
    """
    wanted = _normalise(suffixes)
    index: dict[str, list[Path]] = {}
    for path in _files(root):
        for source_id in _source_ids(path.name, wanted):
            index.setdefault(source_id, []).append(path)
    return index


def find_by_source_id(
    root: Path, source_id: str, suffixes: str | Iterable[str] = AUDIO_SUFFIXES
) -> list[Path]:
    """Find ``*[<id>]<suffix>`` under ``root`` (top level and one uploader level).

    ``suffixes`` may be a single suffix (``".m4a"``) or several. Symlinks are
    skipped. Subdirectories that can't be listed are skipped with a warning; an
    unreadable ``root`` raises. For many ids, use :func:`index_by_source_id`.
    """
    wanted = tuple(f"[{source_id}]{suffix}" for suffix in _normalise(suffixes))
    return [path for path in _files(root) if path.name.endswith(wanted)]
