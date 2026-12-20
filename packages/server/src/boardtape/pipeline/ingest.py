# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Adding a source item to a library, and the ingest job that starts its chain.

``add_item`` is what a request to add a recording calls (work package 4.7's
route, later a subscription run). It creates the performance and its
recording, and queues the ingest job. The same source item in the same library
is one recording (``uq_recordings_library_id``), so adding it again returns
the existing performance and its jobs, and queues nothing (PIPE-3). If the
first call died between creating the rows and queueing the job, the next one
queues it.

The **ingest job** fills in the performance from the source's metadata (its
title, performer and date, PUB-5, where nothing has set them yet), then queues
the rest of the chain (``boardtape.pipeline.core``). It asks the source for
the metadata only when ``add_item`` was not given it, so a route that already
fetched it to show it (ING-3) does not fetch it twice (ADR-0012). An item the
metadata says is live or upcoming stops there, and nothing is downloaded
(ING-5): a playlist's item can be one that was not when it was listed.
Otherwise the tracklists in the metadata, the recording's chapters and the
timestamps in its description, are stored before the chain is queued
(``boardtape.pipeline.tracklists.import_source_tracklists``, SET-3), so the
operator sees them while the recording downloads.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import (
    JobContext,
    LiveStatus,
    SourceKind,
    SourceMetadata,
    SourceRef,
    clean_text,
    load_stored,
)

from ..db.models import Job, Performance, PerformanceState, Recording
from ..jobs.backend import JobBackend, JobRecord, JobSpec
from ..renditions.tags import normalize_artist
from .core import (
    CHAIN,
    INGEST,
    Services,
    dedupe_key,
    enqueue_chain,
    load,
    source_for,
    source_item,
    write_session,
)
from .errors import ItemIsLive

__all__ = [
    "REFUSED_LIVE_STATUSES",
    "Added",
    "add_item",
    "apply_metadata",
    "live_refusal",
    "run_ingest",
    "source_fields",
]

#: How a downloaded recording came into the library (``recordings.origin``).
ORIGIN_DOWNLOAD = "download"

#: The live statuses of an item that is never queued (ING-5).
REFUSED_LIVE_STATUSES = frozenset({LiveStatus.LIVE, LiveStatus.UPCOMING})


def live_refusal(live_status: str) -> ItemIsLive:
    """The refusal of an item that is a live stream or an upcoming premiere (ING-5)."""
    if live_status == LiveStatus.UPCOMING:
        return ItemIsLive(
            "This is an upcoming premiere or stream: there is nothing to download yet.",
            hint="Add it again once it has been published and has ended.",
        )
    return ItemIsLive(
        "This is a live stream: it can be added only once it has ended.",
        hint="Add it again once the stream has ended.",
    )


@dataclass(frozen=True)
class Added:
    """What ``add_item`` did: the performance, and its jobs, oldest first.

    ``created`` is false when the source item was already in the library.
    """

    performance_id: int
    recording_id: int
    created: bool
    jobs: tuple[JobRecord, ...]


def apply_metadata(
    performance: Performance, recording: Recording, metadata: SourceMetadata
) -> None:
    """Store ``metadata`` on ``recording``, and fill the performance's empty fields from it.

    A field that is already set, by an earlier fetch or by the operator
    (PUB-5), is kept; so is a performer from the active tracklist
    (``boardtape.pipeline.performer``). The source's performer is also kept
    apart, the first time, as ``source_performer``: the performer falls back
    to it when no tracklist names one.
    """
    recording.metadata_ = metadata.model_dump(mode="json")
    if metadata.duration_ms is not None:
        recording.duration_ms = metadata.duration_ms
    fields = source_fields(metadata)
    if not performance.source_performer:
        performance.source_performer = fields["performer"]
    for name, value in fields.items():
        if getattr(performance, name) is None or getattr(performance, name) == "":
            setattr(performance, name, value)


def source_fields(metadata: SourceMetadata | None) -> dict[str, Any]:
    """The performance's title, performer and date as the source's metadata gives them.

    Each is None when the source gives none. An edit that clears a field
    fills it from these at once (PUB-5).
    """
    if metadata is None:
        return {"title": None, "performer": None, "performed_on": None}
    return {
        "title": clean_text(metadata.title or "") or None,
        "performer": normalize_artist(metadata.uploader or metadata.channel or "") or None,
        "performed_on": metadata.upload_date,
    }


async def _jobs_of(db: AsyncSession, performance_id: int) -> list[Job]:
    return list(
        (
            await db.scalars(
                select(Job).where(Job.performance_id == performance_id).order_by(Job.id)
            )
        ).all()
    )


