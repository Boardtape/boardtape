# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Republishing a performance after a change to what it publishes (PIPE-4).

A change to a performance's active tracklist, its metadata or its artwork is
published again by plan, render and publish: the plan reads the performance
afresh, and publish rewrites only the files whose content changed (PUB-2).
Whatever makes such a change calls ``request_republish`` once it has
committed it. Work packages 5.2 (a tracklist imported or chosen), 5.7 (an
edit), 5.8 (metadata and artwork) and 6.5 share it.

**The interface.** ``request_republish(backend, engine, performance_id=...,
created_by=...)`` returns the job that will carry the change, or ``None``
when none had to be queued. It never waits on a plugin, and holds no
transaction when it returns. Call it after the change is committed: a plan
that starts after that reads it.

**Why not just queue the three steps.** Each step's dedupe key,
``<kind>:performance:<id>``, is unique among active jobs, so queueing plan,
render and publish while the performance's chain runs would return the
running jobs (PIPE-3). A plan that has already started has already read the
performance, and its chain would publish what it read, not the change. So the
helper looks at the performance's latest plan, render and publish jobs:

=============================  ===================================================
the latest plan is              what ``request_republish`` does
=============================  ===================================================
none (the chain is not queued   Nothing: the plan, once queued, reads the change.
yet: ingest has not run)
queued (not started)            Nothing new: that plan reads the change. It is returned.
running, or succeeded with its  Queues a ``pipeline.republish`` job that waits on the
render or publish still active  chain's last active step. When it runs, it queues plan,
                                render and publish again, behind itself.
succeeded, and its chain ended  Queues plan, render and publish now.
failed                          Retries it, as Activity's *Retry* does: it had read
                                nothing that reached the files.
cancelled, or its render or     Nothing: an operator's cancel holds until they retry
publish was (PIPE-1)            the step (see *A cancel*).
=============================  ===================================================

A ``pipeline.republish`` job that is queued or running is returned as it is,
and the change folds into it: its plan waits on it, so it has not started.
Its dedupe key is ``pipeline.republish:performance:<id>``, so however many
changes arrive while the chain runs, one republish follows it.

**A failed step.** A republish job that waits on a chain stuck behind a
failed step waits with it, as the steps do, until the operator retries that
step; once the chain has finished, the republish runs.

