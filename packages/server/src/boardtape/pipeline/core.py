# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What every pipeline job shares: the kinds, the chain, the services, the state.

**The jobs** (PIPE-2), in the order they run, each its own kind, so a failure
in one is retried without repeating the ones before it:

=====================  ==========================================================
``pipeline.ingest``    Fill in the performance from the source's metadata, then
                       queue the rest of the chain.
``pipeline.download``  Download the source audio into the recording's working copy.
``pipeline.probe``     Read the working copy's duration with ffprobe.
``pipeline.plan``      Decide the library paths, and the chapters and CUE sheet
                       when there is an active tracklist; refuse a taken path.
``pipeline.render``    Make the files to publish from the working copy: tags,
                       chapters, the CUE sheet and the cover.
``pipeline.publish``   Write them into the library, each atomically, and record them.
=====================  ==========================================================

A publish that changed a file then queues the library's notify job,
``player.notify`` (``boardtape.pipeline.notify``). That job is not a step:
it is about a library, not a performance, and is not in ``CHAIN`` or
``STATE_DURING``, so neither its failure nor its lease running out changes a
performance's state (PIPE-2), and ``after_lease_expired``, ``after_retry``
and ``retry_target`` leave it alone.

Each job after the first waits on the one before it (``depends_on``), and
carries ``performance_id``. Its dedupe key is ``<kind>:performance:<id>``, so
queueing a step that is already queued or running returns that job (PIPE-3).
Plan, render and publish hand their results on through ``jobs.result``: render
reads the plan job's, publish the render job's (``upstream_result``).

**The performance's state** (PIPE-1) follows its jobs: *queued* until the
download starts, *downloading* during it, *processing* from probe to publish,
*published* once publish has written every file. A step that fails for good
(an error not worth retrying, or its last attempt) makes it *needs attention*;
the failed step is the performance's latest failed job (``jobs.performance_id``).
A deleted performance's jobs do nothing and succeed.

