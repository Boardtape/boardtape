# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Filesystem helpers: atomic writes and moves.

Library files only ever appear by an atomic rename within one directory, and
only when their content changed (ADR-0001). Temp files are hidden, suffixed with
``.boardtape-tmp`` (so media servers and Samba veto rules skip them), created
with an unpredictable name and ``O_EXCL | O_NOFOLLOW`` (so a planted symlink is
never followed), fsynced, and renamed into place; the directory is fsynced after.

Every helper that writes into the library takes the library ``root`` and walks
from it to the destination one directory at a time, relative to the parent's
file descriptor and with ``O_NOFOLLOW``: a symlinked directory planted anywhere
below the root is refused (:class:`UnsafePathError`), never followed. The root
itself may be a symlink (libraries are often mounted that way) and must exist;
it is never created, so an unmounted volume is not silently filled. Destinations
are checked lexically: they must lie under ``root`` as spelled and contain no
``..``.

The prototype's ``file_lock`` (flock) is gone: Boardtape serialises work with
database job leases instead (ADR-0002), so these helpers assume one writer per
destination.

Write failures inside the library raise :class:`LibraryWriteError`, an
``OSError`` that keeps the errno (and the built-in subclass, such as
``PermissionError``) and names the library-relative destination instead of a
temp file.

Case-insensitive filesystems (vfat, exFAT, APFS and HFS+ by default, most SMB
shares) treat ``case.CUE`` and ``Case.cue`` as one name: writing ``Case.cue``
replaces the existing file but keeps its old spelling, and :func:`move_into`
counts a name that differs only in case as taken. Layouts should not rely on
case alone to tell two files apart, and :func:`check_place` refuses a name that
differs from an existing one only in case, on every filesystem (ADR-0020).

