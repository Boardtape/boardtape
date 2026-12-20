# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Moving a library's files to the paths its layout now gives (PUB-12).

Changing a library's layout moves nothing (``PATCH /api/v1/libraries/{id}``):
the new layout applies to what is published from then on. Moving what is
already published is a separate, explicit action, ``POST
/api/v1/libraries/{id}/relayout``, which queues this job, ``library.relayout``.
It has a library and no performance, like the notify job, and is not a step of
any performance's chain.

**For each publication** of the library, in order of id, the job works out
the keys the layout now gives its renditions, as the plan job does
(``layout.render_key``, folders spelled as the library already spells them,
the sidecars beside the audio). A rendition whose key is the same, compared
case-folded (PUB-9), stays. For the others, each step safe to run again:

1. **Check.** Each file must still be the one Boardtape wrote, at its recorded
   key with its recorded hash, and its new key must be free in the library or
   already hold that file. A file someone changed or removed outside
   Boardtape, or a new key that holds a file Boardtape did not publish, leaves
   the whole publication where it is (REC-4): the job says so in a warning.
2. **Claim.** In one transaction that begins ``IMMEDIATE`` (rule 12): refuse a
   new key another performance publishes to (PUB-7, ``check_paths_free``),
   record the new keys, record the change for the library's players (a
   ``moved`` change with the old paths, ``notify.record_change``), and write
   the moves into this job's own payload. Claiming before moving means no
   publish of another performance can write to a key while it is being moved
   into; the payload means a job that dies before it has moved every file
   finds, when it runs again, what it still has to move.
3. **Move** each file with the storage driver's ``move``, which checks the
   library's marker (PUB-8) and never replaces a file. A move that finds its
   file already at the new key (a publish wrote it meanwhile, or an earlier
   attempt moved it) deletes the old copy only if it is still the one
   Boardtape wrote (REC-4). A new key that holds someone else's file by then
   is left alone and the file recorded as *conflicting*.
4. **Done.** In one transaction: the moves leave the payload, and the
   publication's ``published_at`` is set, which releases the change to the
   players. The library's notify job is queued (``notify.queue_notify``). A
   cancel waits for the publication in hand to reach this step.

**Republished instead.** Two kinds of publication are republished
(``republish.request_republish``) rather than moved, since its plan then
reads the new layout and its publish moves the files itself, telling the
players the old and the new paths: one whose chain is running (a move would
race its publish), and one whose audio file is renamed while it has a CUE
sheet, which names the audio file and so must be made again. A publish that
an operator's cancel holds is not queued again (PIPE-1): the job says so.

**Left alone**, with a warning: a publication never published (its
publish failed or was cancelled), and one whose new key another
performance takes, as a publish would be refused (PUB-7). Two publications
that the new layout gives the same path are both left where they are when
the other still holds it; a key that a later move frees is tried again once
the others have moved.
A deleted or trashed performance's files are not moved.

**One at a time.** The job's dedupe key is ``library.relayout:library:<id>``.
Asking again while one is queued returns it; while one is running, queues
one behind it that waits for it (``request_relayout``), so a layout changed
again meanwhile is applied too.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath
from typing import Any, Final, Literal, cast

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import (
    JobContext,
    ObjectExistsError,
    ObjectNotFoundError,
    PublishedChange,
    PublishedEvent,
    StorageDriver,
)

from ..db.models import (
    FileStatus,
    Job,
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    PluginInstance,
    Publication,
    PublicationFile,
    Recording,
    utcnow,
)
from ..jobs.backend import JobBackend, JobRecord, JobSpec
from .core import CHAIN, REPUBLISH, Services, write_session
from .layout import (
    LayoutFields,
    PathTaken,
    case_normalised,
    check_paths_free,
    fold_key,
    publication_keys,
    render_key,
)
from .notify import queue_notify, record_change
from .republish import request_republish

__all__ = ["RELAYOUT", "relayout_key", "request_relayout", "run_relayout"]

log = logging.getLogger(__name__)

