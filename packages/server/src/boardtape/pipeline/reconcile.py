# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Reconciliation: checking a library's files against what Boardtape published (REC-1 to REC-6).

**The check job**, ``library.check``, compares each publication's recorded
keys and content hashes with what the library's storage holds, and records
for each file what it found in ``publication_files.status`` and
``checked_at`` (and ``publications.checked_at``). It runs for one library, or
for one performance when the job names one (REC-2), on request
(``request_check``) or on the library's schedule (REC-9, ``set_check_schedule``,
off until the operator turns it on). It reads the library and never writes to
it (REC-1): only the database changes.

Each file is one of:

- **unchanged**: the file at its key has its recorded hash;
- **changed**: a file is at its key with another hash, changed outside Boardtape;
- **missing**: nothing is at its key;
- **conflicting**: nothing Boardtape can use is at its key, but something else
  takes its place: a folder at that path, or a file whose name differs from it
  only in letter case (PUB-9). Only a file that is missing is looked at for
  this, through one listing of the library, made once per job.

Files Boardtape did not publish are never listed, reported or touched (REC-4):
the listing only tells a missing file from a conflicting one.

**Not checked**: a performance in the trash or a trashed file (REC-7), a
publication whose publish never finished, and one whose chain is running,
whose files may be half written. A row that a publish changed while the job
was reading it keeps what the publish recorded. Each is counted in the result.

**Storage unreachable** (ARC-5). The job runs the storage instance's health
check first (CFG-5) and records its result with the time, as *Check* on the
plugin instance does: that is where the performance page's "storage
unreachable" comes from, and when it was observed. A check is the usual way it
runs, so the page's signal is as fresh as the last check. A storage that fails
it, or that fails while the job reads it, stops the job before it records
anything about the files: an unmounted volume never makes every file missing.

**The report** is the job's result: the counts of each finding, the
publications checked and skipped, and the files that are not unchanged, each
with its performance (REC-2). A job warning names each performance with such a
file, so Activity shows them.

**Repair** is a republish (REC-3), through ``republish.request_republish``:
the publish writes the missing files again from the working copy, and leaves a
changed file alone unless the operator confirmed overwriting that file. A
confirmation (``confirm_overwrite``) takes the file as it is now for one that
Boardtape may replace: its recorded hash becomes the one found, so the publish
replaces it; a file changed again since is refused again. A repair that has
nothing left to do writes nothing, records no change and notifies no player
(REC-5): the publish skips each file that is already there. A republish whose
working copy is gone cannot render (REC-6): ``source_audio`` says so, and
whether the source item is known, so it can be downloaded again
(``download_again``).

**The trash** (6.6). A performance in the trash, or one with files still in
the library's trash, because it is being deleted or restored, or its restore
stopped on a file in the way, is neither checked nor repaired
(``in_trash``): its files are not where its rows say. The check skips it
(``deleted``, ``restoring``), and the routes refuse it.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import (
    HealthStatus,
    JobContext,
    KeyConflictError,
    PluginError,
    PluginHealth,
    StoredObject,
)

from ..db.models import (
    FileStatus,
    Job,
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    PluginInstance,
    PluginKind,
    Publication,
    PublicationFile,
    Recording,
    Schedule,
    utcnow,
)
from ..errors import BoardtapeError
from ..jobs.backend import JobBackend, JobRecord, JobSpec
from ..jobs.scheduler import next_run_after
from .core import CHAIN, DOWNLOAD, REPUBLISH, Services, enqueue_chain, write_session
from .layout import fold_key
from .media import working_copy_in_place
from .storage import LibraryStorage, library_storage
from .trash import RESTORE, TRASH

__all__ = [
    "CHECK",
    "DOWNLOAD_AGAIN",
    "Finding",
    "Seen",
    "SourceAudio",
    "StorageUnreachable",
    "chain_active",
    "check_key",
    "check_schedule",
    "confirm_overwrite",
    "download_again",
    "in_trash",
    "look_at",
    "request_check",
    "run_check",
    "set_check_schedule",
    "source_audio",
    "stalled",
    "undo_confirmation",
]

log = logging.getLogger(__name__)

#: The job kind.
CHECK: Final = "library.check"

#: What the check found for one file (REC-1).
Finding = Literal["unchanged", "missing", "changed", "conflicting"]

#: The order the result counts them in.
FINDINGS: Final[tuple[Finding, ...]] = ("unchanged", "missing", "changed", "conflicting")

#: The most files the result lists; ``more`` counts the rest.
MAX_ITEMS: Final = 500

