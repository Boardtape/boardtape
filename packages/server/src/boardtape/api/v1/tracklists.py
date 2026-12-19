# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A performance's tracklists: the list, and switching the active one (SET-1, SET-2, PD-6).

- ``GET /api/v1/performances/{performance_id}/tracklists``: its tracklists,
  the active one first, then newest first, each with its provider, when it
  was imported, its row count and whether its rows are timed (SET-1); and
  whether the operator has chosen the active one (``tracklist_chosen``).
- ``POST /api/v1/performances/{performance_id}/tracklists/{tracklist_id}/activate``:
  make that tracklist the active one, as the operator's choice. It then stays
  active whatever is imported later, until the operator chooses another
  (SET-2, PD-6). When the active tracklist changes, a republish is requested
  (PIPE-4, ``boardtape.pipeline.republish``), and the answer names the job
  that will carry it, if one had to be queued. Activating the tracklist that
  is already active records the choice and queues nothing. Idempotent.

**Transactions.** The switch commits before it requests the republish, which
queues on connections of its own (``api.deps``, *Transactions on SQLite*).

**Authorization.** Both are on the performance's library: the list is
``performances.read``, as the performance's page, which shows the same
tracklists; the switch is ``tracklists.activate``, and is audited. A missing
performance, or a tracklist that is not the performance's, is ``404
http.not_found``.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

from typing import Annotated

from fastapi import APIRouter, Path
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth import audit
from ...auth.authorize import PERFORMANCES_READ, TRACKLISTS_ACTIVATE, Actor
from ...db.models import Performance, Tracklist
from ...pipeline.tracklists import choose_tracklist
from ..deps import DbSession, require
from ..errors import NotFound
from .events import JobSummary
from .ingest import PipelineDep
from .performances import TracklistOut, performance_resource

__all__ = ["TracklistActivated", "Tracklists", "router"]

router = APIRouter(prefix="/performances", tags=["tracklists"])

PerformanceId = Annotated[int, Path(description="The performance's id.")]
TracklistId = Annotated[int, Path(description="The tracklist's id.")]


class Tracklists(BaseModel):
    """A performance's tracklists (SET-1)."""

    performance_id: int
    tracklist_chosen: bool = Field(
        description="Whether the operator chose the active tracklist; if not, SET-2's order did."
    )
    tracklists: list[TracklistOut] = Field(description="The active one first, then newest first.")


class TracklistActivated(Tracklists):
    """The tracklists once one was made active, and the republish it requested."""

    republish: JobSummary | None = Field(
        description="The job that will publish the change: a plan, or a republish waiting on "
        "the performance's running chain. Null when no job had to be queued: nothing changed, "
        "the chain is not queued yet or is held by a cancel, or the performance is deleted."
    )


def _out(tracklist: Tracklist) -> TracklistOut:
    return TracklistOut(
        id=tracklist.id,
        provider=tracklist.provider,
        provider_ref=tracklist.provider_ref,
        origin=tracklist.origin,
        is_active=tracklist.is_active,
        row_count=tracklist.row_count,
        timed=tracklist.timed,
        recording_id=tracklist.recording_id,
        edited_from_id=tracklist.edited_from_id,
        created_at=tracklist.created_at,
    )


async def _tracklists(db: AsyncSession, performance_id: int) -> Tracklists:
    performance = await db.get(Performance, performance_id)
    if performance is None:
        raise NotFound(f"There is no performance {performance_id}.")
    rows = await db.scalars(
        select(Tracklist)
        .where(Tracklist.performance_id == performance_id)
        .order_by(Tracklist.is_active.desc(), Tracklist.created_at.desc(), Tracklist.id.desc())
    )
    return Tracklists(
        performance_id=performance_id,
        tracklist_chosen=performance.tracklist_chosen,
        tracklists=[_out(t) for t in rows],
    )


@router.get(
    "/{performance_id}/tracklists",
    operation_id="tracklists_list",
    dependencies=[require(PERFORMANCES_READ, performance_resource)],
)
async def list_tracklists(performance_id: PerformanceId, db: DbSession) -> Tracklists:
    """A performance's tracklists, the active one first (SET-1)."""
    return await _tracklists(db, performance_id)


@router.post(
    "/{performance_id}/tracklists/{tracklist_id}/activate",
    operation_id="tracklists_activate",
)
async def activate_tracklist(
    performance_id: PerformanceId,
    tracklist_id: TracklistId,
    actor: Annotated[Actor, require(TRACKLISTS_ACTIVATE, performance_resource)],
    db: DbSession,
    pipeline: PipelineDep,
) -> TracklistActivated:
    """Make a tracklist the active one, as the operator's choice (SET-2, PD-6, PIPE-4)."""
    library_id = await db.scalar(
        select(Performance.library_id).where(Performance.id == performance_id)
    )
    changed = await choose_tracklist(db, performance_id, tracklist_id)
    if changed is None or library_id is None:
        raise NotFound(f"Performance {performance_id} has no tracklist {tracklist_id}.")
    await audit.record(
        db,
        actor,
        TRACKLISTS_ACTIVATE,
        audit.Target("tracklist", tracklist_id, library_id=library_id),
        details={"performance_id": performance_id, "changed": changed},
    )
    await db.commit()  # the republish queues on connections of its own
    republish = (
        await pipeline.republish(performance_id, created_by=actor.user_id) if changed else None
    )
    listed = await _tracklists(db, performance_id)
    return TracklistActivated(
        **listed.model_dump(),
        republish=JobSummary.of(republish) if republish is not None else None,
    )