#: The job kind.
RELAYOUT: Final = "library.relayout"

#: How many follow-up keys ``request_relayout`` tries, as ``queue_notify`` does.
_FOLLOW_UPS: Final = 8

#: The job statuses of a performance's chain that mean a publish may still run.
_ACTIVE: Final = (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.CANCELLING)

#: What happened to one publication.
Outcome = Literal[
    "moved",
    "unchanged",
    "republished",
    "held",
    "not_published",
    "changed_outside",
    "destination_taken",
    "path_taken",
    "busy",
    "gone",
]

#: The warning each outcome that leaves a publication's files where they are gives.
_WARNINGS: Final[Mapping[str, tuple[str, str, str | None]]] = {
    "held": (
        "relayout.held",
        "{name} is being published, and a cancel holds its publish, so its files were "
        "left where they are.",
        "Retry its cancelled step, which publishes it at the new paths.",
    ),
    "not_published": (
        "relayout.not_published",
        "{name} has not been published, so its files were left where they are.",
        "Retry its failed or cancelled step: its publish uses the new layout.",
    ),
    "changed_outside": (
        "relayout.changed_outside",
        "A file of {name} was changed or removed outside Boardtape, so its files were "
        "left where they are.",
        None,
    ),
    "destination_taken": (
        "relayout.destination_taken",
        "A new path of {name} already holds a file Boardtape did not publish, so its "
        "files were left where they are.",
        "Move or rename that file, then move the library's files again.",
    ),
    "path_taken": (
        "relayout.path_taken",
        "Another performance already publishes to a new path of {name}, so its files "
        "were left where they are.",
        "Change one of the two performances, or the layout, then move the library's files again.",
    ),
    "busy": (
        "relayout.busy",
        "{name} changed while its files were being moved, so they were left where they are.",
        "Move the library's files again.",
    ),
}


def relayout_key(library_id: int, after: int | None = None) -> str:
    """The dedupe key of a library's relayout job; ``after`` names the running job it follows."""
    key = f"{RELAYOUT}:library:{int(library_id)}"
    return key if after is None else f"{key}:after:{int(after)}"


async def request_relayout(
    backend: JobBackend, *, library_id: int, created_by: int | None = None
) -> JobRecord:
    """The library's queued relayout job: the one already waiting, or a new one.

    A job that is already running read some publications under the layout it
    started with, so a request while it runs queues one more behind it, which
    waits for it (``depends_on``), under a key that names it.
    """
    after: int | None = None
    job: JobRecord | None = None
    for _ in range(_FOLLOW_UPS):
        enqueued = await backend.enqueue(
            JobSpec(
                kind=RELAYOUT,
                library_id=library_id,
                dedupe_key=relayout_key(library_id, after),
                # A cancelling job ends cancelled, which would hold its follower for good.
                depends_on=after if job is not None and job.status == JobStatus.RUNNING else None,
                created_by=created_by,
            )
        )
        job = enqueued.job
        if job.status == JobStatus.QUEUED:
            return job
        after = job.id
    log.warning("library %s: no relayout job could be queued behind the running ones", library_id)
    assert job is not None
    return job


# ---------------------------------------------------------------- the job


@dataclass(frozen=True)
class _Move:
    """One file to move, as the job's payload keeps it."""

    rendition: str
    old: str
    new: str
    content_hash: str


@dataclass(frozen=True)
class _Snapshot:
    """A publication as the job read it, before it claims anything."""

    publication_id: int
    performance_id: int
    library_id: int
    name: str
    layout: str
    files: Mapping[str, tuple[str, str]]  # rendition -> (key, content hash)
    keys: Mapping[str, str]  # rendition -> the key the layout now gives
    published: bool
    chain_active: bool