**Whose temp file it is** (PUB-10, ADR-0020). Inside :func:`staging_as`, every
temp file this module creates carries its owner in its name:
``.<name>.<random>.<owner>.boardtape-tmp``. The worker makes each job attempt
the owner, by its lease (``boardtape.jobs.backend.staging_tag``), so the staging
sweep (``boardtape.pipeline.sweep``) can tell a temp file a running job still
writes from one a dead attempt left. :func:`find_staged` lists the temp files
under a root with their owners, and :func:`remove_staged` removes the ones the
sweep chose. A temp file made outside :func:`staging_as` has no owner and is
removed only once it is old (:func:`sweep_stale_tmp`).
"""

from __future__ import annotations

import contextlib
import contextvars
import ctypes
import errno
import functools
import hashlib
import logging
import os
import re
import secrets
import shutil
import stat
import sys
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)

TMP_SUFFIX = ".boardtape-tmp"
#: Mode for files that don't exist yet (an existing file may keep its own mode,
#: see :func:`safe_target_mode`).
DEFAULT_MODE = 0o644
#: How much of the final name a temp name keeps. ``.<name>.<random>.<owner>.boardtape-tmp``
#: adds at most 65 bytes, so a valid 191..255-byte name could not be staged in full.
TMP_NAME_BYTES = 100
#: What an owner (:func:`staging_as`) may look like: lower-case letters, digits
#: and ``-``, starting with a digit, at most :data:`OWNER_MAX_BYTES`. A temp
#: name's random part has no ``-``, so an owner is never mistaken for one.
OWNER_PATTERN = re.compile(r"[0-9][0-9a-z]*-[0-9a-z-]+")
OWNER_MAX_BYTES = 40
#: The longest file name (in bytes) on the filesystems Boardtape supports.
NAME_MAX_BYTES = 255

_TMP_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789_"  # one case: SMB/APFS fold case
_TMP_RANDOM_CHARS = 8
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | _CLOEXEC
_TMP_FLAGS = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC
#: fsync errors that only mean "not supported here" (some network and FUSE
#: filesystems, and directories on some kernels). Anything else, EIO above all,
#: means the data may not be on disk and is raised.
_FSYNC_UNSUPPORTED = frozenset({errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EBADF})
#: link(2) errors that mean "no hard links here": FAT/exFAT (EPERM), SMB via cifs
#: (EACCES on a vfat share, EOPNOTSUPP), some FUSE filesystems (ENOSYS).
_NO_HARD_LINKS = frozenset(
    {errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK, errno.ENOSYS}
)
#: Errors from a no-replace rename that mean "this filesystem can't do that".
_NO_NOREPLACE = frozenset({errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP})


class UnsafePathError(OSError):
    """A library path outside the root, with ``..``, or through a symlinked directory."""


class LibraryWriteError(OSError):
    """Writing into the library failed; ``str()`` names the library-relative destination.

    ``errno`` is the original one, ``filename`` is the library-relative path,
    ``reason`` is why, as the end of the message says it (``permission denied``),
    ``hint`` says what to check (or is ``None``). The original error is the
    ``__cause__``. Raised as a subclass of the original built-in class too, so
    ``except PermissionError`` and ``except FileNotFoundError`` still match.
    """

    reason: str = ""
    hint: str | None = None

    def __str__(self) -> str:
        return self.strerror or super().__str__()


_HINTS = {
    errno.EROFS: "Is the library mounted read-only?",
    errno.ENOSPC: "Free some space on the library volume.",
    errno.EDQUOT: "The library volume's quota is used up.",
    errno.EACCES: "Check that the Boardtape user can write to the library.",
    errno.EPERM: "Check that the Boardtape user can write to the library.",
}


@functools.cache
def _library_error_class(base: type[OSError]) -> type[LibraryWriteError]:
    if base is OSError or base.__module__ != "builtins":
        return LibraryWriteError
    return type("LibraryWriteError", (LibraryWriteError, base), {"__module__": __name__})


def _show(text: str) -> str:
    """A path for a one-line message: as is when printable, else its repr()."""
    return text if text.isprintable() else repr(text)


def _reason(exc: OSError) -> str:
    text = exc.strerror or str(exc) or type(exc).__name__
    if text[1:2].islower():  # "Read-only file system" -> "read-only ...", not "I/O" -> "i/O"
        text = text[0].lower() + text[1:]
    return text


def _relative(root: Path, path: Path) -> str:
    try:
        parts = _library_parts(root, path)
    except UnsafePathError:
        return Path(path).name
    return "/".join(parts) or "."


@contextlib.contextmanager
def _library_errors(action: str, root: Path, dest: Path) -> Iterator[None]:
    """Re-raise an ``OSError`` as a :class:`LibraryWriteError` naming ``dest``.

    Wraps whole operations, so every cleanup has already run when it fires.
    """
    try:
        yield
    except (UnsafePathError, LibraryWriteError):
        raise
    except OSError as exc:
        rel = _show(_relative(root, dest))
        reason, hint = _reason(exc), _HINTS.get(exc.errno) if exc.errno is not None else None
        if isinstance(exc, FileNotFoundError) and not os.path.isdir(root):
            reason = f"the library root {_show(str(root))} does not exist"
            hint = "Is the library volume mounted?"
        err = _library_error_class(type(exc))(exc.errno, f"cannot {action} {rel}: {reason}")
        err.filename = rel
        err.reason = reason
        err.hint = hint
        raise err from exc


# ---- walking the library without following symlinks --------------------------------


def _library_parts(root: Path, path: Path) -> tuple[str, ...]:
    """``path`` relative to ``root``, as names; refuses ``..`` and anything outside."""
    if ".." in Path(path).parts:
        raise UnsafePathError(errno.EINVAL, "'..' is not allowed in a library path", str(path))
    try:
        return Path(os.path.abspath(path)).relative_to(os.path.abspath(root)).parts
    except ValueError:
        raise UnsafePathError(
            errno.EINVAL, f"not inside the library root {str(root)!r}", str(path)
        ) from None


def _refuse_symlink(dir_fd: int, name: str, shown: Path) -> None:
    """Raise :class:`UnsafePathError` if ``name`` is a symlink (the caller re-raises otherwise)."""
    try:
        mode = os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
    except OSError:
        return
    if stat.S_ISLNK(mode):
        raise UnsafePathError(
            errno.ELOOP, "refusing to follow a symlink inside the library", str(shown)
        )


def _open_subdir(dir_fd: int, name: str, shown: Path, *, create: bool) -> int:
    """Open directory ``name`` below ``dir_fd`` (never through a symlink), maybe creating it."""
    try:
        return os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=dir_fd)
    except FileNotFoundError:
        if not create:
            raise
    except OSError:  # a symlink: ENOTDIR on Linux and macOS (ELOOP on some other systems)
        _refuse_symlink(dir_fd, name, shown)
        raise
    with contextlib.suppress(FileExistsError):  # lost a race with another mkdir
        os.mkdir(name, dir_fd=dir_fd)
    try:
        return os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=dir_fd)
    except OSError:
        _refuse_symlink(dir_fd, name, shown)
        raise


def _open_library_dir(root: Path, parts: tuple[str, ...], *, create: bool) -> int:
    """An fd for ``root/parts...``; only ``root`` itself may be a symlink."""
    fd = os.open(root, _DIR_FLAGS)
    shown = Path(root)
    try:
        for name in parts:
            shown /= name
            child = _open_subdir(fd, name, shown, create=create)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextlib.contextmanager
def _library_parent(root: Path, path: Path, *, create: bool) -> Iterator[tuple[int, str]]:
    """Yield ``(fd of path's directory, path's name)``; the fd is closed afterwards."""
    parts = _library_parts(root, path)
    if not parts:
        raise UnsafePathError(errno.EINVAL, "the library root itself is not a file", str(path))
    fd = _open_library_dir(root, parts[:-1], create=create)
    try:
        yield fd, parts[-1]
    finally:
        os.close(fd)


def _fsync_fd(fd: int) -> None:
    """fsync, ignoring only "not supported here"; EIO and the like are raised."""
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in _FSYNC_UNSUPPORTED:
            raise


# ---- temp files ---------------------------------------------------------------------


def _cut_utf8(name: str, limit: int) -> str:
    """``name`` cut to at most ``limit`` bytes, never inside a UTF-8 character."""
    raw = name.encode("utf-8", "surrogateescape")
    if len(raw) <= limit:
        return name
    cut = limit
    while cut > 0 and raw[cut] & 0xC0 == 0x80:  # a continuation byte: back up to its start
        cut -= 1
    return raw[:cut].decode("utf-8", "surrogateescape")


def _tmp_prefix(name: str) -> str:
    """``.<name>.``, the name cut to :data:`TMP_NAME_BYTES` on a UTF-8 boundary."""
    return f".{_cut_utf8(name, TMP_NAME_BYTES)}."


#: Who owns the temp files created now (see :func:`staging_as`); ``None``: nobody.
_owner: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "boardtape_staging_owner", default=None
)


def _check_owner(owner: str) -> str:
    if not (
        isinstance(owner, str) and len(owner) <= OWNER_MAX_BYTES and OWNER_PATTERN.fullmatch(owner)
    ):
        raise ValueError(f"not a staging owner: {owner!r}")
    return owner


@contextlib.contextmanager
def staging_as(owner: str | None) -> Iterator[None]:
    """Name ``owner`` in every temp file created inside the block (``None``: nobody).

    The owner is kept in a context variable, so it reaches what the block runs
    in another task or through ``asyncio.to_thread``, which copy the context,
    and nothing else. ``owner`` must match :data:`OWNER_PATTERN`.
    """
    token = _owner.set(None if owner is None else _check_owner(owner))
    try:
        yield
    finally:
        _owner.reset(token)


def tmp_owner(name: str) -> str | None:
    """The owner a temp file's name carries, or ``None`` (no owner, or not a temp name)."""
    if not (name.startswith(".") and name.endswith(TMP_SUFFIX)):
        return None
    last = name[: -len(TMP_SUFFIX)].rpartition(".")[2]
    if len(last) <= OWNER_MAX_BYTES and OWNER_PATTERN.fullmatch(last):
        return last
    return None


