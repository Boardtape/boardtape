# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A library's storage, as everything in the server reaches it (PUB-8, ADR-0027).

A library's root holds a marker that names the plugin instance it belongs to.
The storage driver writes and reads the marker; this module does the checking,
so that PUB-8 holds for every driver and rests on none. ``library_storage``
gives a library's driver wrapped in ``LibraryStorage``, which asks the driver
to check the marker

- before every call that changes the library (``put``, ``move``, ``delete``,
  ``trash``, ``restore``, ``purge``);
- before a listing (``iter_objects``);
- after a ``stat`` or a ``get`` that found nothing, so that a library that is
  not there is never taken for one whose file is missing.

A read that finds its object is not checked: the pipeline compares hashes
wherever the content matters. The answer is never kept: PUB-8 says *every*
write. The check and the write are two calls, so a share that goes away between
them is not caught here; the local driver checks once more for itself.

**Code that touches a library takes a ``LibraryStorage``, not a
``StorageDriver``,** so that the type checker finds a call that goes round the
check. Creating a library is the one exception (``api.v1.libraries``): there is
no marker to check before ``create_marker`` has written it.

**Free space.** The SDK's contract has no way for a driver to say how much
space is free. ``LibraryStorage.space`` reads the disk under a driver's local
folder (its ``root``, as the local driver has), for the download job's check
(PERF-6) and the diagnostics report, and answers None for any other driver.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from shutil import disk_usage
from typing import NamedTuple, cast

from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import ObjectMeta, ObjectNotFoundError, StorageDriver, StoredObject

from ..db.models import Library, PluginInstance
from ..plugins.instances import PluginInstances

__all__ = ["DiskSpace", "LibraryStorage", "library_storage"]


class DiskSpace(NamedTuple):
    """The free and the total bytes of the disk a library is on."""

    free: int
    total: int


class LibraryStorage:
    """A library's storage driver, whose marker is checked as the module docstring says.

    Its methods are those of ``boardtape_sdk.StorageDriver``, and raise what the
    driver raises, besides ``NotALibraryError`` and ``OtherLibraryError``.
    """

    def __init__(self, driver: StorageDriver) -> None:
        #: The driver itself, whose calls are not checked: for what is not in the
        #: SDK's contract, after ``check_marker`` (``pipeline.sweep``).
        self.driver = driver

    async def check_marker(self) -> None:
        await self.driver.check_marker()

    async def put(self, key: str, src: Path, meta: ObjectMeta) -> StoredObject:
        await self.driver.check_marker()
        return await self.driver.put(key, src, meta)

    async def get(self, key: str, dest: Path) -> None:
        try:
            await self.driver.get(key, dest)
        except ObjectNotFoundError:
            await self.driver.check_marker()
            raise

    async def stat(self, key: str) -> StoredObject | None:
        found = await self.driver.stat(key)
        if found is None:
            await self.driver.check_marker()
        return found

    async def move(self, src_key: str, dst_key: str) -> StoredObject:
        await self.driver.check_marker()
        return await self.driver.move(src_key, dst_key)

    async def delete(self, key: str) -> None:
        await self.driver.check_marker()
        await self.driver.delete(key)

    async def trash(self, key: str, trash_id: str) -> None:
        await self.driver.check_marker()
        await self.driver.trash(key, trash_id)

    async def restore(self, trash_id: str, key: str) -> StoredObject:
        await self.driver.check_marker()
        return await self.driver.restore(trash_id, key)

    async def purge(self, trash_id: str) -> None:
        await self.driver.check_marker()
        await self.driver.purge(trash_id)

    async def iter_objects(self, prefix: str) -> AsyncIterator[StoredObject]:
        await self.driver.check_marker()
        async for found in self.driver.iter_objects(prefix):
            yield found

    def local_path(self, key: str) -> Path | None:
        return self.driver.local_path(key)

    async def presign_get(self, key: str, ttl: timedelta) -> str | None:
        return await self.driver.presign_get(key, ttl)

    def local_root(self) -> Path | None:
        """The folder the library is in, for a driver that keeps it in one; else None."""
        root = getattr(self.driver, "root", None)
        return root if isinstance(root, Path) else None

    def space(self) -> DiskSpace | None:
        """The free space of the disk under ``local_root``; None if there is none, or unreadable.

        It blocks while the disk answers: call it in a thread. It does not check
        the marker: call ``check_marker`` first where the figures must be the library's.
        """
        root = self.local_root()
        if root is None:
            return None
        try:
            usage = disk_usage(root)
        except OSError:
            return None
        return DiskSpace(free=usage.free, total=usage.total)


async def library_storage(
    instances: PluginInstances, db: AsyncSession, library: Library
) -> LibraryStorage:
    """``library``'s live storage. Raises what ``PluginInstances.get`` raises."""
    row = await db.get(PluginInstance, library.storage_instance_id)
    assert row is not None  # libraries.storage_instance_id is RESTRICT
    return LibraryStorage(cast(StorageDriver, await instances.get(db, row)))