@dataclass
class _Tally:
    """What the job did, as its result gives it."""

    counts: dict[str, int] = field(default_factory=dict)
    left: list[dict[str, Any]] = field(default_factory=list)

    def add(self, outcome: Outcome, snapshot: _Snapshot | None, ctx: JobContext) -> None:
        self.counts[outcome] = self.counts.get(outcome, 0) + 1
        if snapshot is None or outcome not in _WARNINGS:
            return
        self.left.append(
            {
                "publication_id": snapshot.publication_id,
                "performance_id": snapshot.performance_id,
                "reason": outcome,
            }
        )
        code, message, hint = _WARNINGS[outcome]
        ctx.emit_warning(code, message.format(name=snapshot.name), hint=hint)

    def result(self) -> dict[str, Any]:
        return {"counts": self.counts, "left": self.left}


def _name(performance: Performance) -> str:
    names = " - ".join(v for v in (performance.performer, performance.title) if v)
    return f'performance {performance.id} ("{names}")' if names else f"performance {performance.id}"


async def _driver(services: Services, library: Library) -> StorageDriver:
    async with AsyncSession(services.engine) as db:
        row = await db.get(PluginInstance, library.storage_instance_id)
        assert row is not None  # libraries.storage_instance_id is RESTRICT
        return cast(StorageDriver, await services.instances.get(db, row))


async def _chain_active(db: AsyncSession, performance_id: int) -> bool:
    """Whether a step of the performance's chain, or its republish, may still run."""
    found = await db.scalar(
        select(Job.id)
        .where(
            Job.performance_id == performance_id,
            Job.kind.in_((*CHAIN, REPUBLISH)),
            Job.status.in_(_ACTIVE),
        )
        .limit(1)
    )
    return found is not None


async def _pending(engine: AsyncEngine, job_id: int) -> dict[int, list[_Move]]:
    """The moves an earlier attempt of this job claimed and did not finish."""
    async with AsyncSession(engine) as db:
        payload = await db.scalar(select(Job.payload).where(Job.id == job_id))
    stored: Mapping[str, Sequence[Mapping[str, str]]] = (payload or {}).get("pending") or {}
    return {int(pid): [_Move(**move) for move in moves] for pid, moves in stored.items()}


async def _set_pending(
    db: AsyncSession, job_id: int, publication_id: int, moves: Sequence[_Move]
) -> None:
    """Write, or with no ``moves`` remove, one publication's moves in the job's payload."""
    payload = dict(await db.scalar(select(Job.payload).where(Job.id == job_id)) or {})
    pending = dict(payload.get("pending") or {})
    if moves:
        pending[str(publication_id)] = [asdict(move) for move in moves]
    else:
        pending.pop(str(publication_id), None)
    payload["pending"] = pending
    await db.execute(update(Job).where(Job.id == job_id).values(payload=payload))


async def _snapshot(engine: AsyncEngine, publication_id: int) -> _Snapshot | None:
    """The publication and where its files now go; ``None`` when it has none to move."""
    async with AsyncSession(engine) as db:
        publication = await db.get(Publication, publication_id)
        if publication is None:
            return None
        performance = await db.get(Performance, publication.performance_id)
        library = await db.get(Library, publication.library_id)
        recording = await db.scalar(
            select(Recording)
            .where(Recording.performance_id == publication.performance_id)
            .order_by(Recording.id)
        )
        rows = list(
            (
                await db.scalars(
                    select(PublicationFile).where(PublicationFile.publication_id == publication_id)
                )
            ).all()
        )
        if (
            performance is None
            or library is None
            or recording is None
            or performance.state == PerformanceState.DELETED
            or not rows
            or any(row.status == FileStatus.TRASHED or row.trash_key for row in rows)
        ):
            return None
        audio_key = render_key(
            library.path_layout,
            LayoutFields(
                performer=performance.performer,
                title=performance.title,
                date=performance.performed_on,
                source_id=recording.external_id,
            ),
        )
        keys = publication_keys(await case_normalised(db, library.id, audio_key))
        return _Snapshot(
            publication_id=publication_id,
            performance_id=performance.id,
            library_id=library.id,
            name=_name(performance),
            layout=library.path_layout,
            files={row.rendition: (row.key, row.content_hash) for row in rows},
            keys={row.rendition: keys[row.rendition] for row in rows if row.rendition in keys},
            published=publication.published_at is not None,
            chain_active=await _chain_active(db, performance.id),
        )


