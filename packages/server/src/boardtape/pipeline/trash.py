# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Deleting a performance to the trash, restoring it, and purging it (REC-6, REC-7, REC-8).

Three jobs, each with a performance and its library, and none a step of the
performance's chain. Their dedupe key is ``<kind>:performance:<id>``.

**Delete** (REC-7). ``DELETE /api/v1/performances/{id}``, after the page's
confirmation, marks the performance *deleted* and records when
(``deleted_at``), in one transaction (``mark_deleted``). Then, once that has
committed (``after_delete``), it cancels what the performance's chain still
had to do, an import of its file (``pipeline.import``) included, so nothing
more is written for it, and queues ``performance.trash``.
The job waits while a step of the chain is still stopping, or a relayout of
the library is moving files (``TrashBusy``, retried). Then, for each of the
publication's files, each step safe to run again:

1. a file that is still the one Boardtape wrote, at its recorded key with its
   recorded hash, goes into the library's trash. So does the file a publish
   was about to replace when the delete stopped it: the row then has the new
   file's hash, and the old file's is in that job's payload
   (``publish.written_by_boardtape``, #509). The job makes a random id for
   it, records the id in ``publication_files.trash_key``, asks the storage for
   ``trash(key, id)``, and then marks the row *trashed*. The id is stored before
   the file moves, so nothing that stops the job loses it (ADR-0027). The write
   lock is not held during the move, which a driver may do by copying;
2. a file that is gone, or that someone changed outside Boardtape, is left
   where it is (REC-4), and its row is *trashed* with no trash id: there is
   nothing of Boardtape's to put back. The job warns of a changed one.

A row that has an id when the job starts was left by an attempt that was
stopped, or by a restore that was. If Boardtape's file is at its key, the move
to the trash did not finish, or the restore had put the file back: ``purge``
clears whatever is under the id, and the file is trashed under the same id. If
it is not, the file is in the trash already, and only the row is marked.

Then, in one transaction, the removal is recorded for each of the library's
players (a ``publication.deleted`` change naming every path the publication
had) and released at once (``published_at``), and the library's notify job is
queued (``notify.queue_notify``). A trashed file's path is free: another
performance may publish there (the product owner's preference, on #81).

**Restore** (REC-8). ``POST /api/v1/performances/{id}/restore``, within the 30
days, checks in one transaction that no other performance of the library now
publishes to any of the performance's paths; if one does, the restore is
refused before anything changes, naming that performance
(``RestorePathTaken``). Otherwise the same transaction claims the paths again
(the rows are no longer *trashed*; ``uq_publication_files_key`` is the
backstop), takes the performance out of the trash (state *processing*,
``deleted_at`` cleared), and the route queues ``performance.restore``. For
each file with a trash id, the job calls ``restore(trash_id, key)``, then
clears the id. If the storage says that a file is already at the key, and it is
Boardtape's, an earlier restore was stopped between its copy and its delete:
``purge`` removes the copy left in the trash. A trash id with nothing under it
and the file not at its key leaves the file *missing*, and so does having no
trash id with nothing at the key. Any other file at the key stops the job
(``RestoreBlocked``), the file *conflicting*: the
operator moves it away and retries the job. Then the players are told the
files are back (``publication.created``), and the performance is
*published* if every file came back and no step of its chain failed or was
cancelled, else *needs attention*.

**Purge** (REC-6, REC-8). ``TrashSweep`` runs once when started, then every
``RUN_EVERY``, and queues ``performance.purge`` for each performance deleted
more than ``TRASH_RETENTION`` (30 days, not a setting in v0.1) ago. The job
trashes whatever the trash job left, then ``purge(trash_id)`` for each
trashed file, removes the recording's folder in the work directory (its
working copy included, #171) and the performance's uploaded artwork in the
data directory (``artwork/performance-<id>/``), and last deletes the
performance's row, which takes its recordings, tracklists, publication and
files with it. Its jobs and deliveries stay, without it, for their own
retention. The players were told of the removal when it was trashed.

The sweep also queues a trash or restore job that a crash between the
route's commit and its queueing left out: a deleted performance with a file
not yet trashed, or a restored one with a file still in the trash, whose
latest job of that kind did not fail or get cancelled (that waits for the
operator's retry).

**A library that is not there.** Every call goes through ``pipeline.storage``,
which checks the library's marker (PUB-8): an unmounted share fails the job,
which is retried, and is never taken for a library whose files are gone.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import secrets
import shutil
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any, Final, NoReturn

from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import (
    JobContext,
    KeyConflictError,
    ObjectExistsError,
    ObjectNotFoundError,
    PublishedChange,
    PublishedEvent,
    StoredObject,
)

from ..db.models import (
    FileStatus,
    Job,
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    Publication,
    PublicationFile,
    Recording,
    utcnow,
)
from ..errors import BoardtapeError
from ..jobs.backend import ACTIVE_STATUSES, JobBackend, JobRecord, JobSpec
from ..jobs.worker import SYSTEM_CLOCK, Clock, is_retryable
from .core import REPUBLISH, STEPS, Services, dedupe_key, write_session
from .files import MEDIA_DIR, performance_dir
from .layout import PathOwner, fold_key
from .moves import whole
from .notify import queue_notify, record_change
from .publish import written_by_boardtape
from .relayout import RELAYOUT
from .storage import LibraryStorage, library_storage

__all__ = [
    "PURGE",
    "RESTORE",
    "RUN_EVERY",
    "TRASH",
    "TRASH_RETENTION",
    "RestoreBlocked",
    "RestorePathTaken",
    "TrashBusy",
    "TrashSweep",
    "after_delete",
    "check_restorable",
    "mark_deleted",
    "mark_restored",
    "queue_trash_job",
    "run_purge",
    "run_restore",
    "run_trash",
    "sweep_trash",
]

log = logging.getLogger(__name__)

TRASH: Final = "performance.trash"
RESTORE: Final = "performance.restore"
PURGE: Final = "performance.purge"

#: How long a deleted performance can be restored (REC-8). Not a setting in v0.1.
TRASH_RETENTION: Final = dt.timedelta(days=30)
#: How often ``TrashSweep`` looks for performances to purge.
RUN_EVERY: Final = dt.timedelta(hours=6)

#: How long the trash job waits before it looks again at a step still stopping.
_BUSY_RETRY_MS: Final = 2000
#: The trash and purge jobs' attempts: enough for a step to stop, at ``_BUSY_RETRY_MS`` or more.
_ATTEMPTS: Final = 10

#: The jobs of a performance that may still write its files: its steps, the
#: import of its file from an import root among them, and its republish.
_WRITERS: Final = (*STEPS, REPUBLISH)
_STOPPING: Final = (JobStatus.RUNNING, JobStatus.CANCELLING)


# ---------------------------------------------------------------- errors


class TrashBusy(BoardtapeError):
    """A step of the performance's chain, or a relayout, is still writing its files."""

    code = "trash.busy"
    retryable = True

    def __init__(self, message: str) -> None:
        super().__init__(message, hint="Nothing to do: the job tries again in a moment.")
        self.retry_after_ms = _BUSY_RETRY_MS


class RestorePathTaken(BoardtapeError):
    """Another performance now publishes to one of a deleted performance's paths (PUB-7)."""

    code = "restore.path_taken"

    def __init__(self, key: str, performance: PathOwner, owner: PathOwner) -> None:
        named = str(performance)
        super().__init__(
            f"{named[0].upper()}{named[1:]} cannot be restored: its path {key} is now "
            f"used by {owner}.",
            hint=(
                f"Change the title, performer or date of {owner}, or delete it, "
                "then restore this one again."
            ),
        )
        self.key = key
        self.performance = performance
        self.owner = owner


class RestoreBlocked(BoardtapeError):
    """A file Boardtape did not put there is at a path a restore puts a file back to."""

    code = "restore.destination_taken"

    def __init__(self, key: str) -> None:
        super().__init__(
            f"A file Boardtape did not publish is already at {key}, so the file trashed "
            "from there was not put back.",
            hint="Move or rename that file, then retry this job.",
        )
        self.key = key


# ---------------------------------------------------------------- delete


async def mark_deleted(db: AsyncSession, performance: Performance) -> None:
    """Move ``performance`` to the trash, in the caller's transaction (REC-7)."""
    performance.state = PerformanceState.DELETED
    performance.deleted_at = utcnow()
    await db.flush()


async def after_delete(
    backend: JobBackend,
    engine: AsyncEngine,
    *,
    performance_id: int,
    library_id: int,
    created_by: int | None,
) -> JobRecord:
    """Once a delete has committed: stop the performance's chain, and queue its trash job.

    Each active step of the chain, and its republish, is cancelled, the
    earliest first, which takes the queued ones behind it along. A cancelled
    step of a deleted performance changes nothing of its state.
    """
    async with AsyncSession(engine) as db:
        active = list(
            await db.scalars(
                select(Job.id)
                .where(
                    Job.performance_id == performance_id,
                    Job.kind.in_(_WRITERS),
                    Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
                )
                .order_by(Job.id)
            )
        )
    for job_id in active:
        current = await backend.get(job_id)
        if current is not None and current.status in (JobStatus.QUEUED, JobStatus.RUNNING):
            await backend.cancel(job_id)
    return await queue_trash_job(
        backend, TRASH, performance_id=performance_id, library_id=library_id, created_by=created_by
    )


async def queue_trash_job(
    backend: JobBackend,
    kind: str,
    *,
    performance_id: int,
    library_id: int,
    created_by: int | None,
) -> JobRecord:
    """Queue the performance's trash, restore or purge job, or return the one already active."""
    enqueued = await backend.enqueue(
        JobSpec(
            kind=kind,
            library_id=library_id,
            performance_id=performance_id,
            dedupe_key=dedupe_key(kind, performance_id),
            max_attempts=_ATTEMPTS,
            created_by=created_by,
        )
    )
    return enqueued.job


# ---------------------------------------------------------------- restore


async def _files(db: AsyncSession, performance_id: int) -> list[PublicationFile]:
    return list(
        await db.scalars(
            select(PublicationFile)
            .join(Publication, PublicationFile.publication_id == Publication.id)
            .where(Publication.performance_id == performance_id)
            .order_by(PublicationFile.id)
        )
    )


async def check_restorable(db: AsyncSession, performance: Performance) -> None:
    """Refuse, with ``RestorePathTaken``, a restore to a path another performance now uses."""
    files = await _files(db, performance.id)
    folded = {fold_key(row.key): row.key for row in files}
    if not folded:
        return
    taken = (
        await db.execute(
            select(
                PublicationFile.key_folded, Performance.id, Performance.performer, Performance.title
            )
            .join(Publication, PublicationFile.publication_id == Publication.id)
            .join(Performance, Publication.performance_id == Performance.id)
            .where(
                PublicationFile.library_id == performance.library_id,
                PublicationFile.key_folded.in_(folded),
                PublicationFile.status != FileStatus.TRASHED,
                Publication.performance_id != performance.id,
            )
            .order_by(PublicationFile.id)
            .limit(1)
        )
    ).first()
    if taken is None:
        return
    raise RestorePathTaken(
        folded[taken.key_folded],
        PathOwner(performance.id, performance.performer, performance.title),
        PathOwner(taken.id, taken.performer, taken.title),
    )


async def mark_restored(db: AsyncSession, performance: Performance) -> None:
    """Take ``performance`` out of the trash and claim its paths again, in the caller's transaction.

    Call ``check_restorable`` first. The files are put back by the restore job.
    """
    for row in await _files(db, performance.id):
        if row.status == FileStatus.TRASHED:
            row.status = FileStatus.UNCHECKED
    performance.state = PerformanceState.PROCESSING
    performance.deleted_at = None
    await db.flush()


# ---------------------------------------------------------------- the jobs


async def _storage(services: Services, library_id: int) -> LibraryStorage:
    async with AsyncSession(services.engine) as db:
        library = await db.get(Library, library_id)
        assert library is not None  # performances.library_id is RESTRICT
        return await library_storage(services.instances, db, library)


async def _check_quiet(engine: AsyncEngine, performance_id: int, library_id: int) -> None:
    """Raise ``TrashBusy`` while a step of the chain, or a relayout, may still write files."""
    async with AsyncSession(engine) as db:
        step = await db.scalar(
            select(Job.kind)
            .where(
                Job.performance_id == performance_id,
                Job.kind.in_(_WRITERS),
                Job.status.in_(_STOPPING),
            )
            .limit(1)
        )
        relayout = await db.scalar(
            select(Job.id)
            .where(Job.library_id == library_id, Job.kind == RELAYOUT, Job.status.in_(_STOPPING))
            .limit(1)
        )
    if step is not None:
        raise TrashBusy(f"The performance's {step.rsplit('.', 1)[-1]} step is still stopping.")
    if relayout is not None:
        raise TrashBusy("The library's files are being moved to a new layout.")


async def _told(db: AsyncSession, job_id: int) -> bool:
    """Whether an earlier attempt of this job has already told the players."""
    payload = await db.scalar(select(Job.payload).where(Job.id == job_id))
    return bool((payload or {}).get("told"))


async def _mark_told(db: AsyncSession, job_id: int) -> None:
    payload = dict(await db.scalar(select(Job.payload).where(Job.id == job_id)) or {})
    payload["told"] = True
    await db.execute(update(Job).where(Job.id == job_id).values(payload=payload))


async def _update_file(engine: AsyncEngine, file_id: int, **values: Any) -> None:
    async with write_session(engine) as db:
        await db.execute(
            update(PublicationFile).where(PublicationFile.id == file_id).values(**values)
        )


def _is_ours(
    found: StoredObject | None, row: PublicationFile, ours: Mapping[str, AbstractSet[str]]
) -> bool:
    """Whether ``found``, at the row's key, is a file Boardtape wrote there (REC-4).

    ``ours`` is ``publish.written_by_boardtape``: the row's own hash, and the
    hash of a file that a publish stopped before its write was about to replace.
    """
    return found is not None and found.content_hash in ours.get(row.key_folded, ())


async def _trash_file(engine: AsyncEngine, storage: LibraryStorage, row: PublicationFile) -> bool:
    """Trash Boardtape's file at ``row.key``. False if it has gone meanwhile.

    The order is what makes it safe to stop anywhere: the id is recorded, the
    file moves, the row is marked.
    """
    trash_id = row.trash_key
    if trash_id is None:
        trash_id = secrets.token_hex(16)
        await _update_file(engine, row.id, trash_key=trash_id)
    else:  # an earlier attempt, or a restore, was stopped: clear what it left under the id
        await storage.purge(trash_id)
    try:
        await storage.trash(row.key, trash_id)
    except ObjectNotFoundError:
        await _update_file(engine, row.id, status=FileStatus.TRASHED, trash_key=None)
        return False
    await _update_file(engine, row.id, status=FileStatus.TRASHED)
    return True


async def _trash_files(
    services: Services, storage: LibraryStorage, performance_id: int, ctx: JobContext
) -> dict[str, int]:
    """Trash each of the performance's files not trashed yet; see the module docstring."""
    counts = {"trashed": 0, "left": 0}
    async with AsyncSession(services.engine) as db:
        files = await _files(db, performance_id)
        ours = await written_by_boardtape(db, performance_id, files)
    rows = [row for row in files if row.status != FileStatus.TRASHED]
    for row in rows:
        current = await storage.stat(row.key)
        if _is_ours(current, row, ours):
            ctx.progress(stage="trash", message=f"Moving the {row.rendition} file to the trash.")
            if await whole(_trash_file(services.engine, storage, row)):
                counts["trashed"] += 1
            continue
        if row.trash_key is not None:  # its move had finished, or a restore never moved it back
            await _update_file(services.engine, row.id, status=FileStatus.TRASHED)
            counts["trashed"] += 1
            continue
        counts["left"] += 1
        if current is not None:
            ctx.emit_warning(
                "trash.changed_outside",
                f"The file at {row.key} was changed outside Boardtape, so it was left where it is.",
                hint="Remove it yourself if it should go.",
            )
        await _update_file(services.engine, row.id, status=FileStatus.TRASHED)
    return counts


async def run_trash(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The ``performance.trash`` job. See the module docstring."""
    performance_id, library_id = job.performance_id, job.library_id
    if performance_id is None or library_id is None:
        return {"skipped": "no performance"}
    async with AsyncSession(services.engine) as db:
        state = await db.scalar(select(Performance.state).where(Performance.id == performance_id))
    if state is None:
        return {"skipped": "gone"}
    if state != PerformanceState.DELETED:
        return {"skipped": "restored"}
    await _check_quiet(services.engine, performance_id, library_id)
    storage = await _storage(services, library_id)
    counts = await _trash_files(services, storage, performance_id, ctx)

    told = False
    async with write_session(services.engine) as db:
        if not await _told(db, job.id):
            publication = await db.scalar(
                select(Publication).where(Publication.performance_id == performance_id)
            )
            files = await _files(db, performance_id)
            if publication is not None and files:
                library = await db.get(Library, library_id)
                assert library is not None
                change = PublishedChange(
                    event=PublishedEvent.DELETED,
                    publication_id=str(publication.id),
                    storage_id=str(library.storage_instance_id),
                    previous_paths={row.rendition: row.key for row in files},
                )
                told = bool(
                    await record_change(
                        db, library_id=library_id, publication_id=publication.id, change=change
                    )
                )
                publication.published_at = utcnow()  # releases the change to the players
            await _mark_told(db, job.id)
    if told:
        await queue_notify(
            services.backend,
            library_id=library_id,
            debounce=services.notify_debounce,
            created_by=job.created_by,
        )
    ctx.progress(1.0, stage="trash", message="Moved to the trash.")
    return counts


async def _settled_state(db: AsyncSession, performance_id: int, complete: bool) -> str:
    """*published* if every file is back and no step holds it, else *needs attention*.

    A step whose latest job failed or was cancelled holds it (PIPE-1), the
    import of its file from an import root among them.
    """
    if not complete:
        return PerformanceState.NEEDS_ATTENTION
    latest: dict[str, str] = {}
    for kind, status in await db.execute(
        select(Job.kind, Job.status)
        .where(Job.performance_id == performance_id, Job.kind.in_(STEPS))
        .order_by(Job.id)
    ):
        latest[kind] = status
    held = any(status in (JobStatus.FAILED, JobStatus.CANCELLED) for status in latest.values())
    return PerformanceState.NEEDS_ATTENTION if held else PerformanceState.PUBLISHED


async def _restore_files(
    services: Services, storage: LibraryStorage, performance_id: int, ctx: JobContext
) -> None:
    """Put each file with a trash id back at its key; see the module docstring."""
    async with AsyncSession(services.engine) as db:
        rows = await _files(db, performance_id)
        ours = await written_by_boardtape(db, performance_id, rows)
    for row in rows:
        if row.trash_key is None:  # it never went to the trash: is it at its key?
            if row.status != FileStatus.MISSING and await storage.stat(row.key) is None:
                await _update_file(services.engine, row.id, status=FileStatus.MISSING)
            continue
        ctx.progress(stage="restore", message=f"Putting the {row.rendition} file back.")
        status = FileStatus.UNCHECKED
        try:
            await storage.restore(row.trash_key, row.key)
        except (ObjectNotFoundError, ObjectExistsError) as exc:
            if _is_ours(await storage.stat(row.key), row, ours):
                # An earlier attempt put it back, or its move to the trash never
                # finished. Whatever is left under the id is a copy of it.
                await storage.purge(row.trash_key)
            elif isinstance(exc, ObjectNotFoundError):
                status = FileStatus.MISSING
            else:
                await _blocked(services.engine, row)
        except KeyConflictError:
            await _blocked(services.engine, row)
        await _update_file(services.engine, row.id, status=status, trash_key=None)


async def _blocked(engine: AsyncEngine, row: PublicationFile) -> NoReturn:
    """Stop the restore: something that is not Boardtape's is at the row's key."""
    await _update_file(engine, row.id, status=FileStatus.CONFLICTING)
    raise RestoreBlocked(row.key) from None


async def run_restore(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The ``performance.restore`` job. See the module docstring."""
    performance_id, library_id = job.performance_id, job.library_id
    if performance_id is None or library_id is None:
        return {"skipped": "no performance"}
    async with AsyncSession(services.engine) as db:
        state = await db.scalar(select(Performance.state).where(Performance.id == performance_id))
    if state is None:
        return {"skipped": "gone"}
    if state == PerformanceState.DELETED:
        return {"skipped": "deleted"}
    storage = await _storage(services, library_id)
    try:
        await _restore_files(services, storage, performance_id, ctx)
    except Exception as exc:
        if _final(exc, job):
            async with write_session(services.engine) as db:
                await db.execute(
                    update(Performance)
                    .where(
                        Performance.id == performance_id,
                        Performance.state != PerformanceState.DELETED,
                    )
                    .values(state=PerformanceState.NEEDS_ATTENTION)
                )
        raise

    told = False
    async with write_session(services.engine) as db:
        publication = await db.scalar(
            select(Publication).where(Publication.performance_id == performance_id)
        )
        files = await _files(db, performance_id)
        back = {row.rendition: row.key for row in files if row.status != FileStatus.MISSING}
        if publication is not None and back and not await _told(db, job.id):
            library = await db.get(Library, library_id)
            assert library is not None
            change = PublishedChange(
                event=PublishedEvent.CREATED,
                publication_id=str(publication.id),
                storage_id=str(library.storage_instance_id),
                paths=back,
            )
            told = bool(
                await record_change(
                    db, library_id=library_id, publication_id=publication.id, change=change
                )
            )
            publication.published_at = utcnow()
        await _mark_told(db, job.id)
        complete = (
            publication is not None
            and bool(files)
            and all(row.status != FileStatus.MISSING for row in files)
        )
        settled = await _settled_state(db, performance_id, complete)
        await db.execute(
            update(Performance)
            .where(Performance.id == performance_id, Performance.state != PerformanceState.DELETED)
            .values(state=settled)
        )
    if told:
        await queue_notify(
            services.backend,
            library_id=library_id,
            debounce=services.notify_debounce,
            created_by=job.created_by,
        )
    ctx.progress(1.0, stage="restore", message="Restored.")
    return {"restored": len(back), "missing": len(files) - len(back), "state": settled}


def _final(exc: BaseException, job: JobRecord) -> bool:
    """Whether the worker will record this failure as the job's last."""
    return not is_retryable(exc) or job.attempts >= job.max_attempts


def _remove_tree(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        shutil.rmtree(path)


def _remove_folders(work_dir: Path, data_dir: Path, performance_id: int, recordings: Sequence[int]):
    """The recordings' folders in the work directory, and the performance's artwork folder."""
    for recording_id in recordings:
        _remove_tree(work_dir / MEDIA_DIR / f"recording-{int(recording_id)}")
    _remove_tree(performance_dir(data_dir, performance_id, make=False))


async def run_purge(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The ``performance.purge`` job. See the module docstring."""
    performance_id, library_id = job.performance_id, job.library_id
    if performance_id is None or library_id is None:
        return {"skipped": "no performance"}
    async with AsyncSession(services.engine) as db:
        performance = await db.get(Performance, performance_id)
    if performance is None:
        return {"skipped": "gone"}
    if performance.state != PerformanceState.DELETED or performance.deleted_at is None:
        return {"skipped": "restored"}
    if performance.deleted_at > utcnow() - TRASH_RETENTION:
        return {"skipped": "not yet"}
    await _check_quiet(services.engine, performance_id, library_id)
    storage = await _storage(services, library_id)
    await _trash_files(services, storage, performance_id, ctx)

    async with AsyncSession(services.engine) as db:
        files = await _files(db, performance_id)
        recordings = list(
            await db.scalars(select(Recording.id).where(Recording.performance_id == performance_id))
        )
    purged = 0
    for row in files:
        if row.trash_key is not None:
            ctx.progress(stage="purge", message=f"Removing the {row.rendition} file for good.")
            await storage.purge(row.trash_key)
            purged += 1
    await asyncio.to_thread(
        _remove_folders, services.work_dir, services.data_dir, performance_id, recordings
    )
    async with write_session(services.engine) as db:
        current = await db.get(Performance, performance_id, with_for_update=True)
        if current is not None and current.state == PerformanceState.DELETED:
            await db.delete(current)
    ctx.progress(1.0, stage="purge", message="Removed for good.")
    return {"purged": purged, "recordings": len(recordings)}


# ---------------------------------------------------------------- the sweep


async def _latest_status(db: AsyncSession, performance_id: int, kind: str) -> str | None:
    return await db.scalar(
        select(Job.status)
        .where(Job.performance_id == performance_id, Job.kind == kind)
        .order_by(Job.id.desc())
        .limit(1)
    )


async def sweep_trash(
    engine: AsyncEngine,
    backend: JobBackend,
    *,
    now: dt.datetime,
    keep_for: dt.timedelta = TRASH_RETENTION,
) -> dict[str, int]:
    """Queue the purge, trash and restore jobs the trash needs now; return how many of each."""
    if now.tzinfo is None:
        raise ValueError("now must be an aware datetime")
    queued = {PURGE: 0, TRASH: 0, RESTORE: 0}
    pending = (
        exists()
        .where(
            PublicationFile.publication_id == Publication.id,
            Publication.performance_id == Performance.id,
        )
        .correlate(Performance)
    )
    async with AsyncSession(engine) as db:
        expired = list(
            await db.execute(
                select(Performance.id, Performance.library_id).where(
                    Performance.state == PerformanceState.DELETED,
                    Performance.deleted_at < now - keep_for,
                )
            )
        )
        untrashed = list(
            await db.execute(
                select(Performance.id, Performance.library_id).where(
                    Performance.state == PerformanceState.DELETED,
                    pending.where(PublicationFile.status != FileStatus.TRASHED),
                )
            )
        )
        unrestored = list(
            await db.execute(
                select(Performance.id, Performance.library_id).where(
                    Performance.state != PerformanceState.DELETED,
                    pending.where(
                        PublicationFile.status != FileStatus.TRASHED,
                        PublicationFile.trash_key.is_not(None),
                    ),
                )
            )
        )
        wanted: list[tuple[str, int, int]] = [(PURGE, pid, lid) for pid, lid in expired]
        for kind, rows in ((TRASH, untrashed), (RESTORE, unrestored)):
            for pid, lid in rows:
                latest = await _latest_status(db, pid, kind)
                if latest not in (*ACTIVE_STATUSES, JobStatus.FAILED, JobStatus.CANCELLED):
                    wanted.append((kind, pid, lid))
    for kind, performance_id, library_id in wanted:
        await queue_trash_job(
            backend, kind, performance_id=performance_id, library_id=library_id, created_by=None
        )
        queued[kind] += 1
    return queued


class TrashSweep:
    """Runs ``sweep_trash`` once when started, then every ``every``.

    A failed run is logged and tried again at the next interval; it never
    stops the loop.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        backend: JobBackend,
        *,
        clock: Clock = SYSTEM_CLOCK,
        every: dt.timedelta = RUN_EVERY,
    ) -> None:
        if every <= dt.timedelta(0):
            raise ValueError("every must be positive")
        self._engine = engine
        self._backend = backend
        self._clock = clock
        self._every = every
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def run_once(self) -> Mapping[str, int]:
        queued = await sweep_trash(self._engine, self._backend, now=self._clock())
        if queued[PURGE]:
            log.info("Queued the purge of %d performances deleted 30 days ago.", queued[PURGE])
        return queued

    async def start(self) -> None:
        """Start the loop in the background. Once only."""
        if self._task is not None:
            raise RuntimeError("the trash sweep has already been started")
        self._task = asyncio.create_task(self._loop(), name="boardtape-trash-sweep")

    async def stop(self) -> None:
        """Stop the loop, and wait for a run in progress to end."""
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_once()
            except Exception:
                log.exception("Sweeping the trash failed; trying again later.")
            await self._clock.sleep(self._every.total_seconds())
