# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The publish job: the rendered files into the library, each whole or not at all (PUB-2).

It reads the render job's result and writes through the library's storage
driver, which checks the library's marker before every write (PUB-8) and
puts each file in place by an atomic rename, skipping one whose content is
already there (PUB-2). In order, each step safe to run again after a crash:

1. **Moved or dropped files.** A rendition this performance published at
   another key before (a changed title or layout), or no longer has (a cover
   that is gone), is deleted from its old key, but only if the file there is
   still the one Boardtape wrote: a file someone changed is left alone (REC-4).
2. **Claim the keys.** In one transaction: refuse a key another performance
   publishes to (PUB-7; ``publication_files``' unique folded key is the
   backstop for two publishes at once), then record each file's key and hash.
   Claiming before writing means two performances can never both write a key.
3. **Write** each file with ``put``, giving its hash, which the driver checks.
4. **Published.** ``publications.published_at`` and the performance's state.
5. **Notify.** If the claim in step 2 changed a file (a new key or hash, a
   rendition added or dropped), it recorded the change for each of the
   library's players in the same transaction; this queues the library's
   notify job to send it (``boardtape.pipeline.notify``). A publish that
   changed nothing recorded nothing and queues nothing (REC-5). Recording the
   change with the claim means a restart, whose claim changes nothing, still
   notifies once its files are written.
6. **Clean up.** The files the render made are removed: a republish renders
   again from the working copy (REC-6). A publish that fails keeps them for
   its retry. It comes last, so a publish that fails before it, in step 5
   say, still has its render files when it is retried.

A file whose render is gone, or no longer has its hash, stops the job before
anything is written, unless the library already holds it at its key with its
hash: an attempt that cleaned up and then died before its job was recorded as
done leaves exactly that. Otherwise retrying the render job makes it again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final, cast

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import JobContext, ObjectMeta, PublishedChange, PublishedEvent, StorageDriver

from ..db.models import (
    FileStatus,
    Library,
    Performance,
    PerformanceState,
    PluginInstance,
    Publication,
    PublicationFile,
    utcnow,
)
from ..jobs.backend import JobRecord
from .core import RENDER, Services, load, upstream_result, write_session
from .errors import PipelineInputMissing
from .files import file_in_work_dir, remove_files, sha256_file
from .layout import check_paths_free, fold_key
from .notify import has_unclaimed, queue_notify, record_change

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


async def _driver(services: Services, db: AsyncSession, library: Library) -> StorageDriver:
    row = await db.get(PluginInstance, library.storage_instance_id)
    assert row is not None  # libraries.storage_instance_id is RESTRICT
    return cast(StorageDriver, await services.instances.get(db, row))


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
        storage = await _driver(services, db, loaded.library)
        recorded = list(
            (
                await db.scalars(
                    select(PublicationFile)
                    .join(Publication, PublicationFile.publication_id == Publication.id)
                    .where(Publication.performance_id == performance_id)
                )
            ).all()
        )

    # A rendered file that is gone is one an earlier attempt of this job
    # published and cleaned up, if the library holds it; nothing to write then.
    ctx.progress(stage="publish", message="Checking the library.")
    for rendition, path in paths.items():
        if path is None:
            current = await storage.stat(keys[rendition])
            if current is None or current.content_hash != files[rendition]["content_hash"]:
                raise _render_gone()
    to_write = {rendition: path for rendition, path in paths.items() if path is not None}

    # 1. Files this performance no longer has at the keys it had them at.
    for old in recorded:
        if keys.get(old.rendition) == old.key:
            continue
        current = await storage.stat(old.key)
        if current is not None and current.content_hash == old.content_hash:
            await storage.delete(old.key)

    # 2. Claim the keys.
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
    except IntegrityError:
        # Another performance claimed one of the keys between the check and the
        # flush: check again, now that its claim has committed, to name it.
        async with AsyncSession(services.engine) as db:
            await check_paths_free(db, library_id, performance_id, keys.values())
        raise

    # 3. Write.
    for done, (rendition, path) in enumerate(to_write.items()):
        ctx.progress(
            done / len(to_write),
            stage="publish",
            message=f"Writing the {rendition} file into the library.",
            done=done,
            total=len(to_write),
        )
        await storage.put(
            keys[rendition],
            path,
            ObjectMeta(
                content_type=CONTENT_TYPES.get(rendition),
                content_hash=str(files[rendition]["content_hash"]),
            ),
        )

    # 4. Published.
    async with write_session(services.engine) as db:
        publication = await db.scalar(
            select(Publication).where(Publication.performance_id == performance_id)
        )
        performance = await db.get(Performance, performance_id)
        if publication is not None:
            publication.published_at = utcnow()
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