def _moves(snapshot: _Snapshot) -> list[_Move]:
    """The files whose key the layout changes; letter case alone is no change (PUB-9)."""
    return [
        _Move(rendition, key, snapshot.keys[rendition], content_hash)
        for rendition, (key, content_hash) in snapshot.files.items()
        if rendition in snapshot.keys and fold_key(snapshot.keys[rendition]) != fold_key(key)
    ]


def _renames_audio_with_cue(snapshot: _Snapshot, moves: Sequence[_Move]) -> bool:
    """Whether the audio's file name changes while a CUE sheet, which names it, is published."""
    if "cue" not in snapshot.files:
        return False
    return any(
        move.rendition == "audio" and PurePosixPath(move.old).name != PurePosixPath(move.new).name
        for move in moves
    )


async def _taken(
    engine: AsyncEngine, snapshot: _Snapshot, moves: Sequence[_Move]
) -> Outcome | None:
    """``path_taken`` when another performance publishes to a new key (PUB-7)."""
    async with AsyncSession(engine) as db:
        try:
            await check_paths_free(
                db, snapshot.library_id, snapshot.performance_id, [move.new for move in moves]
            )
        except PathTaken:
            return "path_taken"
    return None


async def _check(storage: StorageDriver, moves: Sequence[_Move]) -> Outcome | None:
    """Step 1: ``None`` when every file can be moved, else why the publication stays."""
    for move in moves:
        old = await storage.stat(move.old)
        new = await storage.stat(move.new)
        if old is not None and old.content_hash != move.content_hash:
            return "changed_outside"
        if new is not None and new.content_hash != move.content_hash:
            return "destination_taken"
        if old is None and new is None:
            return "changed_outside"
    return None


async def _claim(
    engine: AsyncEngine, job_id: int, snapshot: _Snapshot, moves: Sequence[_Move], storage_id: int
) -> Outcome | None:
    """Step 2: ``None`` once the new keys are claimed, else why they were not."""
    try:
        async with write_session(engine) as db:
            library = await db.get(Library, snapshot.library_id)
            if library is None or await db.get(Publication, snapshot.publication_id) is None:
                return "gone"
            if await _chain_active(db, snapshot.performance_id):
                return "republished"
            rows = {
                row.rendition: row
                for row in (
                    await db.scalars(
                        select(PublicationFile).where(
                            PublicationFile.publication_id == snapshot.publication_id
                        )
                    )
                ).all()
            }
            current = {rendition: (row.key, row.content_hash) for rendition, row in rows.items()}
            if current != dict(snapshot.files) or library.path_layout != snapshot.layout:
                return "busy"
            await check_paths_free(
                db, library.id, snapshot.performance_id, [move.new for move in moves]
            )
            for move in moves:
                row = rows[move.rendition]
                row.key = move.new
                row.key_folded = fold_key(move.new)
                row.status = FileStatus.UNCHECKED
            await db.flush()
            paths = {rendition: key for rendition, (key, _) in current.items()}
            paths |= {move.rendition: move.new for move in moves}
            await record_change(
                db,
                library_id=library.id,
                publication_id=snapshot.publication_id,
                change=PublishedChange(
                    event=PublishedEvent.MOVED,
                    publication_id=str(snapshot.publication_id),
                    storage_id=str(storage_id),
                    paths=paths,
                    previous_paths={move.rendition: move.old for move in moves},
                ),
            )
            await _set_pending(db, job_id, snapshot.publication_id, moves)
    except (PathTaken, IntegrityError):
        return "path_taken"
    return None


async def _move(engine: AsyncEngine, storage: StorageDriver, library_id: int, move: _Move) -> bool:
    """Step 3 for one file. ``False`` when someone else's file is at its new key."""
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


