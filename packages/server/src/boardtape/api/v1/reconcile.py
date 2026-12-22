# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Checking and repairing published files: a performance's *Check* and *Republish* (ARC-4).

``boardtape.pipeline.reconcile`` describes the check job and the repair.

- ``POST /api/v1/performances/{performance_id}/check``: check the
  performance's files against the library (REC-1, REC-2). Queues a
  ``library.check`` job for it, or finds the one already queued, and answers
  ``202`` with it. Its result is the report; the performance's page then shows
  what it found on each file.
- ``POST /api/v1/performances/{performance_id}/republish``: publish the
  performance again (ARC-4), which restores its missing files (REC-3).
  ``overwrite`` lists the files, by id, that were changed outside Boardtape
  and that the operator confirms replacing with Boardtape's version, each one
  as it is now: only those are replaced; a file changed again after it was
  confirmed is refused again. Answers ``202`` with the job that will carry it
  and the files taken for replacing. A republish with nothing left to do
  writes nothing and notifies no player (REC-5). Refused with ``409``: a
  performance in the trash (``performance.deleted``), and one whose working
  copy is gone (``performance.source_audio_gone``, REC-6), which cannot be
  rendered again until it is downloaded again.
- ``POST /api/v1/performances/{performance_id}/download``: download the
  recording again, then publish it (REC-6): download, probe, plan, render and
  publish, as when it was added. A download whose working copy is there
  downloads nothing. Refused with ``409`` when the source item is not known
  or its source instance is gone (``performance.not_downloadable``), and while
  a step of its chain is queued or running (``performance.busy``). A step
  that waits for good, behind a step that failed or was cancelled, does not
  count: it is cancelled, and the new chain publishes what it would have
  (``reconcile.stalled``, #395).
- ``POST /api/v1/libraries/{library_id}/check``: check every published file
  of the library; ``202`` with the job.
- ``GET`` and ``PUT /api/v1/libraries/{library_id}/check-schedule``: the
  library's scheduled check (REC-9), off until it is turned on. ``PUT`` takes
  whether it is on and when it runs: a preset or a cron expression, in a time
  zone, as a subscription's schedule does.

**Authorization.** Each is an action on the performance's library, or the
library: ``performances.check``, ``performances.republish``,
``performances.download``, ``libraries.check``, and ``libraries.update`` for
the schedule. Each is audited. A missing performance or library is ``404
http.not_found``.

**The trash** (6.6). The three routes on a performance refuse, with ``409``,
one in the trash (``performance.deleted``) and one with files on their way to
or from the trash, or a restore that stopped on a file in the way
(``performance.restoring``): its files are not where its rows say, and a
republish could take someone else's file for its own.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

import datetime as dt
from typing import Annotated, Final

from fastapi import APIRouter, Path
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import PluginError

from ...auth import audit
from ...auth.authorize import (
    LIBRARIES_CHECK,
    LIBRARIES_READ,
    LIBRARIES_UPDATE,
    PERFORMANCES_CHECK,
    PERFORMANCES_DOWNLOAD,
    PERFORMANCES_REPUBLISH,
    Actor,
)
from ...db.models import (
    FileStatus,
    Library,
    Performance,
    PerformanceState,
    Publication,
    PublicationFile,
    Schedule,
    utcnow,
)
from ...jobs.scheduler import ScheduleInvalidError, upcoming_runs
from ...pipeline import reconcile
from ...pipeline.core import DOWNLOAD
from ...pipeline.storage import library_storage
from ...pipeline.subscriptions import preset_of
from ..deps import DbSession, library_in_path, require
from ..errors import Conflict, FieldError, NotFound, ValidationFailed
from ..job_deps import JobBackendDep
from .events import JobSummary
from .ingest import PipelineDep
from .performances import WorkDir, performance_resource
from .plugins import PluginInstancesDep
from .subscriptions import ScheduleChoice, ScheduleOut

__all__ = [
    "CheckSchedule",
    "CheckScheduleOut",
    "Republish",
    "Republished",
    "libraries_router",
    "performances_router",
]

performances_router = APIRouter(prefix="/performances", tags=["performances"])
libraries_router = APIRouter(prefix="/libraries", tags=["libraries"])

PerformanceId = Annotated[int, Path(description="The performance's id.")]
LibraryId = Annotated[int, Path(description="The library's id.")]

#: The most files one republish confirms.
MAX_OVERWRITE: Final = 100


# ------------------------------------------------------------------ the models


class Republish(BaseModel):
    """A republish, with the changed files the operator confirms replacing (REC-3)."""

    overwrite: list[int] = Field(
        default_factory=list,
        max_length=MAX_OVERWRITE,
        description="The ids of the performance's files changed outside Boardtape that may be "
        "replaced with Boardtape's version, each as it is now. Any other changed file is "
        "left as it is, and the publish then stops before it writes anything.",
    )


class Republished(BaseModel):
    """What a republish queued (ARC-4, REC-3)."""

    performance_id: int
    republish: JobSummary | None = Field(
        description="The job that will publish it; null when none could be queued: a cancel "
        "of one of its steps holds it until that step is retried."
    )
    overwrite: list[int] = Field(
        description="The files taken for replacing: those of ``overwrite`` still changed "
        "outside Boardtape when asked."
    )


class CheckSchedule(ScheduleChoice):
    """Whether the library is checked on a schedule, and when (REC-9)."""

    enabled: bool = Field(description="Whether the scheduled check runs.")


class CheckScheduleOut(BaseModel):
    """The library's scheduled check (REC-9)."""

    enabled: bool = Field(description="Off until it is turned on.")
    schedule: ScheduleOut | None = Field(description="When it runs; null if it was never set.")
    next_run_at: dt.datetime | None = Field(description="Null while it is off.")
    last_run_at: dt.datetime | None


# ------------------------------------------------------------------ helpers


def _not_found(performance_id: int) -> NotFound:
    return NotFound(f"There is no performance {performance_id}.")


async def _performance(db: AsyncSession, performance_id: int) -> Performance:
    performance = await db.get(Performance, performance_id)
    if performance is None:
        raise _not_found(performance_id)
    if performance.deleted_at is not None or performance.state == PerformanceState.DELETED:
        raise Conflict(
            f"Performance {performance_id} is in the trash, so it is not published.",
            code="performance.deleted",
            hint="Restore it from the trash first.",
        )
    if await reconcile.in_trash(db, performance_id):
        raise Conflict(
            f"Performance {performance_id} is being moved to or from the trash, or putting "
            "its files back from the trash stopped, so its files are not checked or "
            "republished.",
            code="performance.restoring",
            hint="Wait for that job; if the restore stopped, move the file in its way, then "
            "retry the restore job.",
        )
    return performance


async def _library(db: AsyncSession, library_id: int) -> Library:
    library = await db.get(Library, library_id)
    if library is None:
        raise NotFound(f"There is no library {library_id}.")
    return library


def _source_gone(performance_id: int, downloadable: bool) -> Conflict:
    return Conflict(
        f"Performance {performance_id} cannot be published again: its downloaded audio is gone, "
        "so its files cannot be made again.",
        code="performance.source_audio_gone",
        hint=(
            "Download the recording again from its source, which publishes it once it is done."
            if downloadable
            else "Its source is not known, so it cannot be downloaded again: add the recording "
            "again, or import the file."
        ),
    )


def _schedule_out(schedule: Schedule | None, now: dt.datetime) -> CheckScheduleOut:
    if schedule is None:
        return CheckScheduleOut(enabled=False, schedule=None, next_run_at=None, last_run_at=None)
    return CheckScheduleOut(
        enabled=schedule.enabled,
        schedule=ScheduleOut(
            preset=preset_of(schedule.cron),
            cron=schedule.cron,
            timezone=schedule.timezone,
            upcoming=upcoming_runs(schedule.cron, schedule.timezone, now),
        ),
        next_run_at=schedule.next_run_at,
        last_run_at=schedule.last_run_at,
    )


# ------------------------------------------------------------------ the routes


@performances_router.post(
    "/{performance_id}/check", status_code=202, operation_id="performances_check"
)
async def check_performance(
    performance_id: PerformanceId,
    actor: Annotated[Actor, require(PERFORMANCES_CHECK, performance_resource)],
    db: DbSession,
    backend: JobBackendDep,
) -> JobSummary:
    """Check the performance's files against the library (REC-1, REC-2, ARC-4)."""
    performance = await _performance(db, performance_id)
    library_id = performance.library_id
    await audit.record(
        db,
        actor,
        PERFORMANCES_CHECK,
        audit.Target("performance", performance_id, library_id=library_id),
    )
    await db.commit()  # the backend queues on a connection of its own
    job = await reconcile.request_check(
        backend, library_id=library_id, performance_id=performance_id, created_by=actor.user_id
    )
    return JobSummary.of(job)


@performances_router.post(
    "/{performance_id}/republish", status_code=202, operation_id="performances_republish"
)
async def republish_performance(
    performance_id: PerformanceId,
    actor: Annotated[Actor, require(PERFORMANCES_REPUBLISH, performance_resource)],
    db: DbSession,
    pipeline: PipelineDep,
    instances: PluginInstancesDep,
    work_dir: WorkDir,
    body: Republish | None = None,
) -> Republished:
    """Publish the performance again, restoring its missing files (ARC-4, REC-3, REC-6)."""
    asked = sorted(set(body.overwrite)) if body is not None else []
    performance = await _performance(db, performance_id)
    library = await _library(db, performance.library_id)
    publication = await db.scalar(
        select(Publication).where(Publication.performance_id == performance_id)
    )
    rows = (
        list(
            (
                await db.scalars(
                    select(PublicationFile).where(
                        PublicationFile.publication_id == publication.id,
                        PublicationFile.id.in_(asked),
                    )
                )
            ).all()
        )
        if publication is not None and asked
        else []
    )
    unknown = sorted(set(asked) - {row.id for row in rows})
    if unknown:
        raise ValidationFailed(
            "Only the performance's own published files can be replaced.",
            fields=[
                FieldError(
                    location="body",
                    field="overwrite",
                    message=f"Not a file of performance {performance_id}: "
                    f"{', '.join(map(str, unknown))}.",
                    code="not_found",
                )
            ],
        )
    audio = await reconcile.source_audio(db, work_dir, performance_id)
    if not audio.kept:
        raise _source_gone(performance_id, audio.downloadable)
    rows = [row for row in rows if row.status != FileStatus.TRASHED and not row.trash_key]
    storage = await library_storage(instances, db, library) if rows else None
    await db.commit()  # hold no transaction while the storage answers (rule 12)
    seen: list[reconcile.Seen] = []
    if storage is not None:
        try:
            seen = await reconcile.look_at(storage, rows)
        except PluginError as exc:
            raise Conflict.from_error(exc) from exc
    taken: list[int] = []
    if seen and publication is not None:
        taken = await reconcile.confirm_overwrite(db, publication.id, seen)
    await audit.record(
        db,
        actor,
        PERFORMANCES_REPUBLISH,
        audit.Target("performance", performance_id, library_id=library.id),
        details={"overwrite": taken},
    )
    await db.commit()  # the republish queues on connections of its own
    job = await pipeline.republish(performance_id, created_by=actor.user_id)
    if job is None and taken and publication is not None:
        # Nothing will publish it: the files stay as they are, and as recorded.
        await reconcile.undo_confirmation(db, publication.id, seen, taken)
        await db.commit()
        taken = []
    return Republished(
        performance_id=performance_id,
        republish=JobSummary.of(job) if job is not None else None,
        overwrite=taken,
    )


@performances_router.post(
    "/{performance_id}/download", status_code=202, operation_id="performances_download"
)
async def download_performance(
    performance_id: PerformanceId,
    actor: Annotated[Actor, require(PERFORMANCES_DOWNLOAD, performance_resource)],
    db: DbSession,
    backend: JobBackendDep,
    work_dir: WorkDir,
) -> JobSummary:
    """Download the recording again, then publish it (REC-6)."""
    performance = await _performance(db, performance_id)
    library_id = performance.library_id
    audio = await reconcile.source_audio(db, work_dir, performance_id)
    if not audio.downloadable:
        raise Conflict(
            f"Performance {performance_id} cannot be downloaded again: its source is not known, "
            "or its source instance was deleted.",
            code="performance.not_downloadable",
            hint="Add the recording again through an instance of its source, or import the file.",
        )
    # Steps that wait for good behind a failed or cancelled step do not make
    # it busy: the new chain stands in for them (#395).
    stalled = await reconcile.stalled(db, performance_id)
    if await reconcile.chain_active(db, performance_id, besides=stalled):
        raise Conflict(
            f"Performance {performance_id} is being downloaded or published already.",
            code="performance.busy",
            hint="Wait for its jobs in Activity to finish, then try again.",
        )
    await audit.record(
        db,
        actor,
        PERFORMANCES_DOWNLOAD,
        audit.Target("performance", performance_id, library_id=library_id),
    )
    await db.commit()  # the backend queues on a connection of its own
    jobs = await reconcile.download_again(
        backend,
        performance_id=performance_id,
        library_id=library_id,
        created_by=actor.user_id,
        replacing=stalled,
    )
    job = await backend.get(jobs[DOWNLOAD])
    assert job is not None
    return JobSummary.of(job)


@libraries_router.post("/{library_id}/check", status_code=202, operation_id="libraries_check")
async def check_library(
    library_id: LibraryId,
    actor: Annotated[Actor, require(LIBRARIES_CHECK, library_in_path)],
    db: DbSession,
    backend: JobBackendDep,
) -> JobSummary:
    """Check every published file of the library against it (REC-1, REC-2)."""
    await _library(db, library_id)
    await audit.record(
        db, actor, LIBRARIES_CHECK, audit.Target("library", library_id, library_id=library_id)
    )
    await db.commit()  # the backend queues on a connection of its own
    job = await reconcile.request_check(backend, library_id=library_id, created_by=actor.user_id)
    return JobSummary.of(job)


@libraries_router.get(
    "/{library_id}/check-schedule",
    operation_id="libraries_check_schedule",
    dependencies=[require(LIBRARIES_READ, library_in_path)],
)
async def get_check_schedule(library_id: LibraryId, db: DbSession) -> CheckScheduleOut:
    """The library's scheduled check (REC-9): off until it is turned on."""
    await _library(db, library_id)
    return _schedule_out(await reconcile.check_schedule(db, library_id), utcnow())


@libraries_router.put("/{library_id}/check-schedule", operation_id="libraries_set_check_schedule")
async def set_check_schedule(
    library_id: LibraryId,
    body: CheckSchedule,
    actor: Annotated[Actor, require(LIBRARIES_UPDATE, library_in_path)],
    db: DbSession,
) -> CheckScheduleOut:
    """Turn the library's scheduled check on or off, or change when it runs (REC-9)."""
    await _library(db, library_id)
    now = utcnow()
    cron, timezone = body.expression, body.timezone
    try:
        upcoming_runs(cron, timezone, now)
    except ScheduleInvalidError as exc:
        raise ValidationFailed(
            exc.message,
            code=exc.code,
            hint=exc.hint,
            fields=[
                FieldError(location="body", field=exc.field, message=exc.message, code=exc.code)
            ],
        ) from exc
    schedule = await reconcile.set_check_schedule(
        db,
        library_id,
        enabled=body.enabled,
        cron=cron,
        timezone=timezone,
        now=now,
        created_by=actor.user_id,
    )
    await audit.record(
        db,
        actor,
        LIBRARIES_UPDATE,
        audit.Target("library", library_id, library_id=library_id),
        details={"check_schedule": {"enabled": body.enabled, "cron": cron, "timezone": timezone}},
    )
    await db.commit()
    return _schedule_out(schedule, now)
