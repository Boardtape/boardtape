# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Local filesystem storage: a library is a folder on the server's filesystem.

Every write goes through :mod:`boardtape.storage.atomic`, so a file in the
library is always whole or absent (PUB-2), and nothing is reached through a
symlinked folder. On top of the helpers, the driver keeps three rules:

- **The library marker** (PUB-8, ADR-0020, ADR-0027). :meth:`LocalStorage.create_marker`
  writes ``.boardtape-library`` at the root when the library is created (LIB-3),
  and :meth:`LocalStorage.check_marker` reads it for the core. Every call that
  touches the library also checks for itself, right beside the work, that the
  marker is there and names this plugin instance, so an unmounted volume or the
  wrong share is refused with ``storage.not_a_library`` or
  ``storage.other_library`` instead of being written to or read as empty. The
  root itself is never created.
- **Case-folded conflicts** (PUB-9, ADR-0020). A key whose folder or file name
  differs from an existing one only in letter case is refused with
  ``storage.conflict`` on every filesystem, not only on the ones that fold case,
  so a library behaves the same on ext4, APFS and an SMB share. So is a key that
  is also a folder of other keys, or that passes through a file (ADR-0009).
- **The trash.** :meth:`LocalStorage.trash` moves a file, by a rename on the same
  volume, to ``.boardtape-trash/<trash id>/`` at the root, under the id the core
  gives it; ``restore`` renames it back and ``purge`` removes it. Boardtape's own
  names are never listed.
- **Empty folders** (PUB-12, REC-4, issue 258). Once a file has left its key, by
  a ``move``, a ``delete`` or a ``trash``, the folder it was in is removed if it
  is now empty, then that folder's parent likewise, up to the root, which is
  never removed (``storage.atomic.remove_empty_dirs``). A folder that holds
  anything stays: a file or a folder, hidden or not, Boardtape's temp files
  too; only a stray ``.boardtape-`` file does not count. It is tidying: a folder
  that cannot be removed stays, with a warning in the log, and the call still
  succeeds. The staging sweep's ``remove_staged`` does the same for the folders
  of the temp files it removes. A ``put``, ``move`` or ``restore`` makes the
  folders its key needs, so it waits while a removal is under way, and a
  removal waits for those in progress: a folder is never taken away between
  its making and the file's arrival in it (``_FolderGuard``). A restore makes
  again the folders its key needs.

For the staging sweep (PUB-10), :meth:`LocalStorage.staged_files` lists the
hidden temp files in the library and :meth:`LocalStorage.remove_staged` removes
the ones the sweep chose, and then the folders they leave empty; both check the
marker first, like every other call.

Content hashes are SHA-256, read from the file. They are kept in memory per
file (device, inode, size and change times), so a file is read once per process
unless it changes; the first listing of a large library reads all of it.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import os
import re
import stat
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from boardtape_sdk import (
    LIBRARY_MARKER_NAME,
    HashMismatchError,
    HealthStatus,
    InvalidKeyError,
    KeyConflictError,
    NotALibraryError,
    ObjectExistsError,
    ObjectMeta,
    ObjectNotFoundError,
    OtherLibraryError,
    PluginContext,
    PluginError,
    PluginHealth,
    StorageCapability,
    StoredObject,
    check_key,
    check_library_marker,
    check_prefix,
    library_marker,
)

from ...storage.atomic import (
    DigestMismatchError,
    LibraryWriteError,
    NameConflictError,
    StagedFile,
    UnsafePathError,
    atomic_write_bytes,
    check_place,
    find_staged,
    list_library_dir,
    list_library_files,
    make_tmp_sibling,
    move_noreplace,
    open_library_file,
    remove_empty_dirs,
    remove_library_tree,
    remove_staged,
    sha256_fd,
    stage_copy_fd,
    unlink_library_file,
)
from .._skeleton import BuiltinPlugin