#: The statuses of a job that may still run.
_ACTIVE: Final = (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.CANCELLING)

#: The steps ``download_again`` queues, in order.
DOWNLOAD_AGAIN: Final = CHAIN[CHAIN.index(DOWNLOAD) :]


class StorageUnreachable(BoardtapeError):
    """The library's storage failed its health check, or failed while it was read (ARC-5)."""

    code = "check.storage_unreachable"


def check_key(library_id: int, performance_id: int | None = None) -> str:
    """The dedupe key of a check of a library, or of one of its performances."""
    if performance_id is not None:
        return f"{CHECK}:performance:{int(performance_id)}"
    return f"{CHECK}:library:{int(library_id)}"


async def request_check(
    backend: JobBackend,
    *,
    library_id: int,
    performance_id: int | None = None,
    created_by: int | None = None,
) -> JobRecord:
    """Queue a check of the library, or of one performance; the active one if there is one."""
    enqueued = await backend.enqueue(
        JobSpec(
            kind=CHECK,
            library_id=library_id,
            performance_id=performance_id,
            dedupe_key=check_key(library_id, performance_id),
            created_by=created_by,
        )
    )
    return enqueued.job


# ---------------------------------------------------------------- the schedule (REC-9)


async def check_schedule(db: AsyncSession, library_id: int) -> Schedule | None:
    """The library's scheduled check, if one was ever set; ``None`` means off (REC-9)."""
    return await db.scalar(
        select(Schedule)
        .where(Schedule.kind == CHECK, Schedule.library_id == library_id)
        .order_by(Schedule.id)
        .limit(1)
    )


async def set_check_schedule(
    db: AsyncSession,
    library_id: int,
    *,
    enabled: bool,
    cron: str,
    timezone: str,
    now: dt.datetime,
    created_by: int | None = None,
) -> Schedule:
    """Turn the library's scheduled check on or off, or change when it runs (REC-9).

    ``cron`` and ``timezone`` must have been checked (``upcoming_runs``). The
    first run is the first run time after ``now``; a schedule turned off has
    no next run.
    """
    schedule = await check_schedule(db, library_id)
    if schedule is None:
        schedule = Schedule(kind=CHECK, library_id=library_id, created_by=created_by)
        db.add(schedule)
    schedule.enabled = enabled
    schedule.cron = cron
    schedule.timezone = timezone
    schedule.next_run_at = next_run_after(cron, timezone, now) if enabled else None
    schedule.updated_at = now
    await db.flush()
    return schedule


# ---------------------------------------------------------------- repair


@dataclass(frozen=True)
class SourceAudio:
    """Whether a performance can be rendered again, and if not, downloaded again (REC-6)."""

    #: The working copy is in place, so a republish can render.
    kept: bool
    #: The source item is known and its source instance exists, so it can be downloaded again.
    downloadable: bool


async def source_audio(db: AsyncSession, work_dir: Path, performance_id: int) -> SourceAudio:
    """``SourceAudio`` for the performance's first recording; both false when it has none."""
    recording = await db.scalar(
        select(Recording).where(Recording.performance_id == performance_id).order_by(Recording.id)
    )
    if recording is None:
        return SourceAudio(kept=False, downloadable=False)
    kept = await working_copy_in_place(work_dir, recording)
    source = (
        await db.get(PluginInstance, recording.source_instance_id)
        if recording.source_instance_id is not None
        else None
    )
    downloadable = (
        recording.origin == "download" and source is not None and source.kind == PluginKind.SOURCE
    )
    return SourceAudio(kept=kept, downloadable=downloadable)


async def in_trash(db: AsyncSession, performance_id: int) -> bool:
    """Whether some of the performance's files are, or are going, in the trash (REC-7, REC-8).

    So while it is being deleted, while a restore runs, and when a restore
    stopped on a file in the way, until that is moved and the restore retried.
    Its files are then not where its rows say: nothing checks or repairs them.
    """
    found = await db.scalar(
        select(PublicationFile.id)
        .join(Publication, PublicationFile.publication_id == Publication.id)
        .where(Publication.performance_id == performance_id, PublicationFile.trash_key.is_not(None))
        .limit(1)
    )
    if found is not None:
        return True
    job = await db.scalar(
        select(Job.id)
        .where(
            Job.performance_id == performance_id,
            Job.kind.in_((TRASH, RESTORE)),
            Job.status.in_(_ACTIVE),
        )
        .limit(1)
    )
    return job is not None


