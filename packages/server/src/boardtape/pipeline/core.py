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

A file imported from an import root (``boardtape.pipeline.import_dir``,
IMP-3) starts with ``pipeline.import`` instead of ingest and download: it
copies the file into the recording's working copy, then queues probe, plan,
render and publish as ingest queues the rest of the chain. It is a step
(``STEPS``, ``STATE_DURING``) but not in ``CHAIN``: a retry of it runs it
again, and it queues the steps after it when it succeeds.

A publish that changed a file then queues the library's notify job,
``player.notify`` (``boardtape.pipeline.notify``). That job is not a step:
it is about a library, not a performance, and is not in ``CHAIN`` or
``STATE_DURING``, so neither its failure nor its lease running out changes a
performance's state (PIPE-2), and ``after_lease_expired`` leaves it alone, and
``retry_step`` retries it as it is.

Each job after the first waits on the one before it (``depends_on``), and
carries ``performance_id``. Its dedupe key is ``<kind>:performance:<id>``, so
queueing a step that is already queued or running returns that job (PIPE-3).
Plan, render and publish hand their results on through ``jobs.result``: render
reads the plan job's, publish the render job's (``upstream_result``).

**The performance's state** (PIPE-1) follows its jobs: *queued* until the
download starts, *downloading* during it, *processing* from probe to publish,
*published* once publish has written every file. A step that fails for good
(an error not worth retrying, or its last attempt) makes it *needs attention*,
and so does a step that is cancelled (PRD-0001 PIPE-1, revision 12). The API
names the step from the performance's jobs (``jobs.performance_id``): its
latest failed or cancelled step, leaving out the steps a cancel took with it.
A deleted performance's jobs do nothing and succeed, and its
state stays *deleted*.

