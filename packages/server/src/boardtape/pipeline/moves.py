# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Moving a published file to a new key, as publish and relayout both do (PUB-2, REC-4).

A file whose content did not change but whose key did (a new title,
performer, date or layout) is moved with the storage driver's ``move``,
which keeps it as it is: the same bytes, and on a local library the same
inode and modification time. Its caller has already claimed the new key
(``publication_files``) and written the move into its job's payload, so a
job that dies before the move finds it there when it runs again; ``move_file``
is therefore safe to call again for a move that already happened.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import ObjectExistsError, ObjectNotFoundError

from ..db.models import PublicationFile
from .layout import fold_key
from .storage import LibraryStorage

__all__ = ["Move", "move_file", "whole"]

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Move:
    """One file to move, as a job's payload keeps it."""

    rendition: str
    old: str
    new: str
    content_hash: str


async def move_file(
    engine: AsyncEngine, storage: LibraryStorage, library_id: int, move: Move
) -> bool:
    """Move one file; ``False`` when someone else's file is at its new key.

    The library's marker is checked first (PUB-8), and no file is ever replaced.
    A move that finds its file already at the new key (an earlier attempt
    moved it, or a publish wrote it there since) deletes the old copy only if
    it is still the one Boardtape wrote (REC-4). A file that is gone from its
    old key, or was changed there outside Boardtape, is not moved.
    """
    for _ in range(2):
        try:
            await storage.move(move.old, move.new)
            return True
        except (ObjectExistsError, ObjectNotFoundError):
            pass
        old = await storage.stat(move.old)
        new = await storage.stat(move.new)
        old_is_ours = old is not None and old.content_hash == move.content_hash
        if new is None:
            if old_is_ours:
                continue  # it was not there a moment ago: move it again
            return True  # gone, or changed outside Boardtape: nothing of ours to move
        async with AsyncSession(engine) as db:
            recorded = await db.scalar(
                select(PublicationFile.content_hash).where(
                    PublicationFile.library_id == library_id,
                    PublicationFile.key_folded == fold_key(move.new),
                )
            )
        if new.content_hash in (move.content_hash, recorded):
            # Moved by an earlier attempt, or written there by a publish since.
            if old_is_ours:
                await storage.delete(move.old)
            return True
        return False
    return True


async def whole[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run ``coro`` to its end even if the job is stopped meanwhile, then stop.

    The worker cancels a stopping handler again and again until it ends, so
    every cancel is waited out, not only the first. If ``coro`` fails once the
    job is stopping, its error is logged and the job still stops.
    """
    task = asyncio.ensure_future(coro)
    stopped = False
    while not task.done():
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError:
            stopped = True
    if stopped:
        if not task.cancelled() and (failed := task.exception()) is not None:
            log.warning("a stopping job's last move failed", exc_info=failed)
        raise asyncio.CancelledError
    return task.result()