async def chain_active(
    db: AsyncSession, performance_id: int, *, besides: Collection[int] = ()
) -> bool:
    """Whether a step of the performance's chain, or its republish, may still run.

    ``besides`` names jobs not to count, such as the ``stalled`` ones.
    """
    statement = select(Job.id).where(
        Job.performance_id == performance_id,
        Job.kind.in_((*CHAIN, REPUBLISH)),
        Job.status.in_(_ACTIVE),
    )
    if besides:
        statement = statement.where(Job.id.not_in(besides))
    return await db.scalar(statement.limit(1)) is not None


async def stalled(db: AsyncSession, performance_id: int) -> list[int]:
    """The performance's queued steps, and republish, that wait for good, by id (#395).

    A job runs only once the job it waits on (``depends_on``) has succeeded.
    So a queued step that waits on a step that failed or was cancelled, or on
    another queued step that does, runs only once an operator retries that
    step: a publish queued behind a render that failed because the working
    copy is gone (REC-6) never runs. A running job is never stalled.
    """
    rows = (
        await db.execute(
            select(Job.id, Job.status, Job.depends_on_id).where(
                Job.performance_id == performance_id,
                Job.kind.in_((*CHAIN, REPUBLISH)),
                Job.status.in_(_ACTIVE),
            )
        )
    ).all()
    waits = {job_id: on for job_id, status, on in rows if status == JobStatus.QUEUED}
    others = {on for on in waits.values() if on is not None and on not in waits}
    ended = (
        {
            job_id
            for job_id, status in (
                await db.execute(select(Job.id, Job.status).where(Job.id.in_(others)))
            ).all()
            if status in (JobStatus.FAILED, JobStatus.CANCELLED)
        }
        if others
        else set()
    )
    found: dict[int, bool] = {}

    def waits_for_good(job_id: int) -> bool:
        if job_id not in found:
            found[job_id] = False  # ends a cycle, which enqueue cannot make
            depends_on = waits[job_id]
            found[job_id] = depends_on is not None and (
                depends_on in ended or (depends_on in waits and waits_for_good(depends_on))
            )
        return found[job_id]

    return sorted(job_id for job_id in waits if waits_for_good(job_id))


async def download_again(
    backend: JobBackend,
    *,
    performance_id: int,
    library_id: int,
    created_by: int | None = None,
    replacing: Sequence[int] = (),
) -> dict[str, int]:
    """Queue download, probe, plan, render and publish (REC-6); each step's id by kind.

    The caller checks first that the source is known and that no step of the
    chain is active but the ``stalled`` ones, which it passes as
    ``replacing``. Those are cancelled first, each with the steps behind it,
    and the new chain stands in for them: its plan reads the performance
    afresh, so it publishes every change they would have (PIPE-4). Without
    that, the new publish would find the stalled one by its dedupe key and
    wait behind it (#395). A download whose working copy is in place
    downloads nothing (``media.run_download``).
    """
    for job_id in sorted(replacing):
        await backend.cancel(job_id)  # one cancelled with an earlier one is left as it is
    return await enqueue_chain(
        backend,
        performance_id=performance_id,
        library_id=library_id,
        kinds=DOWNLOAD_AGAIN,
        after=None,
        created_by=created_by,
    )


@dataclass(frozen=True)
class Seen:
    """One published file as the library holds it now, for ``confirm_overwrite``."""

    file_id: int
    key: str
    content_hash: str
    found: StoredObject | None


async def look_at(storage: LibraryStorage, rows: Sequence[PublicationFile]) -> list[Seen]:
    """What the library holds now at each of ``rows``' keys."""
    seen: list[Seen] = []
    for row in rows:
        seen.append(Seen(row.id, row.key, row.content_hash, await storage.stat(row.key)))
    return seen


async def confirm_overwrite(
    db: AsyncSession, publication_id: int, seen: Sequence[Seen]
) -> list[int]:
    """Let the next publish replace each file in ``seen`` that is changed outside Boardtape (REC-3).

    A file is taken as it is now: its row's hash and size become the ones
    found, so the publish, which replaces only files Boardtape wrote, replaces
    it. A file that is gone, back to its recorded content, or whose row
    changed since it was looked at, is left as it is. Returns the ids taken.
    """
    taken: list[int] = []
    for item in seen:
        found = item.found
        if found is None or found.content_hash is None or found.content_hash == item.content_hash:
            continue
        row = await db.get(PublicationFile, item.file_id)
        if (
            row is None
            or row.publication_id != publication_id
            or row.key != item.key
            or row.content_hash != item.content_hash
        ):
            continue
        row.content_hash = found.content_hash
        row.size = found.size
        row.status = FileStatus.UNCHECKED
        taken.append(row.id)
    await db.flush()
    return taken