A step whose worker dies during its last attempt has no handler left to say
so: the job backend fails the job with ``job.lease_expired`` once its lease
has run out, and calls ``after_lease_expired``, which makes the performance
*needs attention* in the same transaction (bug #167).

**A cancel** (PIPE-1, work package 6.9) makes the performance *needs
attention* wherever it ends a step, and holds until the operator retries:

- a queued step, cancelled with the steps queued behind it: the cancel route
  calls ``after_cancel`` once the job backend has cancelled it;
- a running step: the job is *cancelling* until its worker stops the handler,
  which marks the performance as it stops (``pipeline_step``), before the
  worker records the job as cancelled;
- a cancelling step whose worker went away: the job backend cancels it once
  its lease has run out, and ``after_lease_expired`` marks the performance in
  that transaction. ``on_lease_expired`` stays the pipeline's only hook in the
  job backend (the product owner, on #169).

A clean shutdown's release (REL-3) is not a cancel: the job is queued again
and the performance keeps its state. While a later step's cancel holds, an
earlier step that is still running keeps the performance *needs attention*
when it starts and when it succeeds (``held_by``): the steps after it do not
run, even when it succeeds.

**Retry** (ACT-6). A cancel also cancels the queued jobs behind the step,
each recording the step as the cancel that took it along
(``jobs.cancelled_with_id``), and the job backend's retry queues only the job
it is given. So the retry route calls ``retry_step``, which also queues again the
steps after a retried step (bug #178), up to the first whose cancel holds
(#232): a step still queued behind a failure is found again by its dedupe
key, a step cancelled along with the retried one is queued anew, and a step
the operator cancelled themselves stays cancelled, as PIPE-1 asks, until they
retry that step. A ``pipeline.republish`` cancelled along with a retried
render or publish is queued again behind the publish, since their plan had
read the performance before the change it carries; a retried plan reads the
change itself. The performance then carries on to *published*, or stays
*needs attention*, naming the held step.
The steps after it are queued **before** the step itself is retried. The job
backend queues and retries in transactions of their own, and the worker may
run a step as soon as its transaction has committed. Were the step retried
first, the worker could finish it and some of the steps after it before they
were looked for: their dedupe keys would find no active job, and they would be
queued, and run, a second time, which could leave a published performance
*processing* for good. While the step is still failed or cancelled, nothing
that waits on it can run. A crash between the two leaves the steps waiting
behind it, as a failure does, until the operator retries it again.
A step that succeeds and was itself retried (``jobs.retried_at``, which the
job backend's retry sets) also makes sure that the steps after it are queued
(``_carry_on``), however it was retried. A step that was not retried queues
nothing, so an operator's cancel of a later waiting step holds, whether made
before the retry or after it (``held_by``).
A cancelled step that waits on a step that was cancelled or failed would wait
for good once queued, as a job runs only once the job it waits on has
succeeded. So ``retry_step`` first asks ``retry_target`` which job to retry: the
earliest step before it that has not succeeded, and the route answers with
that job (bug #184). The operator's retry lifts the cancel of the step they
retried, and those of the steps before it, which it needs. A cancelled
``pipeline.republish`` is retried the same way.

**Restarts** (PIPE-5, S4). Every step can run again from its start, after a
crash at any point, and end as an uninterrupted run would: each reads its
inputs from the database and the work directory, writes its outputs under a
new name and renames them into place, and records them last.
"""

from __future__ import annotations

import asyncio
import contextlib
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
    Job,
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    PluginInstance,
    PluginKind,
    Recording,
)
from ..jobs.backend import JobBackend, JobRecord, JobSpec
from ..jobs.worker import JobHandler, is_retryable
from ..plugins.instances import PluginInstances
from .errors import PerformanceGone, PipelineInputMissing, SourceInstanceMissing
from .limits import SourceLimiter

log = logging.getLogger(__name__)

__all__ = [
    "CHAIN",
    "DOWNLOAD",
    "IMPORT_FILE",
    "INGEST",
    "NOTIFY_DEBOUNCE",
    "PLAN",
    "PROBE",
    "PUBLISH",
    "RENDER",
    "REPUBLISH",
    "STATE_DURING",
    "STEPS",
    "Loaded",
    "Services",
    "after_cancel",
    "after_lease_expired",
    "dedupe_key",
    "enqueue_chain",
    "held_by",
    "load",
    "pipeline_step",
    "retry_step",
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

#: Not a step: queues plan, render and publish once a running chain has ended
#: (``boardtape.pipeline.republish``). Here because a retry queues it again.
REPUBLISH: Final = "pipeline.republish"

#: Every step, in the order it runs.
CHAIN: Final = (INGEST, DOWNLOAD, PROBE, PLAN, RENDER, PUBLISH)

#: The first step of an imported file, in place of ingest and download (IMP-3).
IMPORT_FILE: Final = "pipeline.import"
#: Every kind of step: the chain, and the import that can start it.
STEPS: Final = (IMPORT_FILE, *CHAIN)

#: The performance's state while each step runs (PIPE-1).
STATE_DURING: Final[Mapping[str, str]] = {
    INGEST: PerformanceState.QUEUED,
    IMPORT_FILE: PerformanceState.PROCESSING,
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

    ``data_dir`` is the server's data directory, where an uploaded artwork is
    kept (``boardtape.pipeline.files``).

    ``notify_debounce`` is how long after a library's first published change
    its players are told (``boardtape.pipeline.notify``).

    ``import_roots`` are the configured import roots (``imports.roots``): an
    import job reads only from one of them (IMP-1, SEC-8).
    """

    engine: AsyncEngine
    backend: JobBackend
    instances: PluginInstances
    work_dir: Path
    data_dir: Path
    tools: ToolsSettings
    limiter: SourceLimiter
    notify_debounce: dt.timedelta = NOTIFY_DEBOUNCE
    import_roots: tuple[Path, ...] = ()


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


#: How a step ends that makes its performance *needs attention* (PIPE-1).
_UNFINISHED: Final = (JobStatus.FAILED, JobStatus.CANCELLED)


async def after_lease_expired(conn: AsyncConnection, job: JobRecord) -> None:
    """The job backend's lease-expiry hook: mark a pipeline step that ended so (PIPE-1).

    ``DatabaseJobBackend`` calls it, inside the transaction that ended
    ``job``, for each job whose lease ran out when it had no attempt left
    (``job.lease_expired``) or was being cancelled. A failed or cancelled
    pipeline step makes its performance *needs attention*, unless it was
    deleted, as a handler's final failure or an operator's cancel would (bug
    #167, work package 6.9). Any other kind of job is not the pipeline's.
    """
    if job.kind not in STATE_DURING or job.performance_id is None:
        return
    if job.status not in _UNFINISHED:
        return
    await conn.execute(_set_state_statement(job.performance_id, PerformanceState.NEEDS_ATTENTION))


async def after_cancel(engine: AsyncEngine, job: JobRecord) -> None:
    """Mark the performance of a pipeline step an operator cancelled (PIPE-1, work package 6.9).

    ``job`` is what ``JobBackend.cancel`` answered. A queued step is cancelled
    at once, with the steps queued behind it, so its performance becomes
    *needs attention* now, unless it was deleted. A running step is only
    *cancelling*: its handler marks the performance when the worker stops it,
    and ``after_lease_expired`` does if the worker went away first. Any other
    kind of job, or a job the cancel did not end, changes nothing.

    The cancel route calls it after the cancel has committed. A crash between
    the two leaves the performance in its state; the step before the cancelled
    one, if it still runs, marks it when it starts or succeeds (``held_by``).
    """
    if job.kind not in STATE_DURING or job.performance_id is None:
        return
    if job.status != JobStatus.CANCELLED:
        return
    await set_state(engine, job.performance_id, PerformanceState.NEEDS_ATTENTION)


async def held_by(db: AsyncSession, job: JobRecord) -> list[str]:
    """The steps after ``job``'s whose cancel holds its performance, in ``CHAIN``'s order.

    A step holds when its latest job for the performance was cancelled, and
    not along with ``job`` (``cancelled_with_id``): an operator cancelled it,
    or it was taken along by the cancel of another step, which then holds
    before it. It does not run until the operator retries it (PIPE-1, #232).
    A step cancelled along with ``job`` is what a retry of ``job`` resumes.
    Empty for a job that is not a pipeline step.
    """
    if job.kind not in CHAIN or job.performance_id is None:
        return []
    later = CHAIN[CHAIN.index(job.kind) + 1 :]
    latest = await _latest_jobs(db, job.performance_id, later)
    return [
        kind
        for kind in later
        if (row := latest.get(kind)) is not None
        and row.status == JobStatus.CANCELLED
        and row.cancelled_with_id != job.id
    ]


@dataclass(frozen=True)
class _Latest:
    """The parts of a performance's latest job of one kind that a retry reads."""

    id: int
    status: str
    cancelled_with_id: int | None


async def _latest_jobs(
    db: AsyncSession, performance_id: int, kinds: tuple[str, ...]
) -> dict[str, _Latest]:
    """The performance's latest job of each of ``kinds`` that it has, by kind."""
    rows = await db.execute(
        select(Job.kind, Job.id, Job.status, Job.cancelled_with_id)
        .where(Job.performance_id == performance_id, Job.kind.in_(kinds))
        .order_by(Job.id)
    )
    return {kind: _Latest(job_id, status, with_id) for kind, job_id, status, with_id in rows}


async def _resume(
    backend: JobBackend, engine: AsyncEngine, job: JobRecord, asked: JobRecord | None
) -> None:
    """Queue, behind the retried step ``job``, the steps after it that its retry resumes.

    In ``CHAIN``'s order, up to the first whose cancel holds: a step whose
    latest job is active is found by its dedupe key, one that is not active
    and was not cancelled is queued anew, and a cancelled one is queued anew
    only when it was cancelled along with ``job``, or with a step queued anew
    before it. ``asked``, the job the operator retried when ``retry_target``
    chose an earlier one, lifts the cancel of every step up to its own, since
    it needs them to run.

    Call it while ``job`` is still failed or cancelled, or from ``job``'s own
    handler: the steps behind it cannot have run then, so none is queued
    twice. ``retry_step`` says when it also calls it behind a newer job that
    is already active, to lift a cancel.

    Then the performance's ``pipeline.republish`` (#232). One cancelled along
    with a step resumed here is queued again behind the publish when ``job``
    is a render or a publish: their plan read the performance before the
    change the republish carries. A retried plan, or an earlier step, reads it
    afresh, so its chain publishes the change once and the republish stays
    cancelled. One the operator retried is queued again whatever ``job`` is;
    one the operator cancelled itself stays cancelled.
    """
    assert job.performance_id is not None and job.library_id is not None
    later = CHAIN[CHAIN.index(job.kind) + 1 :]
    async with AsyncSession(engine) as db:
        latest = await _latest_jobs(db, job.performance_id, (*later, REPUBLISH))
    lifted = {job.id}
    up_to = -1
    if asked is not None and asked.performance_id == job.performance_id:
        lifted.add(asked.id)
        if asked.kind in CHAIN:
            up_to = CHAIN.index(asked.kind)
    kinds: list[str] = []
    for kind in later:
        row = latest.get(kind)
        if row is not None and row.status == JobStatus.CANCELLED:
            if CHAIN.index(kind) > up_to and row.cancelled_with_id not in lifted:
                break  # an operator's cancel holds until they retry that step (PIPE-1)
            lifted.add(row.id)
        kinds.append(kind)
    queued = await enqueue_chain(
        backend,
        performance_id=job.performance_id,
        library_id=job.library_id,
        kinds=tuple(kinds),
        after=job.id,
        created_by=job.created_by,
    )
    if len(kinds) < len(later):
        return  # a step holds: a republish behind it waits for that step's retry
    republish = latest.get(REPUBLISH)
    if republish is None or republish.status != JobStatus.CANCELLED:
        return
    retried_itself = asked is not None and republish.id == asked.id
    taken_along = job.kind in (RENDER, PUBLISH) and republish.cancelled_with_id in lifted
    if not (retried_itself or taken_along):
        return
    await backend.enqueue(
        JobSpec(
            kind=REPUBLISH,
            library_id=job.library_id,
            performance_id=job.performance_id,
            dedupe_key=dedupe_key(REPUBLISH, job.performance_id),
            depends_on=queued.get(PUBLISH, job.id),
            created_by=job.created_by,
        )
    )


async def _has_active_twin(engine: AsyncEngine, job: JobRecord) -> bool:
    """Whether an active job has ``job``'s dedupe key: a retry of ``job`` answers with it."""
    if job.dedupe_key is None:
        return False
    twin = select(Job.id).where(Job.dedupe_key == job.dedupe_key, Job.finished_at.is_(None))
    async with AsyncSession(engine) as db:
        return await db.scalar(twin.limit(1)) is not None


async def _holds_a_cancelled_step(engine: AsyncEngine, job: JobRecord) -> bool:
    """Whether the latest job of a step after ``job``'s, or of the republish, was cancelled."""
    assert job.performance_id is not None
    later = CHAIN[CHAIN.index(job.kind) + 1 :]
    async with AsyncSession(engine) as db:
        latest = await _latest_jobs(db, job.performance_id, (*later, REPUBLISH))
    return any(row.status == JobStatus.CANCELLED for row in latest.values())


async def retry_step(backend: JobBackend, engine: AsyncEngine, job: JobRecord) -> JobRecord | None:
    """Retry ``job`` for an operator, and carry its performance on (ACT-6, #178, #184, #232).

    ``job`` may be of any kind. The job retried is ``retry_target``'s, and the
    answer is what ``JobBackend.retry`` answers for it: the job queued again,
    an active job already doing its work, or a job that succeeded, which
    cannot be retried. For a pipeline step, the steps after it are queued to
    wait on it, up to the first whose cancel holds (``_resume``): a step still
    queued, as after a failure, is found by its dedupe key and not queued
    twice; one cancelled along with the retried step is queued anew, and so is
    a republish cancelled with it behind a render or a publish; one the
    operator cancelled themselves stays cancelled until they retry it (PIPE-1).
    Ingest queues the steps after it itself, when it succeeds.

    They are queued before the step is retried, while nothing that waits on it
    can run: see *Retry* in the module docstring. A step that is already
    active has its steps queued or needs none, so nothing is queued for it.
    Where a newer job does the retried step's work, the steps after it were
    queued with it: only the cancels that this retry lifts are looked at.

    A deleted performance's steps are queued all the same, and do nothing.
    """
    target = await retry_target(backend, job)
    if (
        target.kind not in CHAIN
        or target.kind == INGEST
        or target.performance_id is None
        or target.library_id is None
        or target.status not in _UNFINISHED
    ):
        return await backend.retry(target.id)
    if not await _has_active_twin(engine, target):
        await _resume(backend, engine, target, job)
        return await backend.retry(target.id)
    twin = await backend.retry(target.id)
    if (
        twin is not None
        and twin.status in (JobStatus.QUEUED, JobStatus.RUNNING)
        and await _holds_a_cancelled_step(engine, twin)
    ):
        await _resume(backend, engine, twin, job)
    return twin


async def retry_target(backend: JobBackend, job: JobRecord) -> JobRecord:
    """The job to retry when an operator retries ``job`` (ACT-6, bug #184).

    A pipeline step that waits, directly or through queued steps, on a step
    that was cancelled or failed would never run: the earliest such step
    before it, in the same performance's chain, is retried instead, and
    ``retry_step`` queues the steps after that one, ``job``'s kind included,
    behind it. The walk back stops at a step that succeeded or is
    running. Any other job, and a step with nothing cancelled or failed before
    it, is retried itself. So is a ``pipeline.republish`` that waits on such a
    step: ``retry_step`` then queues a republish again behind the chain.
    """
    if (job.kind not in CHAIN and job.kind != REPUBLISH) or job.performance_id is None:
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
    return not is_retryable(exc) or job.attempts >= job.max_attempts


StepFunction = Callable[[Services, JobRecord, JobContext], Awaitable[Mapping[str, Any] | None]]


async def _start(engine: AsyncEngine, job: JobRecord, kind: str) -> None:
    """Set the performance's state for a step that starts: its step's, or held (PIPE-1)."""
    assert job.performance_id is not None
    async with write_session(engine) as db:
        held = await held_by(db, job)
        state = PerformanceState.NEEDS_ATTENTION if held else STATE_DURING[kind]
        await db.execute(_set_state_statement(job.performance_id, state))


async def _carry_on(services: Services, job: JobRecord, kind: str) -> None:
    """What a step does once ``run`` has succeeded, before the worker records it.

    A step that was retried queues the steps after it, up to the first whose
    cancel holds, and a republish cancelled with them, as ``retry_step``
    does (``_resume``); ``retry_step`` has usually queued them already, and
    their dedupe keys find them. A step held by a later cancel leaves the
    performance *needs attention* (``held_by``).
    """
    assert job.performance_id is not None
    if job.retried_at is not None and job.library_id is not None and kind in CHAIN:
        await _resume(services.backend, services.engine, job, None)
    async with AsyncSession(services.engine) as db:
        held = await held_by(db, job)
    if held:
        await set_state(services.engine, job.performance_id, PerformanceState.NEEDS_ATTENTION)


async def _is_cancelling(backend: JobBackend, job: JobRecord) -> bool:
    """Whether an operator's cancel is stopping ``job``, rather than a shutdown (REL-3)."""
    current = await backend.get(job.id)
    return current is not None and current.status == JobStatus.CANCELLING


async def _mark_if_cancelling(services: Services, job: JobRecord) -> None:
    assert job.performance_id is not None
    try:
        if await _is_cancelling(services.backend, job):
            await set_state(services.engine, job.performance_id, PerformanceState.NEEDS_ATTENTION)
    except Exception:
        log.exception("job %s: could not mark its performance", job.id)


#: Writes a stopped handler started, kept until they end (``_shielded``).
_PENDING_WRITES: set[asyncio.Task[None]] = set()


async def _shielded(write: Awaitable[None]) -> None:
    """Await ``write`` in a task of its own, which a second cancel of the handler cannot stop.

    The worker may cancel a stopping handler more than once; the write then
    goes on without it.
    """
    task = asyncio.ensure_future(write)
    _PENDING_WRITES.add(task)
    task.add_done_callback(_PENDING_WRITES.discard)
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.shield(task)


def pipeline_step(kind: str, services: Services, run: StepFunction) -> JobHandler:
    """The job handler for ``kind``: ``run``, with the performance's state kept (PIPE-1).

    The state is the step's when it starts, unless a later step's cancel
    holds the performance. A final failure, or an operator's cancel that
    stops it, makes the performance *needs attention*; a shutdown's stop
    does not (REL-3). Once ``run`` has succeeded, ``_carry_on``.
    """

    async def handler(job: JobRecord, context: JobContext) -> Mapping[str, Any] | None:
        if await is_deleted(services.engine, job.performance_id):
            return {"skipped": "deleted"}
        if job.performance_id is None:
            return await run(services, job, context)
        try:
            await _start(services.engine, job, kind)
            result = await run(services, job, context)
            await _carry_on(services, job, kind)
            return result
        except asyncio.CancelledError:
            await _shielded(_mark_if_cancelling(services, job))
            raise
        except Exception as exc:
            try:
                if _final(exc, job) or await _is_cancelling(services.backend, job):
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