def _create_tmp(dir_fd: int, name: str) -> tuple[int, str]:
    """Create a new, empty, 0600 temp file for ``name`` in ``dir_fd``: ``(fd, tmp name)``."""
    prefix = _tmp_prefix(name)
    owner = _owner.get()
    suffix = TMP_SUFFIX if owner is None else f".{owner}{TMP_SUFFIX}"
    for _ in range(100):
        rand = "".join(secrets.choice(_TMP_ALPHABET) for _ in range(_TMP_RANDOM_CHARS))
        tmp = f"{prefix}{rand}{suffix}"
        try:
            return os.open(tmp, _TMP_FLAGS, 0o600, dir_fd=dir_fd), tmp
        except FileExistsError:
            continue
    raise FileExistsError(errno.EEXIST, "no free temp name", name)


def make_tmp_sibling(path: Path) -> Path:
    """Create an empty hidden temp file next to ``path`` and return its name.

    For a job's own working copy, never a library path (those go through the
    root-checked helpers below). Same directory, so the final rename never
    crosses a filesystem; the name is random and the file is created with
    ``O_EXCL | O_NOFOLLOW``, so nothing planted next to it can redirect the write.
    """
    dir_fd = os.open(path.parent, _DIR_FLAGS)
    try:
        fd, tmp = _create_tmp(dir_fd, path.name)
    finally:
        os.close(dir_fd)
    os.close(fd)
    return path.parent / tmp


def safe_target_mode(st: os.stat_result | None) -> int:
    """The mode for a file that replaces one with stat result ``st`` (``None``: no file).

    An existing regular file owned by this process's user keeps its permission
    bits, without setuid, setgid or sticky. Anything else (a file planted by
    another user, a FIFO, a directory, nothing) gets :data:`DEFAULT_MODE`, so a
    planted file can't lend its mode to what replaces it.
    """
    if st is None or not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
        return DEFAULT_MODE
    return stat.S_IMODE(st.st_mode) & 0o777


def _target_mode(dir_fd: int, name: str, mode: int | None) -> int:
    if mode is not None:
        return mode
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return DEFAULT_MODE
    return safe_target_mode(st)


@contextlib.contextmanager
def _staged(dir_fd: int, name: str, mode: int | None) -> Iterator[int]:
    """Yield a temp file's fd; on success fsync, chmod, rename over ``name``, fsync the dir."""
    final_mode = _target_mode(dir_fd, name, mode)
    fd, tmp = _create_tmp(dir_fd, name)
    try:
        try:
            yield fd
            os.fchmod(fd, final_mode)  # not subject to the umask
            os.fsync(fd)
        finally:
            os.close(fd)
        # os.replace is renameat(2) here, like os.rename (which supports_dir_fd lists).
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=dir_fd)
        raise
    _fsync_fd(dir_fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


# ---- copies that wait for the disk (PERF-5) -----------------------------------------

#: How much a copy writes before it waits for the disk to take it. While a page is
#: being written out it cannot be freed, and the kernel's limit on unwritten data
#: does not count it: a copy at memory speed onto a slower disk can fill a
#: container's memory with such pages, and the kernel then kills a process instead
#: of waiting. Waiting every 16 MiB keeps at most about that much in flight.
COPY_FLUSH_BYTES = 16 * 1024 * 1024

if sys.platform == "darwin":
    _datasync = os.fsync  # macOS has no fdatasync
else:
    _datasync = os.fdatasync


def copy_fd(src_fd: int, dst_fd: int, *, on_chunk: Callable[[bytes], object] | None = None) -> int:
    """Copy ``src_fd`` from its offset to ``dst_fd`` at its offset; return the bytes copied.

    Every :data:`COPY_FLUSH_BYTES` it waits until the disk has what it wrote so
    far, and lets the kernel drop that part from its cache (PERF-5). The caller
    still fsyncs at the end. ``on_chunk`` sees each chunk, for a digest.
    """
    start = os.lseek(dst_fd, 0, os.SEEK_CUR)
    copied = flushed = 0
    while chunk := os.read(src_fd, _COPY_CHUNK):
        if on_chunk is not None:
            on_chunk(chunk)
        _write_all(dst_fd, chunk)
        copied += len(chunk)
        if copied - flushed >= COPY_FLUSH_BYTES:
            _wait_for_disk(dst_fd, start + flushed, copied - flushed)
            flushed = copied
    return copied


def copy_file(src: Path, dst: Path) -> None:
    """``shutil.copyfile(src, dst, follow_symlinks=False)``, copied by :func:`copy_fd`."""
    if os.path.islink(src):
        shutil.copyfile(src, dst, follow_symlinks=False)
        return
    with open(src, "rb") as fin:
        if os.path.exists(dst) and os.path.samefile(src, dst):
            raise shutil.SameFileError(f"{src!r} and {dst!r} are the same file")
        with open(dst, "wb") as fout:
            copy_fd(fin.fileno(), fout.fileno())


def _wait_for_disk(fd: int, offset: int, length: int) -> None:
    """fdatasync ``fd``, then drop ``length`` bytes from ``offset`` out of the cache."""
    try:
        _datasync(fd)
    except OSError as exc:
        if exc.errno not in _FSYNC_UNSUPPORTED:
            raise
        return
    if sys.platform == "linux":
        with contextlib.suppress(OSError):  # only advice
            os.posix_fadvise(fd, offset, length, os.POSIX_FADV_DONTNEED)


# ---- library writes -----------------------------------------------------------------


def atomic_write_bytes(path: Path, data: bytes, *, root: Path, mode: int | None = None) -> None:
    """Replace ``path`` (inside the library ``root``) with ``data`` atomically.

    Missing directories below ``root`` are created. ``mode`` defaults to the
    existing file's mode (see :func:`safe_target_mode`), or :data:`DEFAULT_MODE`.
    Failures raise :class:`LibraryWriteError`.
    """
    with (
        _library_errors("write", root, path),
        _library_parent(root, path, create=True) as (dir_fd, name),
        _staged(dir_fd, name, mode) as fd,
    ):
        _write_all(fd, data)


def write_if_changed(path: Path, data: bytes, *, root: Path, mode: int | None = None) -> bool:
    """Atomically write ``data`` to ``path`` unless it already has exactly that content.

    Only a regular file of the right size is read, and never through a symlink
    (a FIFO would block forever, a link to ``/dev/zero`` would never end).
    Anything else counts as changed and is replaced, not followed. Failures
    raise :class:`LibraryWriteError`.
    """
    with (
        _library_errors("write", root, path),
        _library_parent(root, path, create=True) as (dir_fd, name),
    ):
        if _has_content(dir_fd, name, data):
            return False
        with _staged(dir_fd, name, mode) as fd:
            _write_all(fd, data)
    return True


def _has_content(dir_fd: int, name: str, data: bytes) -> bool:
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(st.st_mode) or st.st_size != len(data):
        return False
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except PermissionError:
        raise
    except OSError:  # swapped for a symlink (ELOOP) or removed since the stat
        return False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size != len(data):
            return False
        chunks: list[bytes] = []
        remaining = len(data) + 1  # one more byte than expected: a file that grew differs
        while remaining > 0 and (chunk := os.read(fd, min(remaining, 1024 * 1024))):
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks) == data
    finally:
        os.close(fd)


