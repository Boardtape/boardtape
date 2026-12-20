# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Deleting a performance to the trash, and restoring it (REC-7, REC-8; work package 6.6).

- ``DELETE /api/v1/performances/{performance_id}``: after the page's
  confirmation, the performance is *deleted*, at once, and leaves the
  Archive's list; what its chain still had to do is cancelled, and its
  ``performance.trash`` job moves its files into the library's trash and
  tells the players of the removal. Answers ``202`` with the job. Deleting a
  performance already in the trash is ``409 performance.deleted``.
- ``POST /api/v1/performances/{performance_id}/restore``: within the 30 days,
  the performance leaves the trash and its ``performance.restore`` job puts
  its files back and tells the players. Answers ``202`` with the job. Refused
  before anything changes when another performance of the library now
  publishes to one of its paths, naming that performance (``409
  restore.path_taken``: a deleted performance never blocks a new one, and a
  restore that would collide says why); while its files are still being moved
  to the trash, or it is being purged (``409 performance.trash_busy``); and for
  a performance that is not in the trash (``409 performance.not_deleted``).

After 30 days the trash sweep purges it: ``boardtape.pipeline.trash``
describes the jobs. Each route is audited, and acts on the performance's
library (``PERFORMANCES_DELETE``, ``PERFORMANCES_RESTORE``).
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

from typing import Annotated

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import audit
from ...auth.authorize import PERFORMANCES_DELETE, PERFORMANCES_RESTORE, Actor
from ...db.models import Job, Performance, PerformanceState
from ...jobs.backend import ACTIVE_STATUSES
from ...pipeline.trash import (
    PURGE,
    RESTORE,
    TRASH,
    RestorePathTaken,
    after_delete,
    check_restorable,
    mark_deleted,
    mark_restored,
    queue_trash_job,
)
from ..deps import DbSession, require
from ..errors import Conflict, NotFound
from ..job_deps import JobBackendDep
from .events import JobSummary
from .performances import performance_resource

__all__ = ["TrashJob", "router"]

router = APIRouter(prefix="/performances", tags=["performances"])

PerformanceId = Annotated[int, Path(description="The performance's id.")]


class TrashJob(BaseModel):
    """What a delete or a restore queued (REC-7, REC-8)."""

    performance_id: int
    job: JobSummary = Field(
        description="The job that moves the files into the trash, or back out of it."
    )


async def _locked(db: AsyncSession, performance_id: int) -> Performance:
    performance = await db.get(
        Performance, performance_id, with_for_update=True, populate_existing=True
    )
    if performance is None:
        raise NotFound(f"There is no performance {performance_id}.")
    return performance


def _deleted(performance: Performance) -> bool:
    return performance.state == PerformanceState.DELETED


async def _active_kind(db: AsyncSession, performance_id: int, kinds: tuple[str, ...]) -> str | None:
    return await db.scalar(
        select(Job.kind)
        .where(
            Job.performance_id == performance_id,
            Job.kind.in_(kinds),
            Job.status.in_(ACTIVE_STATUSES),
        )
        .limit(1)
    )


@router.delete("/{performance_id}", status_code=202, operation_id="performances_delete")
async def delete_performance(
    performance_id: PerformanceId,
    request: Request,
    actor: Annotated[Actor, require(PERFORMANCES_DELETE, performance_resource)],
    db: DbSession,
    backend: JobBackendDep,
) -> TrashJob:
    """Delete the performance to its library's trash, and tell its players (REC-7)."""
    performance = await _locked(db, performance_id)
    if _deleted(performance):
        raise Conflict(
            f"Performance {performance_id} is already in the trash.",
            code="performance.deleted",
            hint="Restore it, or leave it: it is removed for good 30 days after it was deleted.",
        )
    library_id = performance.library_id
    await mark_deleted(db, performance)
    await audit.record(
        db,
        actor,
        PERFORMANCES_DELETE,
        audit.Target("performance", performance_id, library_id=library_id),
    )
    await db.commit()  # the backend queues on connections of its own
    job = await after_delete(
        backend,
        request.app.state.engine,
        performance_id=performance_id,
        library_id=library_id,
        created_by=actor.user_id,
    )
    return TrashJob(performance_id=performance_id, job=JobSummary.of(job))


@router.post("/{performance_id}/restore", status_code=202, operation_id="performances_restore")
async def restore_performance(
    performance_id: PerformanceId,
    actor: Annotated[Actor, require(PERFORMANCES_RESTORE, performance_resource)],
    db: DbSession,
    backend: JobBackendDep,
) -> TrashJob:
    """Restore the performance from the trash, and tell its players (REC-8)."""
    performance = await _locked(db, performance_id)
    if not _deleted(performance):
        raise Conflict(
            f"Performance {performance_id} is not in the trash.",
            code="performance.not_deleted",
            hint="Only a deleted performance can be restored.",
        )
    busy = await _active_kind(db, performance_id, (TRASH, PURGE))
    if busy is not None:
        doing = "moved to the trash" if busy == TRASH else "removed for good"
        raise Conflict(
            f"Performance {performance_id}'s files are still being {doing}.",
            code="performance.trash_busy",
            hint="Try again once its job in Activity has finished.",
        )
    library_id = performance.library_id
    try:
        await check_restorable(db, performance)
        await mark_restored(db, performance)
    except RestorePathTaken as error:
        raise Conflict.from_error(error) from None
    except IntegrityError:
        # Another performance claimed one of the paths since the check: name it.
        await db.rollback()
        performance = await _locked(db, performance_id)
        try:
            await check_restorable(db, performance)
        except RestorePathTaken as error:
            raise Conflict.from_error(error) from None
        raise
    await audit.record(
        db,
        actor,
        PERFORMANCES_RESTORE,
        audit.Target("performance", performance_id, library_id=library_id),
    )
    await db.commit()
    job = await queue_trash_job(
        backend,
        RESTORE,
        performance_id=performance_id,
        library_id=library_id,
        created_by=actor.user_id,
    )
    return TrashJob(performance_id=performance_id, job=JobSummary.of(job))