#: The marker file at the root of every local library (PUB-8).
MARKER_NAME = LIBRARY_MARKER_NAME
#: The folder at the root that holds trashed files, one folder per trash id.
TRASH_NAME = ".boardtape-trash"
#: The longest marker read: it is a few dozen bytes of JSON.
_MARKER_MAX_BYTES = 4096
_TRASH_ID = re.compile(r"[0-9a-f]{32}")
#: Errors a retry may get past without anyone acting first.
_TRANSIENT = frozenset({errno.EIO, errno.EAGAIN, errno.EBUSY, errno.ETIMEDOUT, errno.ESTALE})
_HASH_CACHE_LIMIT = 100_000


class LocalStorageConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root: Path = Field(
        title="Folder",
        description=(
            "The library folder, as the server sees it. In a container, this is "
            "the path inside the container."
        ),
    )

    @field_validator("root")
    @classmethod
    def _absolute(cls, root: Path) -> Path:
        if not root.is_absolute():
            raise ValueError("must be an absolute path")
        if ".." in root.parts:
            raise ValueError("must not contain '..'")
        return root


type _HashKey = tuple[int, int, int, int, int]


def _hash_key(st: os.stat_result) -> _HashKey:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


class LocalStorage(BuiltinPlugin):
    id: ClassVar[str] = "local"
    capabilities: ClassVar[frozenset[str]] = frozenset(
        {StorageCapability.LOCAL_PATH, StorageCapability.ATOMIC_RENAME}
    )
    config_model: ClassVar[type[BaseModel]] = LocalStorageConfig

    def __init__(self, config: BaseModel, context: PluginContext) -> None:
        super().__init__(config, context)
        if not isinstance(config, LocalStorageConfig):
            config = LocalStorageConfig.model_validate(config.model_dump())
        self.root: Path = config.root
        self._hashes: dict[_HashKey, str] = {}
        self._folders = _FolderGuard()

    # ---- the marker -----------------------------------------------------------------

    def _marker(self) -> bytes | None:
        """The marker's content; ``None`` if there is none. Never follows a symlink."""
        fd = open_library_file(self.root / MARKER_NAME, root=self.root)
        if fd is None:
            return None
        with os.fdopen(fd, "rb") as file:
            raw = file.read(_MARKER_MAX_BYTES + 1)
        return raw if len(raw) <= _MARKER_MAX_BYTES else b""  # far too long to be a marker

    def _require_marker(self) -> None:
        """Refuse to touch a library without this instance's marker (PUB-8)."""
        marker = self._marker()
        if marker is None and not self.root.is_dir():
            raise NotALibraryError(
                f"the library folder {self.root} does not exist",
                hint=(
                    "Is the library volume mounted? Boardtape writes only to a folder that "
                    f"holds its {MARKER_NAME} file."
                ),
            )
        check_library_marker(marker, self.context.instance_id, where=f"the folder {self.root}")

    def _create_marker(self) -> None:
        if not self.root.is_dir():
            raise NotALibraryError(
                f"the library folder {self.root} does not exist",
                hint="Create the folder, or mount the volume, first. Boardtape never creates it.",
            )
        if self._marker() is None:
            marker = library_marker(self.context.instance_id)
            try:
                atomic_write_bytes(self.root / MARKER_NAME, marker, root=self.root)
            except LibraryWriteError as exc:
                # Name the folder, not only the file (ADR-0030 decision 4): it is the
                # folder the person chose, and the one they must change.
                raise PluginError(
                    "local.io_error",
                    f"cannot write {MARKER_NAME} in the library folder {self.root}: {exc.reason}",
                    hint=exc.hint,
                    retryable=exc.errno in _TRANSIENT,
                ) from exc
        try:
            # Read back what is there now: of two instances that wrote at once, the
            # last one's marker stays, and the other finds out here or at its next call.
            self._require_marker()
        except OtherLibraryError as exc:
            raise OtherLibraryError(
                f"{self.root} already holds another Boardtape library",
                hint=(
                    "Choose another folder. If that library is no longer used, remove "
                    f"its {MARKER_NAME} file first."
                ),
            ) from exc

    async def create_marker(self) -> None:
        """Make the root a library of this instance by writing its marker (LIB-3).

        The root must already be a directory, and is never created. Writing the
        marker is what checks that the server can write there: if it cannot,
        ``local.io_error`` names the folder and the reason. Idempotent for
        this instance; another instance's marker, or one that cannot be read,
        raises ``storage.other_library``.
        """
        await _run(self._create_marker)

    async def check_marker(self) -> None:
        """Read the marker now, and refuse a root without this instance's (PUB-8)."""
        await _run(self._require_marker)

    # ---- describing files -----------------------------------------------------------

    def _digest(self, fd: int, moved: os.stat_result | None = None) -> tuple[os.stat_result, str]:
        """``fd``'s stat and SHA-256 (hex), from the cache when the file is unchanged.

        ``moved`` is the stat of the file before a rename that brought it here: a
        rename changes the inode's change time, not its content.
        """
        st = os.fstat(fd)
        cache_key = _hash_key(st)
        digest = self._hashes.get(cache_key)
        if digest is None and moved is not None and _same_content(moved, st):
            digest = self._hashes.get(_hash_key(moved))
        if digest is None:
            digest = sha256_fd(fd)
            self._remember(st, digest)
        return st, digest

    def _remember(self, st: os.stat_result, digest: str) -> None:
        if len(self._hashes) >= _HASH_CACHE_LIMIT:
            self._hashes.clear()
        self._hashes[_hash_key(st)] = digest

    def _remember_written(self, key: str, digest: str) -> None:
        """Cache the digest of a file just written, so it is not read back to hash it."""
        fd = open_library_file(self.root / key, root=self.root)
        if fd is not None:
            try:
                self._remember(os.fstat(fd), digest)
            finally:
                os.close(fd)

    def _describe(self, key: str, moved: os.stat_result | None = None) -> StoredObject | None:
        fd = open_library_file(self.root / key, root=self.root)
        if fd is None:
            return None
        try:
            st, digest = self._digest(fd, moved)
        finally:
            os.close(fd)
        return StoredObject(
            key=key,
            size=st.st_size,
            content_hash=f"sha256:{digest}",
            modified_at=datetime.fromtimestamp(st.st_mtime, UTC),
        )

    def _existing(self, key: str, moved: os.stat_result | None = None) -> StoredObject:
        found = self._describe(key, moved)
        if found is None:
            raise ObjectNotFoundError(f"no object {key!r}")
        return found

    def _file_stat(self, key: str) -> os.stat_result:
        """The regular file at ``key``'s stat, without reading it; else ``storage.not_found``."""
        fd = open_library_file(self.root / key, root=self.root)
        if fd is None:
            raise ObjectNotFoundError(f"no object {key!r}")
        try:
            return os.fstat(fd)
        finally:
            os.close(fd)

    def _free(self, key: str) -> bool:
        """Whether an object is at ``key``; ``storage.conflict`` if none can be."""
        try:
            return check_place(self.root / key, root=self.root)
        except NameConflictError as exc:
            raise KeyConflictError(f"cannot store {key!r}: {exc.strerror}") from exc
        except UnsafePathError as exc:
            raise KeyConflictError(f"cannot store {key!r}: a folder on the way is a link") from exc

    # ---- the protocol, synchronously ------------------------------------------------

    def _put(self, key: str, src: Path, meta: ObjectMeta) -> StoredObject:
        self._require_marker()
        exists = self._free(key)
        expected = meta.content_hash.removeprefix("sha256:") if meta.content_hash else None
        src_fd = os.open(src, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
        try:
            if not stat.S_ISREG(os.fstat(src_fd).st_mode):
                raise OSError(errno.EINVAL, "not a regular file", str(src))
            if exists:
                current = self._describe(key)
                _, digest = self._digest(src_fd)
                if expected is not None and digest != expected:
                    raise HashMismatchError(
                        f"{src} does not have the content hash given for {key!r}"
                    )
                if current is not None and current.content_hash == f"sha256:{digest}":
                    return current  # the same content: not rewritten (PUB-2)
                expected = digest
            with _plugin_errors():
                try:
                    written = stage_copy_fd(
                        src_fd, self.root / key, root=self.root, expect_sha256=expected
                    )
                except DigestMismatchError as exc:
                    raise HashMismatchError(
                        f"{src} does not have the content hash given for {key!r}"
                    ) from exc
        finally:
            os.close(src_fd)
        self._remember_written(key, written)
        return self._existing(key)

    def _get(self, key: str, dest: Path) -> None:
        self._require_marker()
        fd = open_library_file(self.root / key, root=self.root)
        if fd is None:
            raise ObjectNotFoundError(f"no object {key!r}")
        try:
            tmp = make_tmp_sibling(dest)
            try:
                with os.fdopen(os.dup(fd), "rb") as fin, open(tmp, "wb") as fout:
                    while chunk := fin.read(1024 * 1024):
                        fout.write(chunk)
                    fout.flush()
                    os.fsync(fout.fileno())
                os.replace(tmp, dest)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        finally:
            os.close(fd)

    def _stat(self, key: str) -> StoredObject | None:
        self._require_marker()
        return self._describe(key)

    def _move(self, src_key: str, dst_key: str) -> StoredObject:
        self._require_marker()
        before = self._file_stat(src_key)
        if dst_key == src_key:
            return self._existing(src_key)
        if self._free(dst_key):
            raise ObjectExistsError(f"{dst_key!r} already exists")
        with _plugin_errors():
            try:
                move_noreplace(self.root / src_key, self.root / dst_key, root=self.root)
            except FileExistsError as exc:
                raise ObjectExistsError(f"{dst_key!r} already exists") from exc
            except FileNotFoundError as exc:
                raise ObjectNotFoundError(f"no object {src_key!r}") from exc
        return self._existing(dst_key, before)

    def _delete(self, key: str) -> None:
        self._require_marker()
        with _plugin_errors():
            unlink_library_file(self.root / key, root=self.root)

    def _trash(self, key: str, trash_id: str) -> None:
        self._require_marker()
        if not _is_trash_id(trash_id):  # it becomes a folder's name
            raise InvalidKeyError(f"not a trash id: {trash_id!r}")
        self._file_stat(key)
        folder = self.root / TRASH_NAME / trash_id
        if list_library_dir(folder, root=self.root):
            raise ObjectExistsError(f"the trash id {trash_id!r} still holds a file")
        with _plugin_errors():
            try:
                move_noreplace(self.root / key, folder / key.rsplit("/", 1)[-1], root=self.root)
            except FileNotFoundError as exc:
                raise ObjectNotFoundError(f"no object {key!r}") from exc

    def _trashed(self, trash_id: str) -> Path | None:
        """The trashed file's path inside the trash, or ``None`` for an unknown id."""
        if not _is_trash_id(trash_id):
            return None
        folder = self.root / TRASH_NAME / trash_id
        names = list_library_dir(folder, root=self.root) or []
        if len(names) != 1:
            return None
        return folder / names[0]

    def _restore(self, trash_id: str, key: str) -> StoredObject:
        self._require_marker()
        trashed = self._trashed(trash_id)
        if trashed is None:
            raise ObjectNotFoundError(f"no trashed object {trash_id!r}")
        if self._free(key):
            raise ObjectExistsError(f"{key!r} already exists")
        with _plugin_errors():
            try:
                move_noreplace(trashed, self.root / key, root=self.root)
            except FileExistsError as exc:
                raise ObjectExistsError(f"{key!r} already exists") from exc
            except FileNotFoundError as exc:
                raise ObjectNotFoundError(f"no trashed object {trash_id!r}") from exc
            remove_library_tree(trashed.parent, root=self.root)
        return self._existing(key)

    def _purge(self, trash_id: str) -> None:
        self._require_marker()
        if _is_trash_id(trash_id):
            with _plugin_errors():
                remove_library_tree(self.root / TRASH_NAME / trash_id, root=self.root)

    def _listing(self, prefix: str) -> list[str]:
        self._require_marker()
        folder = prefix.rpartition("/")[0]
        files = list_library_files(self.root / folder if folder else self.root, root=self.root)
        keys: list[str] = []
        for key, _st in files:
            if not key.startswith(prefix):
                continue
            try:
                keys.append(check_key(key))
            except PluginError:
                self.context.log.debug("not listing %r: not a valid storage key", key)
        return keys

    def _remove_empty_folders(self, key: str) -> None:
        """Remove the folders ``key`` was in while each is empty; never raises.

        Called once the file has left ``key``. The marker is checked again: the
        library may have gone away since the file left.
        """
        folder = key.rpartition("/")[0]
        if not folder:
            return
        try:
            self._require_marker()
            for removed in remove_empty_dirs(self.root / folder, root=self.root):
                self.context.log.debug("removed the empty folder %s", removed)
        except (PluginError, OSError) as exc:
            reason = exc.message if isinstance(exc, PluginError) else str(exc)
            self.context.log.warning("could not remove the empty folders of %r: %s", key, reason)

    async def _left(self, key: str) -> None:
        """The file has left ``key``: remove the folders it leaves empty."""
        async with self._folders.removing():
            await asyncio.to_thread(self._remove_empty_folders, key)

    # ---- the staging sweep ----------------------------------------------------------

    def _staged_files(self) -> list[StagedFile]:
        self._require_marker()
        return find_staged(self.root)

    def _remove_staged(self, files: list[StagedFile]) -> list[Path]:
        self._require_marker()
        removed = remove_staged(self.root, files)
        # The folders a killed write made for its file and left holding only the
        # temp file (issue 258), deepest first so that a parent is looked at last.
        for folder in sorted({path.parent for path in removed}, key=lambda p: -len(p.parts)):
            try:
                for gone in remove_empty_dirs(folder, root=self.root):
                    self.context.log.debug("removed the empty folder %s", gone)
            except OSError as exc:
                self.context.log.warning("could not remove the empty folder %s: %s", folder, exc)
        return removed

    async def staged_files(self) -> list[StagedFile]:
        """Every hidden temp file in the library, with the owner its name carries.

        Not part of the SDK's storage protocol: the core's staging sweep calls it
        (``boardtape.pipeline.sweep``). Raises ``storage.not_a_library`` or
        ``storage.other_library`` as every call does.
        """
        return await _run(self._staged_files)

    async def remove_staged(self, files: Iterable[StagedFile]) -> list[Path]:
        """Remove those of ``files`` (from :meth:`staged_files`) still there; return them.

        Then the folders they leave empty go, as after a ``delete``: the folder a
        write that was killed made for its file holds nothing else.
        """
        async with self._folders.removing():
            return await _run(self._remove_staged, list(files))

    # ---- the protocol ---------------------------------------------------------------

    async def health(self) -> PluginHealth:
        try:
            await asyncio.to_thread(self._require_marker)
        except PluginError as exc:
            return PluginHealth(status=HealthStatus.FAIL, message=exc.message, hint=exc.hint)
        except OSError as exc:
            return PluginHealth(
                status=HealthStatus.FAIL, message=f"cannot read {self.root}: {exc.strerror}"
            )
        return PluginHealth(status=HealthStatus.OK)

    async def put(self, key: str, src: Path, meta: ObjectMeta) -> StoredObject:
        check_key(key)
        async with self._folders.writing():
            return await _run(self._put, key, src, meta)

    async def get(self, key: str, dest: Path) -> None:
        await _run(self._get, check_key(key), dest)

    async def stat(self, key: str) -> StoredObject | None:
        return await _run(self._stat, check_key(key))

    async def move(self, src_key: str, dst_key: str) -> StoredObject:
        check_key(src_key)
        check_key(dst_key)
        try:
            async with self._folders.writing():
                moved = await _run(self._move, src_key, dst_key)
        except ObjectNotFoundError:
            # Gone already, maybe moved by an attempt that died before this.
            await self._left(src_key)
            raise
        if dst_key != src_key:
            await self._left(src_key)
        return moved

    async def delete(self, key: str) -> None:
        await _run(self._delete, check_key(key))
        await self._left(key)

    async def trash(self, key: str, trash_id: str) -> None:
        await _run(self._trash, check_key(key), trash_id)
        await self._left(key)

    async def restore(self, trash_id: str, key: str) -> StoredObject:
        check_key(key)
        async with self._folders.writing():
            return await _run(self._restore, trash_id, key)

    async def purge(self, trash_id: str) -> None:
        await _run(self._purge, trash_id)

    async def iter_objects(self, prefix: str) -> AsyncIterator[StoredObject]:
        check_prefix(prefix)
        for key in await _run(self._listing, prefix):
            found = await _run(self._describe, key)
            if found is not None:  # removed since the listing
                yield found

    def local_path(self, key: str) -> Path | None:
        return self.root / check_key(key)

    async def presign_get(self, key: str, ttl: timedelta) -> str | None:
        return None


class _FolderGuard:
    """Writes that make folders share it; a removal of empty folders has it alone.

    A ``put``, ``move`` or ``restore`` creates the folders on its key's way and
    then the file in the last of them. A removal between the two would take that
    folder away and fail the write, so a removal waits for the writes in
    progress, and a write waits while a removal waits or runs. Removals are
    short, so a write waits little. It guards one driver, in one process: the
    server reaches each library through its one live driver.

    Releasing never awaits, so a task cancelled again and again, as
    ``pipeline.moves.whole`` lets the worker do, still releases it. A call
    cancelled while its thread runs releases it at once, and its thread goes on
    for the moment it still takes: the guard narrows the race to that, and the
    worst it leaves is a write that fails with an error, never a file lost.
    """

    def __init__(self) -> None:
        self._writers = 0
        self._removing = False
        self._waiting = 0
        self._waiters: list[asyncio.Future[None]] = []

    def _wake(self) -> None:
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_result(None)
        self._waiters.clear()

    async def _wait(self) -> None:
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        await waiter

    @asynccontextmanager
    async def writing(self) -> AsyncIterator[None]:
        while self._removing or self._waiting:
            await self._wait()
        self._writers += 1
        try:
            yield
        finally:
            self._writers -= 1
            self._wake()

    @asynccontextmanager
    async def removing(self) -> AsyncIterator[None]:
        self._waiting += 1
        try:
            while self._removing or self._writers:
                await self._wait()
        finally:
            self._waiting -= 1
            self._wake()
        self._removing = True
        try:
            yield
        finally:
            self._removing = False
            self._wake()


async def _run[**P, T](func: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run blocking filesystem work in a thread, with ``OSError`` as a ``PluginError``."""
    with _plugin_errors():
        return await asyncio.to_thread(func, *args, **kwargs)


def _is_trash_id(trash_id: object) -> bool:
    return isinstance(trash_id, str) and _TRASH_ID.fullmatch(trash_id) is not None


def _same_content(before: os.stat_result, after: os.stat_result) -> bool:
    return (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) == (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    )


@contextlib.contextmanager
def _plugin_errors() -> Iterator[None]:
    """Re-raise an ``OSError`` as a :class:`PluginError` the core can report."""
    try:
        yield
    except UnsafePathError as exc:
        raise PluginError(
            "local.unsafe_path",
            f"refusing a path in the library: {exc.strerror}",
            hint="Replace the linked folder in the library with a real one.",
        ) from exc
    except LibraryWriteError as exc:
        raise PluginError(
            "local.io_error", str(exc), hint=exc.hint, retryable=exc.errno in _TRANSIENT
        ) from exc
    except OSError as exc:
        text = exc.strerror or str(exc) or type(exc).__name__
        message = f"{exc.filename}: {text}" if exc.filename else text
        raise PluginError("local.io_error", message, retryable=exc.errno in _TRANSIENT) from exc