def stage_copy(src: Path, dest: Path, *, root: Path, mode: int | None = None) -> str:
    """Copy ``src`` to ``dest`` (inside the library ``root``) so readers only see it whole.

    The copy is staged as a hidden sibling *in the destination directory*, fsynced,
    then renamed over ``dest``. The rename therefore never crosses a filesystem,
    even when ``src`` lives on another mount (Compose mounts ``/tmp``, ``/data``
    and ``/library`` separately, and ``os.replace`` across them fails with EXDEV).

    ``src`` is a job's own file and is opened by path; a file from a shared
    folder (the import dir) must be opened without following symlinks first and
    passed to :func:`stage_copy_fd` instead.

    The source's mode is never copied (job files are often 0600): ``mode``
    defaults to the existing destination's mode (see :func:`safe_target_mode`),
    or :data:`DEFAULT_MODE`.

    There is no change detection here: the copy always happens, and ``dest``'s
    mtime always moves. Comparing large media files byte by byte on every run
    would cost more than the copy. The *caller* decides whether to publish, from
    the content hash it stored when it last published ``dest``; only small
    sidecars use :func:`write_if_changed`.

    A missing or unreadable ``src`` raises a plain ``OSError`` naming it; failures
    on the library side raise :class:`LibraryWriteError`. Returns the SHA-256 of
    the copy, as hex.
    """
    src_fd = os.open(src, os.O_RDONLY | os.O_NONBLOCK | _CLOEXEC)  # a FIFO must not block
    try:
        return stage_copy_fd(src_fd, dest, root=root, mode=mode)
    finally:
        os.close(src_fd)