async def undo_confirmation(
    db: AsyncSession, publication_id: int, seen: Sequence[Seen], taken: Sequence[int]
) -> None:
    """Undo ``confirm_overwrite`` for the files it took that still have the hash it gave them."""
    by_id = {item.file_id: item for item in seen}
    for file_id in taken:
        row = await db.get(PublicationFile, file_id)
        item = by_id.get(file_id)
        if row is None or item is None or item.found is None:
            continue
        if row.publication_id != publication_id:
            continue
        if row.content_hash == item.found.content_hash:
            row.content_hash = item.content_hash
            row.status = FileStatus.CHANGED
    await db.flush()


# ---------------------------------------------------------------- the job


@dataclass(frozen=True)
class _Snapshot:
    """A publication as the job read it."""

    publication_id: int
    performance_id: int
    name: str
    files: Mapping[int, tuple[str, str, str, int]]  # file id -> (rendition, key, hash, size)


@dataclass
class _Report:
    """What the job found, as its result gives it."""

    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(FINDINGS, 0))
    checked: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    items: list[dict[str, Any]] = field(default_factory=list)
    more: int = 0

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1

    def result(self, library_id: int, performance_id: int | None) -> dict[str, Any]:
        return {
            "library_id": library_id,
            "performance_id": performance_id,
            "counts": self.counts,
            "publications": {"checked": self.checked, "skipped": self.skipped},
            "items": self.items,
            "more": self.more,
        }


def _name(performance: Performance) -> str:
    names = " - ".join(v for v in (performance.performer, performance.title) if v)
    return f'performance {performance.id} ("{names}")' if names else f"performance {performance.id}"


class _Listing:
    """The library's keys, case-folded, read once and only if a file is missing."""

    def __init__(self, storage: LibraryStorage) -> None:
        self._storage = storage
        self._keys: set[str] | None = None
        self._folders: set[str] = set()

    async def takes_place_of(self, key: str) -> bool:
        """Whether something other than a file at ``key`` is where it should be (PUB-9)."""
        if self._keys is None:
            keys: set[str] = set()
            async for found in self._storage.iter_objects(""):
                folded = fold_key(found.key)
                keys.add(folded)
                parts = folded.split("/")
                self._folders.update("/".join(parts[:n]) for n in range(1, len(parts)))
            self._keys = keys
        folded = fold_key(key)
        return folded in self._keys or folded in self._folders


async def _find(
    storage: LibraryStorage, listing: _Listing, key: str, content_hash: str, size: int
) -> Finding:
    """What is at ``key``, against the recorded hash (REC-1)."""
    try:
        found = await storage.stat(key)
    except KeyConflictError:
        return "conflicting"
    if found is not None:
        if found.content_hash is None:  # a driver that cannot tell: the size is all there is
            return "unchanged" if found.size == size else "changed"
        return "unchanged" if found.content_hash == content_hash else "changed"
    return "conflicting" if await listing.takes_place_of(key) else "missing"


async def _health(services: Services, library: Library) -> PluginHealth:
    """Run the storage instance's health check and record it with the time (CFG-5)."""
    # ``check_health`` commits before it waits for the plugin, then reads the row.
    async with AsyncSession(services.engine, expire_on_commit=False) as db:
        row = await db.get(PluginInstance, library.storage_instance_id)
        assert row is not None  # libraries.storage_instance_id is RESTRICT
        health = await services.instances.check_health(db, row)
    await _record_health(services.engine, library.storage_instance_id, health)
    return health


async def _record_health(engine: AsyncEngine, instance_id: int, health: PluginHealth) -> None:
    async with write_session(engine) as db:
        row = await db.get(PluginInstance, instance_id)
        if row is not None:
            row.last_health = health.model_dump(mode="json")
            row.health_checked_at = utcnow()


def _unreachable(message: str | None, hint: str | None) -> StorageUnreachable:
    return StorageUnreachable(
        f"The library's storage could not be read{': ' + message if message else ''}. "
        "No file was checked.",
        hint=hint
        or "Check that the library's folder or share is mounted and readable, then check again.",
    )


async def _publication_ids(
    engine: AsyncEngine, library_id: int, performance_id: int | None
) -> list[int]:
    async with AsyncSession(engine) as db:
        statement = select(Publication.id).where(Publication.library_id == library_id)
        if performance_id is not None:
            statement = statement.where(Publication.performance_id == performance_id)
        return list((await db.scalars(statement.order_by(Publication.id))).all())