async def _find_or_create(
    engine: AsyncEngine,
    library_id: int,
    source_instance_id: int,
    ref: SourceRef,
    metadata: SourceMetadata | None,
    created_by: int | None,
) -> tuple[int, int, bool, list[Job]]:
    """The item's performance and recording ids, created if new, and the performance's jobs."""
    created = False
    async with write_session(engine) as db:
        recording = await db.scalar(
            select(Recording).where(
                Recording.library_id == library_id,
                Recording.source == ref.source,
                Recording.source_kind == ref.kind,
                Recording.external_id == ref.id,
            )
        )
        if recording is None:
            performance = Performance(
                library_id=library_id, state=PerformanceState.QUEUED, created_by=created_by
            )
            db.add(performance)
            await db.flush()
            recording = Recording(
                library_id=library_id,
                performance_id=performance.id,
                origin=ORIGIN_DOWNLOAD,
                source_instance_id=source_instance_id,
                source=ref.source,
                source_kind=ref.kind,
                external_id=ref.id,
                source_url=ref.url,
                created_by=created_by,
            )
            if metadata is not None:
                apply_metadata(performance, recording, metadata)
            db.add(recording)
            await db.flush()
            created = True
        jobs = await _jobs_of(db, recording.performance_id)
        return recording.performance_id, recording.id, created, jobs


async def add_item(
    engine: AsyncEngine,
    backend: JobBackend,
    *,
    library_id: int,
    source_instance_id: int,
    ref: SourceRef,
    metadata: SourceMetadata | None = None,
    created_by: int | None = None,
) -> Added:
    """Add the source item ``ref`` to the library, or return it if it is there (PIPE-3).

    The caller has checked that the library and the source instance exist and
    that the instance's plugin is ``ref.source``. ``ref`` must be a single item.
    """
    if ref.kind != SourceKind.ITEM:
        raise ValueError(f"only a single item can be added, not a {ref.kind}")
    try:
        found = await _find_or_create(
            engine, library_id, source_instance_id, ref, metadata, created_by
        )
    except IntegrityError:
        # PostgreSQL: another request added the same item at the same moment.
        found = await _find_or_create(
            engine, library_id, source_instance_id, ref, metadata, created_by
        )
    performance_id, recording_id, created, jobs = found
    if not jobs:
        await backend.enqueue(
            JobSpec(
                kind=INGEST,
                library_id=library_id,
                performance_id=performance_id,
                dedupe_key=dedupe_key(INGEST, performance_id),
                created_by=created_by,
            )
        )
    records = [
        record
        for job in (jobs or await _fresh_jobs(engine, performance_id))
        if (record := await backend.get(job.id)) is not None
    ]
    return Added(performance_id, recording_id, created, tuple(records))


async def _fresh_jobs(engine: AsyncEngine, performance_id: int) -> list[Job]:
    async with AsyncSession(engine) as db:
        return await _jobs_of(db, performance_id)


async def run_ingest(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The ingest job: the performance's fields from the source's metadata, then the chain."""
    metadata: SourceMetadata | None = None
    async with AsyncSession(services.engine, expire_on_commit=False) as db:
        recording = (await load(db, job.performance_id)).recording
        source, instance_id = None, 0
        if recording.metadata_ is None:
            instance_id, source = await source_for(services, db, recording)
    if source is not None:  # no database connection is held while the source answers
        ctx.progress(stage="metadata", message="Asking the source about the recording.")
        await services.limiter.pace(instance_id, source.rate_limit, ctx)
        metadata = await source.metadata(source_item(recording), ctx)
    async with write_session(services.engine) as db:
        loaded = await load(db, job.performance_id)
        if metadata is None and loaded.recording.metadata_ is not None:
            metadata = load_stored(SourceMetadata, loaded.recording.metadata_)
        if metadata is not None:
            apply_metadata(loaded.performance, loaded.recording, metadata)
        performance_id, library_id = loaded.performance.id, loaded.library.id
        title = loaded.performance.title
    if metadata is not None and metadata.live_status in REFUSED_LIVE_STATUSES:
        raise live_refusal(metadata.live_status)
    # Imported here: the tracklist import job adds recordings through this module.
    from .tracklists import import_source_tracklists

    # Before the chain is queued: its plan reads them (SET-3).
    await import_source_tracklists(
        services, performance_id=performance_id, ctx=ctx, created_by=job.created_by
    )
    jobs = await enqueue_chain(
        services.backend,
        performance_id=performance_id,
        library_id=library_id,
        kinds=CHAIN[1:],
        after=job.id,
        created_by=job.created_by,
    )
    ctx.progress(1.0, stage="ingest", message="The download is queued.")
    return {"title": title, "jobs": jobs}