def stage_copy_fd(
    src_fd: int,
    dest: Path,
    *,
    root: Path,
    mode: int | None = None,
    expect_sha256: str | None = None,
) -> str:
    """:func:`stage_copy` from an open regular file, so its path is never resolved again.

    Copies the whole file from its start (the fd's offset moves, and it is made
    blocking); the caller keeps and closes ``src_fd``. Anything but a regular
    file raises ``OSError`` (EINVAL) before the library is touched.

    Returns the SHA-256 of what was copied, as hex. With ``expect_sha256`` (hex),
    a copy with another digest raises :class:`DigestMismatchError` before the
    rename, so ``dest`` is left as it was.
    """
    st = os.fstat(src_fd)
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, "the copy source is not a regular file")
    os.set_blocking(src_fd, True)
    os.lseek(src_fd, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    with (
        _library_errors("write", root, dest),
        _library_parent(root, dest, create=True) as (dir_fd, name),
        _staged(dir_fd, name, mode) as fd,
    ):
        copy_fd(src_fd, fd, on_chunk=digest.update)
        if expect_sha256 is not None and digest.hexdigest() != expect_sha256:
            raise DigestMismatchError(
                f"the copy of {_show(_relative(root, dest))} does not have the expected SHA-256"
            )
    return digest.hexdigest()


class DigestMismatchError(ValueError):
    """A copy's SHA-256 is not the one the caller expected; nothing was written."""


_COPY_CHUNK = 1024 * 1024


def sha256_fd(fd: int) -> str:
    """The SHA-256 (hex) of an open regular file, read from its start; the offset moves."""
    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    while chunk := os.read(fd, _COPY_CHUNK):
        digest.update(chunk)
    return digest.hexdigest()


def utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _split_name(name: str) -> tuple[str, str]:
    """``("Live 2024.03.01 Vol. 2", ".m4a")``: the extension is after the last dot.

    Leading dots stay in the stem (``.hidden`` has no extension); so does a
    trailing one.
    """
    lead = len(name) - len(name.lstrip("."))
    stem, dot, ext = name[lead:].rpartition(".")
    if not (dot and stem and ext):
        return name, ""
    return name[:lead] + stem, dot + ext


def _candidates(name: str, stamp: str) -> Iterator[str]:
    """``name``, then ``stem.<stamp>.ext`` and ``stem.<stamp>-<n>.ext``, all <= 255 bytes.

    A long stem is cut on a UTF-8 boundary to make room for the stamp; a long
    extension is treated as part of the stem.
    """
    yield name
    stem, ext = _split_name(name)
    room = NAME_MAX_BYTES - len(f".{stamp}-999".encode())
    if len(ext.encode("utf-8", "surrogateescape")) > room // 2:  # not a real extension
        stem, ext = name, ""
    stem = _cut_utf8(stem, room - len(ext.encode("utf-8", "surrogateescape")))
    yield f"{stem}.{stamp}{ext}"
    for n in range(1, 1000):
        yield f"{stem}.{stamp}-{n}{ext}"


def _within(root: Path, path: Path) -> bool:
    try:
        _library_parts(root, path)
    except UnsafePathError:
        return False
    return True


@contextlib.contextmanager
def _src_parent(src: Path, root: Path) -> Iterator[tuple[int, str]]:
    """``src``'s directory fd and name: walked from ``root`` when ``src`` is in the library."""
    if _within(root, src):
        with _library_parent(root, src, create=False) as found:
            yield found
        return
    fd = os.open(src.parent, _DIR_FLAGS)
    try:
        yield fd, src.name
    finally:
        os.close(fd)


# ---- renaming without replacing ---------------------------------------------------

_Renamer = Callable[[int, str, int, str], None]


@functools.cache
def _native_rename_noreplace() -> _Renamer | None:
    """libc's rename that fails with EEXIST instead of replacing, or ``None``.

    Linux: ``renameat2(..., RENAME_NOREPLACE)`` (glibc 2.28+). macOS:
    ``renameatx_np(..., RENAME_EXCL)``. Both take directory fds, like the rest
    of this module.
    """
    if sys.platform.startswith("linux"):
        symbol, flag = "renameat2", 1  # RENAME_NOREPLACE
    elif sys.platform == "darwin":
        symbol, flag = "renameatx_np", 0x4  # RENAME_EXCL
    else:
        return None
    try:
        func = getattr(ctypes.CDLL(None, use_errno=True), symbol)
    except (OSError, AttributeError):
        return None
    func.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    func.restype = ctypes.c_int

    def rename(src_fd: int, src: str, dst_fd: int, dst: str) -> None:
        if func(src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), flag) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), dst)  # EEXIST becomes FileExistsError

    return rename


def _rename_reserved(src_fd: int, src: str, dst_fd: int, dst: str, *, is_dir: bool) -> None:
    """No-replace rename for filesystems without one: reserve ``dst``, then rename onto it.

    ``dst`` is created exclusively first (an empty file, or an empty directory
    for a directory), so a name taken in the meantime fails with EEXIST instead
    of being replaced. For the instant between the two steps an empty
    placeholder is visible under ``dst``; a writer that truncates that
    placeholder in that instant is still replaced, as with any rename.
    """
    if is_dir:
        os.mkdir(dst, 0o700, dir_fd=dst_fd)
    else:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC
        os.close(os.open(dst, flags, 0o600, dir_fd=dst_fd))
    try:
        os.replace(src, dst, src_dir_fd=src_fd, dst_dir_fd=dst_fd)
    except BaseException:
        with contextlib.suppress(OSError):
            if is_dir:
                os.rmdir(dst, dir_fd=dst_fd)
            else:
                os.unlink(dst, dir_fd=dst_fd)
        raise


def _rename_noreplace(src_fd: int, src: str, dst_fd: int, dst: str, *, is_dir: bool) -> None:
    """Rename ``src`` to ``dst``; ``FileExistsError`` if ``dst`` exists, never replace it."""
    native = _native_rename_noreplace()
    if native is not None:
        try:
            native(src_fd, src, dst_fd, dst)
        except OSError as exc:
            if exc.errno not in _NO_NOREPLACE:
                raise
        else:
            return
    _rename_reserved(src_fd, src, dst_fd, dst, is_dir=is_dir)


def _link_then_unlink(src_fd: int, src: str, dst_fd: int, dst: str) -> bool:
    """Hard-link ``src`` to ``dst``, then unlink ``src``. ``False``: no hard links here.

    ``FileExistsError`` if ``dst`` is taken. If ``src`` can't be unlinked, the
    new link is removed again before raising, so a retry doesn't make a copy.
    """
    try:
        os.link(src, dst, src_dir_fd=src_fd, dst_dir_fd=dst_fd, follow_symlinks=False)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno in _NO_HARD_LINKS:
            return False
        raise
    try:
        os.unlink(src, dir_fd=src_fd)
    except BaseException as exc:
        try:
            os.unlink(dst, dir_fd=dst_fd)
        except OSError as undo:
            exc.add_note(f"the new link {dst!r} could not be removed either: {undo}")
        raise
    return True