async def _finish(
    services: Services,
    storage: StorageDriver,
    job: JobRecord,
    library_id: int,
    publication_id: int,
    moves: Sequence[_Move],
) -> None:
    """Steps 3 and 4 for one publication whose new keys are claimed."""
    conflicting = [
        move for move in moves if not await _move(services.engine, storage, library_id, move)
    ]
    async with write_session(services.engine) as db:
        await _set_pending(db, job.id, publication_id, [])
        publication = await db.get(Publication, publication_id)
        if publication is not None:
            publication.published_at = utcnow()
        for move in conflicting:
            await db.execute(
                update(PublicationFile)
                .where(
                    PublicationFile.publication_id == publication_id,
                    PublicationFile.rendition == move.rendition,
                )
                .values(status=FileStatus.CONFLICTING)
            )
    await queue_notify(
        services.backend,
        library_id=library_id,
        debounce=services.notify_debounce,
        created_by=job.created_by,
    )


async def _whole[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run ``coro`` to its end even if the job is cancelled meanwhile, then stop."""
    task = asyncio.ensure_future(coro)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def _relayout_one(
    services: Services, storage: StorageDriver, job: JobRecord, snapshot: _Snapshot, storage_id: int
) -> Outcome:
    """Move one publication's files, or say why not. See the module docstring."""
    moves = _moves(snapshot)
    if not moves:
        return "unchanged"
    if snapshot.chain_active or (snapshot.published and _renames_audio_with_cue(snapshot, moves)):
        return "republished"
    if not snapshot.published:
        return "not_published"
    refused = await _taken(services.engine, snapshot, moves) or await _check(storage, moves)
    if refused is None:
        refused = await _claim(services.engine, job.id, snapshot, moves, storage_id)
    if refused is not None:
        return refused
    await _whole(
        _finish(services, storage, job, snapshot.library_id, snapshot.publication_id, moves)
    )
    return "moved"


async def run_relayout(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The relayout job. See the module docstring."""
    tally = _Tally()
    if job.library_id is None:
        return tally.result()
    library_id = job.library_id
    async with AsyncSession(services.engine) as db:
        library = await db.get(Library, library_id)
        ids = list(
            (
                await db.scalars(
                    select(Publication.id)
                    .where(Publication.library_id == library_id)
                    .order_by(Publication.id)
                )
            ).all()
        )
    if library is None:
        return tally.result()
    storage = await _driver(services, library)
    storage_id = library.storage_instance_id

    # What an earlier attempt claimed and did not finish moving.
    for publication_id, moves in (await _pending(services.engine, job.id)).items():
        await _whole(_finish(services, storage, job, library_id, publication_id, moves))
        tally.add("moved", None, ctx)
        ids = [other for other in ids if other != publication_id]

    waiting, total, done = ids, len(ids), 0
    while waiting:
        taken: list[_Snapshot] = []
        for publication_id in waiting:
            ctx.progress(
                done / total,
                stage="relayout",
                message="Moving files to the paths the library's layout now gives.",
                done=done,
                total=total,
            )
            snapshot = await _snapshot(services.engine, publication_id)
            if snapshot is None:
                done += 1
                tally.add("gone", None, ctx)
                continue
            outcome = await _relayout_one(services, storage, job, snapshot, storage_id)
            if outcome == "path_taken":
                taken.append(snapshot)  # perhaps freed by a later move: tried again below
                continue
            if outcome == "republished":
                queued = await request_republish(
                    services.backend,
                    services.engine,
                    performance_id=snapshot.performance_id,
                    created_by=job.created_by,
                )
                if queued is None:
                    outcome = "held"
            done += 1
            tally.add(outcome, snapshot, ctx)
        if len(taken) == len(waiting):  # no move freed a key: they stay where they are
            for snapshot in taken:
                done += 1
                tally.add("path_taken", snapshot, ctx)
            break
        waiting = [snapshot.publication_id for snapshot in taken]

    ctx.progress(1.0, stage="relayout", message="Moved.", done=total, total=total)
    return tally.result()