async def _snapshot(engine: AsyncEngine, publication_id: int) -> _Snapshot | str:
    """The publication's files to check, or why it is not checked."""
    async with AsyncSession(engine) as db:
        publication = await db.get(Publication, publication_id)
        if publication is None:
            return "gone"
        performance = await db.get(Performance, publication.performance_id)
        if performance is None or performance.state == PerformanceState.DELETED:
            return "deleted"
        if await in_trash(db, performance.id):
            return "restoring"
        if publication.published_at is None:
            return "not_published"
        if await chain_active(db, performance.id):
            return "publishing"
        rows = (
            await db.scalars(
                select(PublicationFile)
                .where(PublicationFile.publication_id == publication_id)
                .order_by(PublicationFile.id)
            )
        ).all()
        files = {
            row.id: (row.rendition, row.key, row.content_hash, row.size)
            for row in rows
            if row.status != FileStatus.TRASHED and not row.trash_key
        }
        if not files:
            return "deleted"
        return _Snapshot(publication_id, performance.id, _name(performance), files)


async def _record(
    engine: AsyncEngine, snapshot: _Snapshot, found: Mapping[int, Finding]
) -> dict[int, Finding]:
    """Record what was found, for each row still as it was read; those rows' findings."""
    now = utcnow()
    recorded: dict[int, Finding] = {}
    async with write_session(engine) as db:
        publication = await db.get(Publication, snapshot.publication_id)
        if publication is None:
            return recorded
        for file_id, finding in found.items():
            row = await db.get(PublicationFile, file_id)
            _, key, content_hash, _ = snapshot.files[file_id]
            if row is None or row.key != key or row.content_hash != content_hash:
                continue  # a publish changed it meanwhile: what it recorded stands
            if row.status == FileStatus.TRASHED or row.trash_key:
                continue
            row.status = finding
            row.checked_at = now
            recorded[file_id] = finding
        publication.checked_at = now
    return recorded


async def run_check(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The check job. See the module docstring."""
    report = _Report()
    if job.library_id is None:
        return report.result(0, job.performance_id)
    library_id, performance_id = job.library_id, job.performance_id
    async with AsyncSession(services.engine) as db:
        library = await db.get(Library, library_id)
    if library is None:
        return report.result(library_id, performance_id)

    ctx.progress(0.0, stage="check", message="Checking the library's storage.")
    health = await _health(services, library)
    if health.status == HealthStatus.FAIL:
        raise _unreachable(health.message, health.hint)
    async with AsyncSession(services.engine) as db:
        storage = await library_storage(services.instances, db, library)
    listing = _Listing(storage)

    ids = await _publication_ids(services.engine, library_id, performance_id)
    for done, publication_id in enumerate(ids):
        ctx.progress(
            done / len(ids),
            stage="check",
            message="Comparing the published files with the library.",
            done=done,
            total=len(ids),
        )
        snapshot = await _snapshot(services.engine, publication_id)
        if isinstance(snapshot, str):
            report.skip(snapshot)
            continue
        found: dict[int, Finding] = {}
        try:
            for file_id, (_, key, content_hash, size) in snapshot.files.items():
                found[file_id] = await _find(storage, listing, key, content_hash, size)
        except PluginError as exc:
            failed = PluginHealth(status=HealthStatus.FAIL, message=exc.message, hint=exc.hint)
            await _record_health(services.engine, library.storage_instance_id, failed)
            raise _unreachable(exc.message, exc.hint) from exc
        recorded = await _record(services.engine, snapshot, found)
        if not recorded:
            report.skip("publishing")
            continue
        report.checked += 1
        problems: dict[str, int] = {}
        for file_id, finding in recorded.items():
            report.counts[finding] += 1
            if finding == "unchanged":
                continue
            problems[finding] = problems.get(finding, 0) + 1
            rendition, key, _, _ = snapshot.files[file_id]
            if len(report.items) >= MAX_ITEMS:
                report.more += 1
                continue
            report.items.append(
                {
                    "publication_id": snapshot.publication_id,
                    "performance_id": snapshot.performance_id,
                    "file_id": file_id,
                    "rendition": rendition,
                    "key": key,
                    "status": finding,
                }
            )
        if problems:
            said = ", ".join(f"{count} {finding}" for finding, count in problems.items())
            ctx.emit_warning(
                "check.files_not_unchanged",
                f"{snapshot.name[0].upper()}{snapshot.name[1:]}: {said}.",
                hint="Open the performance to see each file and republish it.",
            )

    total = len(ids)
    ctx.progress(1.0, stage="check", message="Checked.", done=total, total=total)
    return report.result(library_id, performance_id)