def move_into(src: Path, dest_dir: Path, name: str | None = None, *, root: Path) -> Path:
    """Move ``src`` into ``dest_dir`` (inside the library ``root``); never clobber anything.

    If the name is taken (by anything, including a dangling symlink), a UTC
    timestamp is inserted before the extension (the stem is shortened if the
    result would pass 255 bytes). Files are linked into place and then unlinked
    (``link`` fails instead of overwriting); directories, and filesystems
    without hard links, use a rename that fails instead of overwriting
    (``renameat2(RENAME_NOREPLACE)`` on Linux, ``renameatx_np(RENAME_EXCL)`` on
    macOS, else an exclusively created placeholder that is then renamed over;
    see :func:`_rename_reserved`). Same filesystem only: across filesystems this
    raises ``OSError(EXDEV)``; use :func:`stage_copy` for that.

    A ``src`` inside ``root`` (a soft delete into the trash) is reached the same
    way as ``dest_dir``, so neither side can go through a symlinked directory.
    Failures raise :class:`LibraryWriteError`.
    """
    final_name = name or src.name
    with (
        _library_errors(f"move {_show(src.name)} to", root, dest_dir / final_name),
        contextlib.ExitStack() as stack,
    ):
        dest_fd = _open_library_dir(root, _library_parts(root, dest_dir), create=True)
        stack.callback(os.close, dest_fd)
        src_fd, src_name = stack.enter_context(_src_parent(src, root))
        src_st = os.stat(src_name, dir_fd=src_fd, follow_symlinks=False)
        for cand in _candidates(final_name, utc_stamp()):
            target = dest_dir / cand
            if target == src:
                return target
            try:
                os.stat(cand, dir_fd=dest_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                continue
            try:
                if not (
                    stat.S_ISREG(src_st.st_mode)
                    and _link_then_unlink(src_fd, src_name, dest_fd, cand)
                ):
                    _rename_noreplace(
                        src_fd, src_name, dest_fd, cand, is_dir=stat.S_ISDIR(src_st.st_mode)
                    )
            except FileExistsError:
                continue
            _fsync_fd(dest_fd)
            return target
        raise FileExistsError(errno.EEXIST, "no free name left")


def move_noreplace(src: Path, dest: Path, *, root: Path) -> None:
    """Move the regular file ``src`` to ``dest``, both inside ``root``; never clobber.

    Unlike :func:`move_into`, a taken ``dest`` raises ``FileExistsError`` instead
    of picking another name. On a case-insensitive filesystem a name that differs
    only in case is taken too. ``dest``'s missing directories are created, but
    only once ``src`` is known to be a regular file: anything else raises
    ``FileNotFoundError``. Neither side goes through a symlinked directory.
    Failures raise :class:`LibraryWriteError`, still a ``FileExistsError`` or a
    ``FileNotFoundError`` where it was one.
    """
    with (
        _library_errors(f"move {_show(src.name)} to", root, dest),
        _library_parent(root, src, create=False) as (src_fd, src_name),
    ):
        st = os.stat(src_name, dir_fd=src_fd, follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode):
            raise FileNotFoundError(errno.ENOENT, "not a regular file", src_name)
        with _library_parent(root, dest, create=True) as (dest_fd, dest_name):
            if not _link_then_unlink(src_fd, src_name, dest_fd, dest_name):
                _rename_noreplace(src_fd, src_name, dest_fd, dest_name, is_dir=False)
            _fsync_fd(dest_fd)
        _fsync_fd(src_fd)


# ---- reading and checking the library ---------------------------------------------

#: Names the core reserves (``boardtape_sdk.check_key`` refuses them in keys):
#: the library marker, the trash and temp files. Compared case-folded.
RESERVED_PREFIX = ".boardtape-"


def is_reserved_name(name: str) -> bool:
    """Whether ``name`` belongs to Boardtape itself: marker, trash or temp file."""
    folded = name.casefold()
    return folded.startswith(RESERVED_PREFIX) or folded.endswith(TMP_SUFFIX)


class NameConflictError(OSError):
    """A library path can't hold a file: a name on the way is taken by another kind of thing.

    Raised for a file where a directory is needed (``a`` when writing ``a/b``),
    a directory or anything but a regular file where the file would go, and a
    name that differs from an existing one only in letter case (PUB-9), which
    case-insensitive filesystems treat as the same name (ADR-0020).
    """


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _same_entry(dir_fd: int, a: str, b: str) -> bool:
    try:
        sa = os.stat(a, dir_fd=dir_fd, follow_symlinks=False)
        sb = os.stat(b, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return False
    return os.path.samestat(sa, sb)


def _lookup(dir_fd: int, name: str, shown: Path) -> bool:
    """Whether ``name`` is in the directory; :class:`NameConflictError` for a near miss.

    A near miss is an entry that differs from ``name`` only in letter case or
    Unicode normalisation. The directory is listed, because a case-insensitive
    filesystem answers a lookup of ``set.m4a`` with ``Set.m4a``. An entry that is
    ``name`` in another normalisation and is the very file ``name`` opens (HFS+
    stores names decomposed) is ``name`` itself.
    """
    folded = _fold(name)
    near: str | None = None
    for entry in os.listdir(dir_fd):
        if entry == name:
            return True
        if near is None and _fold(entry) == folded:
            near = entry
    if near is None:
        return False
    if unicodedata.normalize("NFC", near) == name and _same_entry(dir_fd, near, name):
        return True
    raise NameConflictError(
        errno.EEXIST,
        f"{_show(near)} is already there, and differs from {_show(name)} only in letter case",
        str(shown),
    )


def check_place(path: Path, *, root: Path) -> bool:
    """Whether a regular file is at ``path`` (inside ``root``), or :class:`NameConflictError`.

    Walks from ``root`` without creating or following anything. Every name on
    the way must be a directory or absent, and the last a regular file or
    absent; none may differ from an existing entry only in letter case. ``True``:
    a regular file is at ``path``; ``False``: nothing is, and one can be put
    there. A symlinked directory on the way raises :class:`UnsafePathError`.
    The answer can be out of date by the time the caller acts on it: Boardtape
    has one writer per destination (ADR-0002).
    """
    parts = _library_parts(root, path)
    if not parts:
        raise UnsafePathError(errno.EINVAL, "the library root itself is not a file", str(path))
    fd = os.open(root, _DIR_FLAGS)
    shown = Path(root)
    try:
        for index, name in enumerate(parts):
            shown /= name
            if not _lookup(fd, name, shown):
                return False
            mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
            if index == len(parts) - 1:
                if stat.S_ISREG(mode):
                    return True
                kind = "a folder" if stat.S_ISDIR(mode) else "something other than a file"
                raise NameConflictError(errno.EEXIST, f"{_show(name)} is {kind}", str(shown))
            if stat.S_ISLNK(mode):
                raise UnsafePathError(
                    errno.ELOOP, "refusing to follow a symlink inside the library", str(shown)
                )
            if not stat.S_ISDIR(mode):
                raise NameConflictError(
                    errno.ENOTDIR,
                    f"{_show(name)} is a file, so it can't be a folder of other files",
                    str(shown),
                )
            child = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
    finally:
        os.close(fd)
    return False  # pragma: no cover - the loop returns on its last name


_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC


def open_library_file(path: Path, *, root: Path) -> int | None:
    """A read-only fd for the regular file at ``path`` inside ``root``, or ``None``.

    ``None`` when no regular file is there: nothing, a directory, a symlink, a
    FIFO, or a path through a file or a symlinked directory. The walk follows no
    symlink and the open never blocks; the fd is made blocking before it is
    returned, and the caller closes it.
    """
    try:
        with _library_parent(root, path, create=False) as (dir_fd, name):
            fd = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC, dir_fd=dir_fd
            )
    except UnsafePathError:
        return None
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EISDIR):
            return None
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return None
        os.set_blocking(fd, True)
    except BaseException:
        os.close(fd)
        raise
    return fd


