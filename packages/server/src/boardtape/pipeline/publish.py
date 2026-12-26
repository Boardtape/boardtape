# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The publish job: the rendered files into the library, each whole or not at all (PUB-2).

It reads the render job's result and writes through the library's storage
(``pipeline.storage``), which checks the library's marker before every write
(PUB-8). The driver puts each file in place whole, and the local one skips one
whose content is already there (PUB-2). In order, each step safe to run again after a crash:

0. **Unfinished moves.** The moves an earlier attempt of this job claimed in
   step 2 and did not finish (the job's payload, ``moves``) are done first,
   after those of the performance's earlier publish jobs that did not finish
   (*What a failed publish leaves*, below).
1. **Moved or dropped files.** A rendition whose key changed (a new
   performer, title, date or layout) but whose content did not, such as the
   cover, is *moved* in step 3, not written again, as relayout moves it
   (``pipeline.moves``): the same file, at its new key. That needs the file
   still at its old key with its recorded hash, and its new key free or
   already holding it. Any other rendition this performance published at
   another key before, or no longer has (a cover that is gone), is deleted
   from its old key, but only if the file there is still the one Boardtape
   wrote: a file someone changed is left alone (REC-4).
2. **Claim the keys.** In one transaction: refuse a key another performance
   publishes to (PUB-7; ``publication_files``' unique folded key is the
   backstop for two publishes at once), then record each file's key and hash,
   and write the moves into the job's own payload. Claiming before writing or
   moving means two performances can never both write a key; the payload
   means an attempt that dies before it has moved every file leaves the next
   attempt what it still has to move (step 0).
3. **Move, then write.** Each move with the driver's ``move``, which never
   replaces a file: a new key that holds someone else's file by then stops the
   job with ``publish.changed_outside``, and its retry moves the file once
   that one is gone. Then each other file with ``put``, giving its hash, which
   the driver checks. A cancel waits for the claim, the moves and the file
   being written or deleted to end (``moves.whole``): a driver may do its work
   in a thread, which a cancel does not stop, and a job that ended before its
   thread would change the library after the job had ended. A set deleted
   meanwhile then got its file after its trash job had run (#509).
4. **Published.** ``publications.published_at`` and the performance's state;
   the moves leave the job's payload.
5. **Notify.** If the claim in step 2 changed a file (a new key or hash, a
   rendition added or dropped), it recorded the change for each of the
   library's players in the same transaction; this queues the library's
   notify job to send it (``boardtape.pipeline.notify``): a publication whose
   files moved is one ``moved`` change, with the old keys and the new. A
   publish that changed nothing recorded nothing and queues nothing (REC-5).
   Recording the
   change with the claim means a restart, whose claim changes nothing, still
   notifies once its files are written.
6. **Clean up.** The files the render made are removed: a republish renders
   again from the working copy (REC-6). A publish that fails keeps them for
   its retry. It comes last, so a publish that fails before it, in step 5
   say, still has its render files when it is retried.

A file whose render is gone, or no longer has its hash, stops the job before
anything is written, unless the file is to be moved, or the library already
holds it at its key with its hash: an attempt that cleaned up and then died
before its job was recorded as done leaves exactly that. Otherwise retrying
the render job makes it again.

**Never over someone else's file** (REC-3, REC-4). Before step 1, each key
must be free, already hold the file, or hold a file Boardtape wrote there: one
with the hash recorded for that key, or one an earlier attempt of this job
replaced (the claim keeps those hashes in the job's payload, ``previous``, so
a retry after a crash between the claim and the write still knows them).
Otherwise nothing is written and the job fails with
``publish.changed_outside``: a file changed outside Boardtape is marked
*changed*, and is replaced only once the operator confirms it for that file
(``reconcile.confirm_overwrite``); a file Boardtape never published is never
replaced. A republish that writes a missing file again, and changes nothing
else, tells the players of it as an *updated* publication; one that writes
nothing tells no one (REC-5).

**What a failed publish leaves** (#508). A job that fails after its claim, on
a full disk say, leaves the rows with the new keys and hashes, and the library
with the old files: the hashes of those, and the moves still to do, are only
in its payload. Its retry reads them there. So does the performance's next
publish job, when the operator edits or republishes the set instead of
retrying: it takes over the ``previous`` hashes and the ``moves`` of every
publish job of the performance since the last one that succeeded
(``_left_unfinished``), so that it knows a file Boardtape wrote for its own,
and finishes a move before it decides where each file goes from. A hash is
taken over only from a claim that replaced it at that key, so a file is never
taken for Boardtape's unless Boardtape wrote those very bytes there.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any, Final, NoReturn

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import JobContext, ObjectMeta, PublishedChange, PublishedEvent

from ..db.models import (
    Delivery,
    DeliveryStatus,
    FileStatus,
    Job,
    JobStatus,
    Performance,
    PerformanceState,
    Publication,
    PublicationFile,
    utcnow,
)
from ..jobs.backend import JobRecord
from .core import PUBLISH, RENDER, Services, load, upstream_result, write_session
from .errors import ChangedOutside, PipelineInputMissing
from .files import file_in_work_dir, remove_files, sha256_file
from .layout import check_paths_free, fold_key
from .moves import Move, move_file, whole
from .notify import has_unclaimed, queue_notify, record_change
from .storage import LibraryStorage, library_storage

__all__ = ["CONTENT_TYPES", "run_publish"]

#: The content type each rendition is stored with.
CONTENT_TYPES: Final[Mapping[str, str]] = {
    "audio": "audio/mp4",
    "cue": "application/x-cue",
    "cover": "image/jpeg",
}


def _render_gone() -> PipelineInputMissing:
    return PipelineInputMissing(
        "A file the render job made is gone, or has changed since.",
        hint="Retry the performance's render job, then its publish job.",
    )


def _checked(work_dir: Path, files: Mapping[str, Mapping[str, Any]]) -> dict[str, Path | None]:
    """Each rendition's rendered file, or ``None`` for one that is gone."""
    paths: dict[str, Path | None] = {}
    for rendition, entry in files.items():
        path = file_in_work_dir(work_dir, str(entry["path"]))
        try:
            if sha256_file(path) != entry["content_hash"]:
                raise _render_gone()
        except FileNotFoundError:
            paths[rendition] = None
            continue
        except OSError:
            raise _render_gone() from None
        paths[rendition] = path
    return paths


async def run_publish(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The publish job. See the module docstring."""
    rendered = await upstream_result(services.backend, job, RENDER)
    files: Mapping[str, Mapping[str, Any]] = rendered.get("files") or {}
    if "audio" not in files:
        raise _render_gone()
    paths = await asyncio.to_thread(_checked, services.work_dir, files)
    keys = {rendition: str(entry["key"]) for rendition, entry in files.items()}

    async with AsyncSession(services.engine, expire_on_commit=False) as db:
        loaded = await load(db, job.performance_id)
        library_id, performance_id = loaded.library.id, loaded.performance.id
        storage_id = loaded.library.storage_instance_id
        storage = await library_storage(services.instances, db, loaded.library)
        recorded = list(
            (
                await db.scalars(
                    select(PublicationFile)
                    .join(Publication, PublicationFile.publication_id == Publication.id)
                    .where(Publication.performance_id == performance_id)
                )
            ).all()
        )
        left = await _left_unfinished(db, performance_id, job.id)

    # 0. What an earlier attempt, or an earlier job that failed, claimed and did
    # not finish moving: the oldest claim first.
    unfinished = [move for payload in (*left, job.payload) for move in _claimed_moves(payload)]
    if unfinished:
        ctx.progress(stage="publish", message="Moving files to their new paths.")
        await whole(_move_all(services, storage, library_id, performance_id, unfinished))

    # A rendered file that is gone is one an earlier attempt of this job
    # published and cleaned up, if the library holds it; nothing to write then.
    # A key that holds a file Boardtape did not write there is never written.
    ctx.progress(stage="publish", message="Checking the library.")
    async with AsyncSession(services.engine) as db:
        await check_paths_free(db, library_id, performance_id, keys.values())
    moves = await _unchanged_moves(storage, recorded, files, keys)
    moved = {move.rendition for move in moves}
    ours = _ours(recorded, *(payload.get("previous") for payload in (*left, job.payload)))
    outside: list[tuple[str, str]] = []
    restored: list[str] = []
    for rendition, path in paths.items():
        if rendition in moved:
            continue
        key, content_hash = keys[rendition], str(files[rendition]["content_hash"])
        current = await storage.stat(key)
        if path is None:
            if current is None or current.content_hash != content_hash:
                raise _render_gone()
        elif current is None:
            restored.append(key)
        elif current.content_hash != content_hash and current.content_hash not in ours.get(
            fold_key(key), ()
        ):
            outside.append((rendition, key))
    if outside:
        await _refuse(services, performance_id, outside, recorded)
    to_write = {
        rendition: path
        for rendition, path in paths.items()
        if path is not None and rendition not in moved
    }

    # 1. Files this performance no longer has at the keys it had them at,
    # except those moved in step 3.
    for old in recorded:
        if keys.get(old.rendition) == old.key or old.rendition in moved:
            continue
        current = await storage.stat(old.key)
        if current is not None and current.content_hash == old.content_hash:
            await whole(storage.delete(old.key))

    # 2. Claim the keys, and 3. move the files whose content did not change.
    change = await whole(
        _claim_and_move(services, job, ctx, storage, library_id, performance_id, files, keys, moves)
    )

    # 3. Write the files whose content changed, or that are new.
    for done, (rendition, path) in enumerate(to_write.items()):
        ctx.progress(
            done / len(to_write),
            stage="publish",
            message=f"Writing the {rendition} file into the library.",
            done=done,
            total=len(to_write),
        )
        # To its end, even if the job is stopped meanwhile (#509).
        await whole(
            storage.put(
                keys[rendition],
                path,
                ObjectMeta(
                    content_type=CONTENT_TYPES.get(rendition),
                    content_hash=str(files[rendition]["content_hash"]),
                ),
            )
        )

    # 4. Published.
    async with write_session(services.engine) as db:
        publication = await db.scalar(
            select(Publication).where(Publication.performance_id == performance_id)
        )
        performance = await db.get(Performance, performance_id)
        if (
            publication is not None
            and change is None
            and restored
            and not await _pending(db, publication.id)
        ):
            # Only missing files were written again: the players are told of them,
            # unless a change an earlier attempt recorded is still to be sent.
            await record_change(
                db,
                library_id=library_id,
                publication_id=publication.id,
                change=PublishedChange(
                    event=PublishedEvent.UPDATED,
                    publication_id=str(publication.id),
                    storage_id=str(storage_id),
                    paths=dict(keys),
                    previous_paths={},
                ),
            )
        if publication is not None:
            publication.published_at = utcnow()
        if unfinished or moves:
            await _set_moves(db, job.id, [])
        if performance is not None and performance.state != PerformanceState.DELETED:
            performance.state = PerformanceState.PUBLISHED
        publication_id = publication.id if publication is not None else None

    # 5. Notify.
    if publication_id is not None and await has_unclaimed(services.engine, publication_id):
        await queue_notify(
            services.backend,
            library_id=library_id,
            debounce=services.notify_debounce,
            created_by=job.created_by,
        )

    # 6. Clean up, including what an attempt that died while cleaning up left.
    rendered = [file_in_work_dir(services.work_dir, str(e["path"])) for e in files.values()]
    await asyncio.to_thread(remove_files, rendered)
    ctx.progress(1.0, stage="publish", message="Published.", done=len(paths), total=len(paths))
    return {"published": keys}


async def _pending(db: AsyncSession, publication_id: int) -> bool:
    """Whether a change to the publication is recorded and not yet sent to a player."""
    found = await db.scalar(
        select(Delivery.id)
        .where(
            Delivery.publication_id == publication_id,
            Delivery.status == DeliveryStatus.PENDING,
        )
        .limit(1)
    )
    return found is not None


async def _claim_and_move(
    services: Services,
    job: JobRecord,
    ctx: JobContext,
    storage: LibraryStorage,
    library_id: int,
    performance_id: int,
    files: Mapping[str, Mapping[str, Any]],
    keys: Mapping[str, str],
    moves: Sequence[Move],
) -> PublishedChange | None:
    """Steps 2 and 3's moves: the change the claim recorded for the players, if any."""
    try:
        async with write_session(services.engine) as db:
            loaded = await load(db, performance_id)
            await check_paths_free(db, library_id, performance_id, keys.values())
            publication = await db.scalar(
                select(Publication).where(Publication.performance_id == performance_id)
            )
            if publication is None:
                publication = Publication(library_id=library_id, performance_id=performance_id)
                db.add(publication)
                await db.flush()
            rows = {
                row.rendition: row
                for row in (
                    await db.scalars(
                        select(PublicationFile).where(
                            PublicationFile.publication_id == publication.id
                        )
                    )
                ).all()
            }
            change = _change(
                {rendition: (row.key, row.content_hash) for rendition, row in rows.items()},
                files,
                keys,
                publication_id=publication.id,
                storage_id=loaded.library.storage_instance_id,
            )
            await _keep_previous(db, job.id, rows.values(), files)
            for rendition, row in rows.items():
                if rendition not in files:
                    await db.delete(row)
            await db.flush()
            for rendition, entry in files.items():
                row = rows.get(rendition)
                if row is None:
                    row = PublicationFile(
                        library_id=library_id, publication_id=publication.id, rendition=rendition
                    )
                    db.add(row)
                changed = row.key != keys[rendition] or row.content_hash != entry["content_hash"]
                row.key = keys[rendition]
                row.key_folded = fold_key(keys[rendition])
                row.content_hash = str(entry["content_hash"])
                row.size = int(entry["size"])
                if changed or row.status is None:
                    row.status = FileStatus.UNCHECKED
            await db.flush()
            if change is not None:
                await record_change(
                    db, library_id=library_id, publication_id=publication.id, change=change
                )
            await _set_moves(db, job.id, moves)
    except IntegrityError:
        # Another performance claimed one of the keys between the check and the
        # flush: check again, now that its claim has committed, to name it.
        async with AsyncSession(services.engine) as db:
            await check_paths_free(db, library_id, performance_id, keys.values())
        raise
    if moves:
        ctx.progress(stage="publish", message="Moving files to their new paths.")
        await _move_all(services, storage, library_id, performance_id, moves)
    return change


async def _unchanged_moves(
    storage: LibraryStorage,
    recorded: Sequence[PublicationFile],
    files: Mapping[str, Mapping[str, Any]],
    keys: Mapping[str, str],
) -> list[Move]:
    """The files whose key changes and whose content does not, to move (step 1).

    Each is still at its recorded key with its recorded hash, and its new key
    is free or already holds it; letter case alone is no change (PUB-9).
    Any other file is written from the render, as one whose content changed.
    """
    moves: list[Move] = []
    for row in recorded:
        entry = files.get(row.rendition)
        if entry is None or str(entry["content_hash"]) != row.content_hash:
            continue
        new = keys[row.rendition]
        if fold_key(new) == fold_key(row.key):
            continue
        old = await storage.stat(row.key)
        if old is None or old.content_hash != row.content_hash:
            continue
        there = await storage.stat(new)
        if there is not None and there.content_hash != row.content_hash:
            continue
        moves.append(Move(row.rendition, row.key, new, row.content_hash))
    return moves


async def _move_all(
    services: Services,
    storage: LibraryStorage,
    library_id: int,
    performance_id: int,
    moves: Sequence[Move],
) -> None:
    """Move each file whose new key is claimed; stop if someone else's file is there (REC-3)."""
    foreign = [
        (move.rendition, move.new)
        for move in moves
        if not await move_file(services.engine, storage, library_id, move)
    ]
    if foreign:
        raise ChangedOutside([], foreign, performance_id=performance_id)


def _claimed_moves(payload: Mapping[str, Any]) -> list[Move]:
    """The moves an earlier attempt of the job claimed and may not have finished."""
    stored: Sequence[Mapping[str, str]] = payload.get("moves") or ()
    return [Move(**move) for move in stored]


async def _set_moves(db: AsyncSession, job_id: int, moves: Sequence[Move]) -> None:
    """Write the claimed moves into the job's payload, or with none, take them out."""
    payload = dict(await db.scalar(select(Job.payload).where(Job.id == job_id)) or {})
    if not moves and "moves" not in payload:
        return
    if moves:
        payload["moves"] = [asdict(move) for move in moves]
    else:
        payload.pop("moves", None)
    await db.execute(update(Job).where(Job.id == job_id).values(payload=payload))


async def _left_unfinished(
    db: AsyncSession, performance_id: int, job_id: int | None = None
) -> list[Mapping[str, Any]]:
    """The payloads of the performance's publish jobs that claimed and did not finish.

    Oldest first: every publish job of the performance, other than ``job_id``,
    since the last one that succeeded. See *What a failed publish leaves* in
    the module's docstring. A job that retention has deleted has left nothing
    here: its file is then taken for changed outside Boardtape, and the
    operator confirms it.
    """
    query = select(Job.status, Job.payload).where(
        Job.kind == PUBLISH, Job.performance_id == performance_id
    )
    if job_id is not None:
        query = query.where(Job.id != job_id)
    jobs = (await db.execute(query.order_by(Job.id.desc()))).all()
    left: list[Mapping[str, Any]] = []
    for status, payload in jobs:
        if status == JobStatus.SUCCEEDED:
            break
        if payload:
            left.append(payload)
    return left[::-1]


async def written_by_boardtape(
    db: AsyncSession, performance_id: int, recorded: Sequence[PublicationFile]
) -> dict[str, set[str]]:
    """The hashes of the files Boardtape wrote at each of the performance's keys, case-folded.

    For the jobs that are not a publish, the trash and the restore (#509): the
    hashes the rows record, and those that the claims of the performance's
    unfinished publish jobs replaced. A publish stopped between its claim and
    its write leaves the rows with the new files' hashes and the library with
    the old files, which are Boardtape's all the same.
    """
    left = await _left_unfinished(db, performance_id)
    return _ours(recorded, *(payload.get("previous") for payload in left))


def _ours(
    recorded: Sequence[PublicationFile], *previous: Mapping[str, Sequence[str]] | None
) -> dict[str, set[str]]:
    """The hashes of the files Boardtape wrote at each key, case-folded (REC-4).

    ``previous`` are the hashes that claims replaced, as jobs' payloads keep them.
    """
    ours: dict[str, set[str]] = {}
    for row in recorded:
        ours.setdefault(row.key_folded, set()).add(row.content_hash)
    for kept in previous:
        for folded, hashes in (kept or {}).items():
            ours.setdefault(folded, set()).update(hashes)
    return ours


async def _keep_previous(
    db: AsyncSession,
    job_id: int,
    rows: Iterable[PublicationFile],
    files: Mapping[str, Mapping[str, Any]],
) -> None:
    """Keep, in the job's payload, each hash this claim replaces at its key."""
    replaced = {
        row.key_folded: row.content_hash
        for row in rows
        if row.rendition not in files or row.content_hash != files[row.rendition]["content_hash"]
    }
    if not replaced:
        return
    payload = dict(await db.scalar(select(Job.payload).where(Job.id == job_id)) or {})
    stored: Mapping[str, Sequence[str]] = payload.get("previous") or {}
    previous = {folded: list(hashes) for folded, hashes in stored.items()}
    for folded, content_hash in replaced.items():
        if content_hash not in previous.setdefault(folded, []):
            previous[folded].append(content_hash)
    payload["previous"] = previous
    await db.execute(update(Job).where(Job.id == job_id).values(payload=payload))


async def _refuse(
    services: Services,
    performance_id: int,
    outside: Sequence[tuple[str, str]],
    recorded: Sequence[PublicationFile],
) -> NoReturn:
    """Mark the files changed outside Boardtape as *changed*, and stop (REC-3, REC-4)."""
    folded = {fold_key(key) for _, key in outside}
    changed = [row for row in recorded if row.key_folded in folded]
    if changed:
        async with write_session(services.engine) as db:
            await db.execute(
                update(PublicationFile)
                .where(PublicationFile.id.in_([row.id for row in changed]))
                .values(status=FileStatus.CHANGED, checked_at=utcnow())
            )
    ours = {row.key_folded for row in changed}
    raise ChangedOutside(
        [(rendition, key) for rendition, key in outside if fold_key(key) in ours],
        [(rendition, key) for rendition, key in outside if fold_key(key) not in ours],
        performance_id=performance_id,
    )


def _change(
    before: Mapping[str, tuple[str, str]],
    files: Mapping[str, Mapping[str, Any]],
    keys: Mapping[str, str],
    *,
    publication_id: int,
    storage_id: int,
) -> PublishedChange | None:
    """What this publish changes, for the players; None when it changes no file (REC-5).

    ``before`` is each rendition's recorded key and hash. A publication with
    no files before is *created*; one whose renditions moved to other keys,
    by a changed title or layout, is *moved*, with the keys they had; any
    other change is *updated*. A dropped rendition is in ``previous_paths``.
    """
    after = {
        rendition: (keys[rendition], str(entry["content_hash"]))
        for rendition, entry in files.items()
    }
    if after == dict(before):
        return None
    previous = {
        rendition: key for rendition, (key, _) in before.items() if keys.get(rendition) != key
    }
    if not before:
        event = PublishedEvent.CREATED
    elif any(rendition in keys for rendition in previous):
        event = PublishedEvent.MOVED
    else:
        event = PublishedEvent.UPDATED
    return PublishedChange(
        event=event,
        publication_id=str(publication_id),
        storage_id=str(storage_id),
        paths=dict(keys),
        previous_paths=previous,
    )