A step whose worker dies during its last attempt has no handler left to say
so: the job backend fails the job with ``job.lease_expired`` once its lease
has run out, and calls ``after_lease_expired``, which makes the performance
*needs attention* in the same transaction (bug #167). A cancelled step, by an
operator's cancel or by a cancelling job whose lease ran out, leaves the
performance's state as it was.

**Retry** (ACT-6). A cancel also cancels the steps queued behind the step,
and the job backend's retry queues only the job it is given. So the retry
route calls ``after_retry``, which queues again the steps after a retried
step (bug #178): the performance then carries on to *published*, whether the
step had failed (its followers still queued, and found again by their dedupe
keys) or been cancelled (its followers cancelled with it, and queued anew).
A cancelled step that waits on a step that was cancelled or failed would wait
for good once queued, as a job runs only once the job it waits on has
succeeded. So the route first asks ``retry_target`` which job to retry: the
earliest step before it that has not succeeded, and the route answers with
that job (bug #184).

**Restarts** (PIPE-5, S4). Every step can run again from its start, after a
crash at any point, and end as an uninterrupted run would: each reads its
inputs from the database and the work directory, writes its outputs under a
new name and renames them into place, and records them last.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from boardtape_sdk import JobContext, SourceItem, SourcePlugin, SourceRef

from ..config.settings import ToolsSettings
from ..db.engine import immediate
from ..db.models import (
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    PluginInstance,
    PluginKind,
    Recording,
)
from ..errors import CodedError
from ..jobs.backend import JobBackend, JobRecord, JobSpec
from ..jobs.worker import TRANSIENT_ERRORS, JobHandler
from ..plugins.instances import PluginInstances
from .errors import PerformanceGone, PipelineInputMissing, SourceInstanceMissing
from .limits import SourceLimiter

log = logging.getLogger(__name__)

__all__ = [
    "CHAIN",
    "DOWNLOAD",
    "INGEST",
    "NOTIFY_DEBOUNCE",
    "PLAN",
    "PROBE",
    "PUBLISH",
    "RENDER",
    "STATE_DURING",
    "Loaded",
    "Services",
    "after_lease_expired",
    "after_retry",
    "dedupe_key",
    "enqueue_chain",
    "load",
    "pipeline_step",
    "retry_target",
    "source_item",
    "upstream_result",
    "write_session",
]

INGEST: Final = "pipeline.ingest"
DOWNLOAD: Final = "pipeline.download"
PROBE: Final = "pipeline.probe"
PLAN: Final = "pipeline.plan"
RENDER: Final = "pipeline.render"
PUBLISH: Final = "pipeline.publish"

#: Every step, in the order it runs.
CHAIN: Final = (INGEST, DOWNLOAD, PROBE, PLAN, RENDER, PUBLISH)

#: The performance's state while each step runs (PIPE-1).
STATE_DURING: Final[Mapping[str, str]] = {
    INGEST: PerformanceState.QUEUED,
    DOWNLOAD: PerformanceState.DOWNLOADING,
    PROBE: PerformanceState.PROCESSING,
    PLAN: PerformanceState.PROCESSING,
    RENDER: PerformanceState.PROCESSING,
    PUBLISH: PerformanceState.PROCESSING,
}


#: How long after a library's first published change its players are told (PLY-1).
NOTIFY_DEBOUNCE: Final = dt.timedelta(seconds=15)


def dedupe_key(kind: str, performance_id: int) -> str:
    """The dedupe key of ``kind``'s job for one performance."""
    return f"{kind}:performance:{int(performance_id)}"


@dataclass(frozen=True)
class Services:
    """What the pipeline's jobs run with. ``work_dir`` is the worker's.

    ``notify_debounce`` is how long after a library's first published change
    its players are told (``boardtape.pipeline.notify``).
    """

    engine: AsyncEngine
    backend: JobBackend
    instances: PluginInstances
    work_dir: Path
    tools: ToolsSettings
    limiter: SourceLimiter
    notify_debounce: dt.timedelta = NOTIFY_DEBOUNCE


@asynccontextmanager
async def write_session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """A session whose one transaction takes the write lock first, committed on success.

    On SQLite the transaction begins ``IMMEDIATE`` (ADR-0002), so two jobs
    writing at once wait for each other instead of failing to upgrade a lock.
    """
    async with engine.connect() as conn:
        await immediate(conn)
        async with AsyncSession(bind=conn, expire_on_commit=False) as db, db.begin():
            yield db


@dataclass(frozen=True)
class Loaded:
    """A performance with its recording and library, as one step reads them."""

    performance: Performance
    recording: Recording
    library: Library


async def load(db: AsyncSession, performance_id: int | None) -> Loaded:
    """The performance ``performance_id``, its recording and library; ``PerformanceGone`` if not."""
    gone = PerformanceGone(
        "The performance this job is about no longer exists.",
        hint="Nothing needs doing: the job has nothing left to work on.",
    )
    if performance_id is None:
        raise gone
    performance = await db.get(Performance, performance_id)
    if performance is None:
        raise gone
    recording = await db.scalar(
        select(Recording).where(Recording.performance_id == performance_id).order_by(Recording.id)
    )
    library = await db.get(Library, performance.library_id)
    if recording is None or library is None:
        raise gone
    return Loaded(performance, recording, library)


def source_item(recording: Recording) -> SourceItem:
    """The source item ``recording`` came from, as the source plugin takes it."""
    return SourceItem(
        ref=SourceRef(
            source=recording.source,
            kind=recording.source_kind,
            id=recording.external_id,
            url=recording.source_url,
        )
    )


async def source_for(
    services: Services, db: AsyncSession, recording: Recording
) -> tuple[int, SourcePlugin]:
    """The live source plugin ``recording`` came from, and its instance's id."""
    row = (
        await db.get(PluginInstance, recording.source_instance_id)
        if recording.source_instance_id is not None
        else None
    )
    if row is None or row.kind != PluginKind.SOURCE:
        raise SourceInstanceMissing(
            "The source instance this recording came from was deleted.",
            hint="Add the recording again through another instance of its source.",
        )
    live = await services.instances.get(db, row)
    return row.id, cast(SourcePlugin, live)


def _set_state_statement(performance_id: int, state: str) -> Any:
    return (
        update(Performance)
        .where(
            Performance.id == performance_id,
            Performance.state != PerformanceState.DELETED,
            Performance.state != state,
        )
        .values(state=state)
    )


async def set_state(engine: AsyncEngine, performance_id: int, state: str) -> None:
    """Set a performance's visible state, unless it was deleted meanwhile."""
    async with write_session(engine) as db:
        await db.execute(_set_state_statement(performance_id, state))


async def after_lease_expired(conn: AsyncConnection, job: JobRecord) -> None:
    """The job backend's lease-expiry hook: mark a pipeline step that failed so (PIPE-1).

    ``DatabaseJobBackend`` calls it, inside the transaction that ended
    ``job``, for each job whose lease ran out when it had no attempt left
    (``job.lease_expired``) or was being cancelled. A failed pipeline step
    makes its performance *needs attention*, unless it was deleted, as a
    handler's final failure would. A cancelled one changes nothing, as an
    operator's cancel changes nothing. Any other kind of job is not the
    pipeline's.
    """
    if job.kind not in STATE_DURING or job.performance_id is None:
        return
    if job.status != JobStatus.FAILED:
        return
    await conn.execute(_set_state_statement(job.performance_id, PerformanceState.NEEDS_ATTENTION))


async def after_retry(backend: JobBackend, job: JobRecord) -> None:
    """Queue the steps after a pipeline step that an operator retried (ACT-6, bug #178).

    ``job`` is what ``JobBackend.retry`` answered: the job queued again, or the
    active job already doing its work. Each step after it is queued to wait on
    it, as ``enqueue_chain`` queues them: a step whose job is still queued or
    running (as after a failure, which leaves them waiting) is found by its
    dedupe key and not queued twice; a step that was cancelled with ``job``
    is queued anew. Ingest queues the steps after it itself, when it succeeds.

    Any other kind of job, and a job that is not active (one that succeeded,
    which cannot be retried), are not the pipeline's to carry on. A deleted
    performance's steps are queued all the same, and do nothing.
    """
    if job.kind not in CHAIN or job.kind == INGEST or job.performance_id is None:
        return
    if job.library_id is None or job.status not in (JobStatus.QUEUED, JobStatus.RUNNING):
        return
    await enqueue_chain(
        backend,
        performance_id=job.performance_id,
        library_id=job.library_id,
        kinds=CHAIN[CHAIN.index(job.kind) + 1 :],
        after=job.id,
        created_by=job.created_by,
    )


#: A step that ended without succeeding: a step waiting on it would never run.
_UNFINISHED: Final = (JobStatus.FAILED, JobStatus.CANCELLED)


async def retry_target(backend: JobBackend, job: JobRecord) -> JobRecord:
    """The job to retry when an operator retries ``job`` (ACT-6, bug #184).

    A pipeline step that waits, directly or through queued steps, on a step
    that was cancelled or failed would never run: the earliest such step
    before it, in the same performance's chain, is retried instead, and
    ``after_retry`` then queues the steps after that one, ``job``'s kind
    included, behind it. The walk back stops at a step that succeeded or is
    running. Any other job, and a step with nothing cancelled or failed before
    it, is retried itself.
    """
    if job.kind not in CHAIN or job.performance_id is None:
        return job
    if job.status not in _UNFINISHED:
        return job
    target, current = job, job
    while current.depends_on_id is not None:
        before = await backend.get(current.depends_on_id)
        if before is None or before.kind not in CHAIN:
            break
        if before.performance_id != job.performance_id:
            break
        if before.status in _UNFINISHED:
            target = before
        elif before.status != JobStatus.QUEUED:
            break  # it succeeded, or is running: what waits on it will run
        current = before
    return target


async def is_deleted(engine: AsyncEngine, performance_id: int | None) -> bool:
    if performance_id is None:
        return False
    async with AsyncSession(engine) as db:
        state = await db.scalar(select(Performance.state).where(Performance.id == performance_id))
    return state == PerformanceState.DELETED


def _final(exc: BaseException, job: JobRecord) -> bool:
    """Whether the worker will record this failure as the job's last."""
    coded = isinstance(exc, CodedError)
    retryable = exc.retryable if coded else isinstance(exc, TRANSIENT_ERRORS)
    return not retryable or job.attempts >= job.max_attempts


StepFunction = Callable[[Services, JobRecord, JobContext], Awaitable[Mapping[str, Any] | None]]


def pipeline_step(kind: str, services: Services, run: StepFunction) -> JobHandler:
    """The job handler for ``kind``: ``run``, with the performance's state kept (PIPE-1)."""

    async def handler(job: JobRecord, context: JobContext) -> Mapping[str, Any] | None:
        if await is_deleted(services.engine, job.performance_id):
            return {"skipped": "deleted"}
        if job.performance_id is not None:
            await set_state(services.engine, job.performance_id, STATE_DURING[kind])
        try:
            return await run(services, job, context)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if job.performance_id is not None and _final(exc, job):
                try:
                    await set_state(
                        services.engine, job.performance_id, PerformanceState.NEEDS_ATTENTION
                    )
                except Exception:
                    log.exception("job %s: could not mark its performance", job.id)
            raise

    handler.__name__ = handler.__qualname__ = f"pipeline_{kind.rsplit('.', 1)[-1]}"
    return handler


async def upstream_result(backend: JobBackend, job: JobRecord, kind: str) -> Mapping[str, Any]:
    """The result of the ``kind`` job this one waits on, directly or through others."""
    current: JobRecord | None = job
    while current is not None and current.depends_on_id is not None:
        current = await backend.get(current.depends_on_id)
        if current is not None and current.kind == kind:
            if current.status == JobStatus.SUCCEEDED and current.result is not None:
                return current.result
            break
    raise PipelineInputMissing(
        f"This job's input, from the {kind.rsplit('.', 1)[-1]} job before it, is gone.",
        hint="Add the recording again, or republish the performance.",
    )


async def enqueue_chain(
    backend: JobBackend,
    *,
    performance_id: int,
    library_id: int,
    kinds: tuple[str, ...],
    after: int | None,
    created_by: int | None,
) -> dict[str, int]:
    """Queue ``kinds`` for a performance, each waiting on the one before, the first on ``after``.

    A step whose job is already queued or running is not queued again: its
    dedupe key returns that job (PIPE-3), and the next step waits on it.
    Returns each kind's job id.
    """
    jobs: dict[str, int] = {}
    previous = after
    for kind in kinds:
        enqueued = await backend.enqueue(
            JobSpec(
                kind=kind,
                library_id=library_id,
                performance_id=performance_id,
                dedupe_key=dedupe_key(kind, performance_id),
                depends_on=previous,
                created_by=created_by,
            )
        )
        jobs[kind] = previous = enqueued.job.id
    return jobs