def list_library_files(directory: Path, *, root: Path) -> list[tuple[str, os.stat_result]]:
    """Every regular file below ``directory`` (inside ``root``), by its path from ``root``.

    Paths use ``/`` and are sorted. Boardtape's own names (:func:`is_reserved_name`)
    are skipped, and so is everything below them; symlinks, to files or
    directories, are neither listed nor followed. A missing ``directory``, or
    one that is a file or reached through a symlink, holds nothing.
    """
    parts = _library_parts(root, directory)
    try:
        fd = _open_library_dir(root, parts, create=False)
    except UnsafePathError:
        return []
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            return []
        raise
    base = "/".join(parts)
    found: list[tuple[str, os.stat_result]] = []
    try:
        walk = os.fwalk(".", dir_fd=fd, follow_symlinks=False, onerror=lambda _e: None)
        for dirpath, dirs, files, dir_fd in walk:
            dirs[:] = [d for d in dirs if not is_reserved_name(d)]
            rel = "" if dirpath == "." else dirpath.removeprefix("./")
            for name in files:
                if is_reserved_name(name):
                    continue
                try:
                    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    found.append(("/".join(p for p in (base, rel, name) if p), st))
    finally:
        os.close(fd)
    return sorted(found, key=lambda item: item[0])


def list_library_dir(directory: Path, *, root: Path) -> list[str] | None:
    """The names in ``directory`` (inside ``root``), or ``None`` if it isn't a directory there."""
    try:
        fd = _open_library_dir(root, _library_parts(root, directory), create=False)
    except UnsafePathError:
        return None
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            return None
        raise
    try:
        return sorted(os.listdir(fd))
    finally:
        os.close(fd)


def unlink_library_file(path: Path, *, root: Path) -> bool:
    """Remove the regular file at ``path`` inside ``root``; ``False`` if there was none.

    Anything else there (a directory, a symlink) is left alone, as is a path
    through a file or a symlinked directory. Failures raise :class:`LibraryWriteError`.
    """
    with _library_errors("remove", root, path):
        try:
            with _library_parent(root, path, create=False) as (dir_fd, name):
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode):
                    return False
                os.unlink(name, dir_fd=dir_fd)
                _fsync_fd(dir_fd)
        except UnsafePathError:
            return False
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                return False
            raise
    return True


def remove_library_tree(path: Path, *, root: Path) -> None:
    """Remove the directory ``path`` inside ``root`` and everything in it.

    Never follows a symlink, at ``path`` or below it; nothing at ``path`` is not
    an error. Failures raise :class:`LibraryWriteError`.
    """
    with _library_errors("remove", root, path):
        try:
            with _library_parent(root, path, create=False) as (dir_fd, name):
                shutil.rmtree(name, dir_fd=dir_fd)
                _fsync_fd(dir_fd)
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR):
                return
            raise


#: Why ``rmdir`` may leave a folder where it is: something is in it, or the
#: folder is a mount point, or Boardtape may not remove it. None of them is an error.
_KEEP_FOLDER = frozenset(
    {errno.ENOTEMPTY, errno.EEXIST, errno.EBUSY, errno.EACCES, errno.EPERM, errno.EROFS}
)