**A cancel** cancels the queued republish behind it, as it cancels every step
behind it, and the republish records which step's cancel took it along
(``jobs.cancelled_with_id``). A retry of that step queues it again
(``core.after_retry``, #232): retrying a cancelled render or publish
publishes what its plan read, then the republish publishes the change.
Retrying a cancelled plan, or an earlier step, reads the change itself, so
the republish is not queued again and the change is published once. A
republish the operator cancelled itself stays cancelled until they retry it.

**A working copy that is gone** (#399, PRD-0001 HA-4, REC-6). Plan, render
and publish need the recording's working copy, which a backup that leaves out
the work directory does not bring back. So where the table above says plan,
render and publish are queued (by the helper once the chain has ended, or by
the ``pipeline.republish`` job when it runs), ``steps_for`` first looks at the
working copy. When it is not in place and the recording can be downloaded
again (``working_copy.source_audio``), download and probe are queued before
them: the steps **Download again** queues (``DOWNLOAD_AGAIN``). Nothing else
looks at working copies, so only a performance that is republished is
downloaded, one at a time and within its source's rate limit. A recording that
cannot be downloaded again, and a working copy that is there but changed, run
plan, render and publish as before, and the render says what is wrong.
See ``docs/design/download-again-by-itself.md``.

**A deleted performance** is never republished: the helper queues nothing,
and a republish job that runs for one does nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import JobContext

from ..db.models import Job, JobStatus, Performance, PerformanceState
from ..jobs.backend import JobBackend, JobRecord, JobSpec
from .core import (
    CHAIN,
    DOWNLOAD,
    PLAN,
    PUBLISH,
    RENDER,
    REPUBLISH,
    Services,
    after_retry,
    dedupe_key,
    enqueue_chain,
)
from .working_copy import source_audio

__all__ = [
    "DOWNLOAD_AGAIN",
    "REPUBLISH",
    "STEPS",
    "request_republish",
    "run_republish",
    "steps_for",
]

#: The steps a republish runs, in order.
STEPS: Final = (PLAN, RENDER, PUBLISH)
#: The steps of **Download again**, and of a republish whose working copy is gone (REC-6, #399).
DOWNLOAD_AGAIN: Final = CHAIN[CHAIN.index(DOWNLOAD) :]

#: Statuses of a job that will still run, or is running.
_PENDING: Final = (JobStatus.QUEUED, JobStatus.RUNNING)


async def _latest(db: AsyncSession, performance_id: int) -> dict[str, tuple[int, str]]:
    """The id and status of the performance's latest job of each republish kind."""
    kinds = (*STEPS, REPUBLISH)
    newest = (
        select(Job.kind, func.max(Job.id).label("id"))
        .where(Job.performance_id == performance_id, Job.kind.in_(kinds))
        .group_by(Job.kind)
        .subquery()
    )
    rows = await db.execute(
        select(Job.kind, Job.id, Job.status).join(newest, newest.c.id == Job.id)
    )
    return {kind: (job_id, status) for kind, job_id, status in rows}


async def steps_for(engine: AsyncEngine, work_dir: Path, performance_id: int) -> tuple[str, ...]:
    """The steps that republish ``performance_id`` now: ``STEPS``, or ``DOWNLOAD_AGAIN``.

    ``DOWNLOAD_AGAIN`` when its working copy is not in place and its recording
    can be downloaded again (#399). See the module docstring.
    """
    async with AsyncSession(engine) as db:
        audio = await source_audio(db, work_dir, performance_id)
    return DOWNLOAD_AGAIN if audio.download_first else STEPS


async def request_republish(
    backend: JobBackend,
    engine: AsyncEngine,
    *,
    performance_id: int,
    work_dir: Path,
    created_by: int | None = None,
) -> JobRecord | None:
    """Make sure a committed change to ``performance_id`` gets published (PIPE-4).

    See the module docstring. Returns the plan or ``pipeline.republish`` job
    that will carry the change, or ``None`` when no job had to be queued for
    it: the chain is not queued yet, an operator's cancel holds it, or the
    performance is deleted or gone. When the chain has ended, the job
    returned is the download's if the working copy has to be downloaded
    again first (``steps_for``). ``work_dir`` is the server's work directory,
    where the working copies are.
    """
    async with AsyncSession(engine) as db:
        row = (
            await db.execute(
                select(Performance.library_id, Performance.state).where(
                    Performance.id == performance_id
                )
            )
        ).first()
        latest = await _latest(db, performance_id) if row is not None else {}
    if row is None or row.state == PerformanceState.DELETED:
        return None
    library_id = row.library_id

    republish = latest.get(REPUBLISH)
    if republish is not None and republish[1] in _PENDING:
        return await backend.get(republish[0])  # its plan has not started: it folds in

    plan = latest.get(PLAN)
    if plan is None:
        return None  # the chain is not queued yet; its plan will read the change
    plan_id, plan_status = plan
    if plan_status == JobStatus.QUEUED:
        return await backend.get(plan_id)
    if plan_status == JobStatus.FAILED:
        retried = await backend.retry(plan_id)
        if retried is not None:
            await after_retry(backend, engine, retried)
        return retried
    if plan_status in (JobStatus.CANCELLED, JobStatus.CANCELLING):
        return None

    # The plan has started, so it has read the performance, or will have.
    tail: int | None = plan_id if plan_status == JobStatus.RUNNING else None
    for kind in (RENDER, PUBLISH):
        job = latest.get(kind)
        if job is None or job[0] < plan_id:
            continue
        if job[1] in (JobStatus.CANCELLED, JobStatus.CANCELLING):
            return None
        if job[1] in _PENDING:
            tail = job[0]
    if tail is None:  # the chain has ended: plan, render and publish again now
        kinds = await steps_for(engine, work_dir, performance_id)
        jobs = await enqueue_chain(
            backend,
            performance_id=performance_id,
            library_id=library_id,
            kinds=kinds,
            after=None,
            created_by=created_by,
        )
        return await backend.get(jobs[kinds[0]])
    enqueued = await backend.enqueue(
        JobSpec(
            kind=REPUBLISH,
            library_id=library_id,
            performance_id=performance_id,
            dedupe_key=dedupe_key(REPUBLISH, performance_id),
            depends_on=tail,
            created_by=created_by,
        )
    )
    return enqueued.job


async def run_republish(
    services: Services, job: JobRecord, ctx: JobContext
) -> Mapping[str, Any] | None:
    """The ``pipeline.republish`` job: queue plan, render and publish behind itself."""
    if job.performance_id is None or job.library_id is None:
        return {"skipped": "no performance"}
    async with AsyncSession(services.engine) as db:
        state = await db.scalar(
            select(Performance.state).where(Performance.id == job.performance_id)
        )
    if state is None or state == PerformanceState.DELETED:
        return {"skipped": "deleted"}
    kinds = await steps_for(services.engine, services.work_dir, job.performance_id)
    jobs = await enqueue_chain(
        services.backend,
        performance_id=job.performance_id,
        library_id=job.library_id,
        kinds=kinds,
        after=job.id,
        created_by=job.created_by,
    )
    if kinds == DOWNLOAD_AGAIN:
        ctx.log.info("The recording's downloaded audio is gone: it is downloaded again first.")
        message = (
            "The recording's downloaded audio is gone: download, probe, plan, render "
            "and publish are queued."
        )
    else:
        message = "Plan, render and publish are queued."
    ctx.progress(1.0, stage="republish", message=message)
    return {"jobs": jobs}