def _is_debris(dir_fd: int, name: str) -> bool:
    """Whether ``name`` is a regular file of Boardtape's own that a folder need not keep.

    That is one whose name begins with ``.boardtape-`` (compared case-folded),
    such as a write test left behind. A temp file (``*.boardtape-tmp``) is not
    debris: it may be a write still in progress, and the staging sweep removes
    the ones that are not.
    """
    folded = name.casefold()
    if not folded.startswith(RESERVED_PREFIX) or folded.endswith(TMP_SUFFIX):
        return False
    try:
        return stat.S_ISREG(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
    except FileNotFoundError:
        return True  # gone since the listing


def _emptied(parent_fd: int, name: str) -> bool:
    """Whether the folder ``name`` holds nothing, once its debris is removed.

    Raises ``FileNotFoundError`` if there is no folder ``name``. Anything that is
    not a folder (a file, a symlink), and a folder that cannot be read, is never
    emptied.
    """
    unreadable = (errno.ENOTDIR, errno.ELOOP, errno.EACCES, errno.EPERM)
    try:
        fd = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno in unreadable:
            return False
        raise
    try:
        try:
            names = os.listdir(fd)
        except OSError as exc:
            if exc.errno in unreadable:
                return False
            raise
        if not all(_is_debris(fd, entry) for entry in names):
            return False
        for entry in names:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(entry, dir_fd=fd)
    finally:
        os.close(fd)
    return True


def remove_empty_dirs(directory: Path, *, root: Path) -> list[Path]:
    """Remove the folder ``directory`` inside ``root`` if it is empty, then its parent likewise.

    It goes up one folder at a time and stops at the first that holds anything:
    a file or a folder, a hidden one or a symlink included, Boardtape's own temp
    files too. Only regular files whose name begins with ``.boardtape-`` do not
    count; they are removed with their folder. ``root`` itself is never removed.
    A folder that is not there is passed over, and its parent still looked at.
    Nothing is followed through a symlink, and a folder that is a symlink, a
    mount point, or one Boardtape may not remove, stays.

    Returns the folders removed, deepest first. Other failures raise
    :class:`LibraryWriteError`.
    """
    parts = _library_parts(root, directory)
    removed: list[Path] = []
    with _library_errors("remove the empty folder", root, directory):
        while parts:
            try:
                parent_fd = _open_library_dir(root, parts[:-1], create=False)
            except UnsafePathError:
                break
            except FileNotFoundError:
                parts = parts[:-1]  # its parent is gone too: look further up
                continue
            except OSError as exc:
                if exc.errno in (errno.ENOTDIR, errno.ELOOP):
                    break
                raise
            try:
                if not _emptied(parent_fd, parts[-1]):
                    break
                os.rmdir(parts[-1], dir_fd=parent_fd)
                _fsync_fd(parent_fd)
                removed.append(Path(root, *parts))
            except FileNotFoundError:
                pass  # gone already
            except OSError as exc:
                if exc.errno in _KEEP_FOLDER:
                    break
                raise
            finally:
                os.close(parent_fd)
            parts = parts[:-1]
    return removed


def fsync_dir(path: Path) -> None:
    """Persist a rename by fsyncing its directory.

    A directory that can't be opened, or a filesystem that can't fsync one, is
    a no-op; a real fsync failure (EIO) is raised.
    """
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        _fsync_fd(fd)
    finally:
        os.close(fd)


# ---- the staging sweep's helpers --------------------------------------------------


@dataclass(frozen=True, slots=True)
class StagedFile:
    """A temp file :func:`find_staged` found: where it is, whose it is, when it last changed.

    ``path`` is ``root`` joined with the file's path below it; ``owner`` is what
    its name carries (:func:`tmp_owner`); ``mtime`` is in seconds since the epoch.
    """

    path: Path
    owner: str | None
    mtime: float


def _is_tmp_name(name: str) -> bool:
    return name.startswith(".") and name.endswith(TMP_SUFFIX)


def find_staged(root: Path) -> list[StagedFile]:
    """Every temp file (``.*.boardtape-tmp``, a regular file) under ``root``, with its owner.

    The walk is fd-based and never descends into a symlinked directory (``root``
    itself may be a symlink); a symlink or anything else that is not a regular
    file is not listed. A missing ``root``, or a directory that can't be read,
    holds nothing. Nothing is removed: see :func:`remove_staged`.
    """
    found: list[StagedFile] = []
    try:
        root_fd = os.open(root, _DIR_FLAGS)
    except OSError:
        return found
    try:
        walk = os.fwalk(".", dir_fd=root_fd, follow_symlinks=False, onerror=lambda _e: None)
        for dirpath, _dirs, files, dir_fd in walk:
            for name in files:
                if not _is_tmp_name(name):
                    continue
                try:
                    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    found.append(
                        StagedFile(Path(root, dirpath, name), tmp_owner(name), st.st_mtime)
                    )
    finally:
        os.close(root_fd)
    return found


def remove_staged(root: Path, files: Iterable[StagedFile]) -> list[Path]:
    """Remove each of ``files`` (from :func:`find_staged` on ``root``); return those removed.

    Each is reached from ``root`` one directory at a time, never through a
    symlink, and removed only if it is still a regular file with a temp name
    that carries the same owner, so nothing but Boardtape's own temp files can
    go. A file that is gone already, or can't be removed (say, in a read-only
    directory), is skipped; the others still go.
    """
    removed: list[Path] = []
    for staged in files:
        try:
            parts = _library_parts(root, staged.path)
        except UnsafePathError:
            continue
        if not parts or not _is_tmp_name(parts[-1]) or tmp_owner(parts[-1]) != staged.owner:
            continue
        try:
            with _library_parent(root, staged.path, create=False) as (dir_fd, name):
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode):
                    continue
                os.unlink(name, dir_fd=dir_fd)
        except FileNotFoundError:
            continue
        except OSError as exc:
            log.debug("cannot remove %r: %s", str(staged.path), exc)
            continue
        removed.append(staged.path)
    return removed


def sweep_stale_tmp(root: Path, older_than: float = 3600) -> list[Path]:
    """Delete the temp files under ``root`` that have no owner and are older than ``older_than``.

    ``older_than`` is in seconds; returns what was removed. A temp file with an
    owner (:func:`staging_as`) is left for the staging sweep, which asks the
    job backend whether its owner still runs. The walk and the removal are those
    of :func:`find_staged` and :func:`remove_staged`.
    """
    cutoff = time.time() - older_than
    stale = [f for f in find_staged(root) if f.owner is None and f.mtime < cutoff]
    return remove_staged(root, stale)
