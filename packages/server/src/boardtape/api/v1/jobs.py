# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The job routes: list, detail, log, retry and cancel (ACT-1 to ACT-3, ACT-6).

The Activity screen reads them, and the event stream (``api.v1.events``)
keeps it current between reads. A job is described the same way in both:
the list's items are the stream's ``JobSummary``, without the job's payload,
result or lease token.

- ``GET /api/v1/jobs``: newest first, paged (``limit``, ``cursor``), filtered
  by ``status`` (repeatable) and ``library_id`` (ACT-1, ACT-2).
- ``GET /api/v1/jobs/{job_id}``: a ``JobDetail``: the summary, the job it
  waits on, how many warnings it logged, and whether *Retry* and *Cancel*
  are available, with the reason when one is not (ACT-3, ACT-6).
- ``GET /api/v1/jobs/{job_id}/log``: its log, oldest first, paged, filtered by
  ``attempt``, ``level`` (repeatable) and ``after_id`` (to fetch only lines
  newer than the last one shown). The text was redacted before it was stored
  (SEC-7, ``boardtape.jobs.redact``).
- ``POST /api/v1/jobs/{job_id}/retry``: a failed or cancelled job is queued
  again. Retrying a job that is still active changes nothing. If another
  active job does the same work (the same dedupe key), the answer is that
  job. ``409 job.not_retryable`` for a job that succeeded. A pipeline step
  carries on: the steps after it that a cancel took along with it are queued
  again behind it, and a step the operator cancelled themselves stays so
  (``boardtape.pipeline.core.after_retry``, bugs #178 and #232). A step that
  waits on a step that was cancelled or failed is retried from the earliest
  such step, and the answer is that job (``retry_target``, bug #184).
- ``POST /api/v1/jobs/{job_id}/cancel``: a queued job is cancelled, with the
  queued jobs that wait on it; a running job becomes *cancelling* until its
  worker stops it. Cancelling a cancelled or cancelling job changes nothing.
  ``409 job.not_cancellable`` for a job that succeeded or failed. A pipeline
  step's performance becomes *needs attention* once the step is cancelled
  (``boardtape.pipeline.core.after_cancel``, PIPE-1).

Both actions answer with the job's ``JobDetail``, and both are idempotent.
A missing job is ``404 http.not_found``.

**Authorization.** The list is instance-wide in Phase 1 (``JOBS_LIST``), as
the event stream is. A single job's routes check ``JOBS_READ``,
``JOBS_RETRY`` or ``JOBS_CANCEL`` on the job's library, or on the instance
for a job that belongs to no library (``job_resource``), so that in Phase 2
a library role can reach its library's jobs and never the instance's.

**The backend.** Retry and cancel go through the app's one job backend
(``api.job_deps.JobBackendDep``), which the lifespan starts (work package
3.6): each change reaches the event stream, and a job queued again wakes the
worker.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

import datetime as dt
from typing import Annotated, Any

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...auth.authorize import (
    INSTANCE,
    JOBS_CANCEL,
    JOBS_LIST,
    JOBS_READ,
    JOBS_RETRY,
    InLibrary,
    Resource,
)
from ...db.models import Job, JobLog, JobStatus
from ...jobs.backend import JobRecord
from ...pipeline.core import after_cancel, after_retry, retry_target
from ..deps import DbSession, require
from ..errors import JobNotCancellable, JobNotRetryable, NotFound
from ..job_deps import JobBackendDep
from ..paging import Page, PageQuery, Sort, fetch_page
from .events import JobError, JobSummary

__all__ = [
    "JobAction",
    "JobDetail",
    "JobError",
    "JobLogLine",
    "JobSummary",
    "JobWaitsOn",
    "job_resource",
    "record_of",
    "router",
]

router = APIRouter(prefix="/jobs", tags=["jobs"])

#: ``job_logs.level`` values, lowest first.
LOG_LEVELS = ("debug", "info", "warning", "error")


# ------------------------------------------------------------------ the models


class JobAction(BaseModel):
    """Whether an action on a job is available now, and why not when it is not (ACT-6)."""

    available: bool
    reason: str | None = Field(description="Why the action is not available; null when it is.")


class JobWaitsOn(BaseModel):
    """The job a queued job waits for, to name it and link to it (ACT-3)."""

    id: int
    kind: str
    status: str


class JobDetail(JobSummary):
    """A job, as its detail view shows it (ACT-3, ACT-6)."""

    waits_on: JobWaitsOn | None = Field(
        description="The job this one waits for (``depends_on_id``), while it still exists."
    )
    warnings: int = Field(description="How many warnings the job's log holds, over all attempts.")
    retry: JobAction
    cancel: JobAction


class JobLogLine(BaseModel):
    """One line of a job's log, redacted before it was stored (SEC-7)."""

    id: int
    attempt: int = Field(description="Which attempt wrote it, from 1.")
    logged_at: dt.datetime
    level: str = Field(description="debug, info, warning or error.")
    message: str
    code: str | None = Field(description="A warning's or a failure's code.")
    hint: str | None


# ------------------------------------------------------------------ dependencies


JobId = Annotated[int, Path(description="The job's id.")]


async def job_resource(job_id: JobId, db: DbSession) -> Resource:
    """What a single job's actions are on: its library, or the instance if it has none.

    ``404`` if there is no such job. ``require()`` resolves the actor first,
    so a caller who is not signed in learns nothing about which jobs exist.
    """
    row = (await db.execute(select(Job.id, Job.library_id).where(Job.id == job_id))).first()
    if row is None:
        raise _no_job(job_id)
    return INSTANCE if row.library_id is None else InLibrary(row.library_id)


def _no_job(job_id: int) -> NotFound:
    return NotFound(f"There is no job {job_id}.", hint="It may have been removed after 90 days.")


# ------------------------------------------------------------------ helpers


def record_of(job: Job) -> JobRecord:
    """A ``Job`` row as the backend's ``JobRecord``."""
    return JobRecord(
        id=job.id,
        kind=job.kind,
        status=job.status,
        priority=job.priority,
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        run_after=job.run_after,
        dedupe_key=job.dedupe_key,
        depends_on_id=job.depends_on_id,
        payload=job.payload,
        progress=job.progress,
        result=job.result,
        error=job.error,  # type: ignore[arg-type]  # stored as ErrorFields
        lease_owner=job.lease_owner,
        lease_expires_at=job.lease_expires_at,
        heartbeat_at=job.heartbeat_at,
        library_id=job.library_id,
        performance_id=job.performance_id,
        subscription_id=job.subscription_id,
        created_by=job.created_by,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        updated_at=job.updated_at,
        retried_at=job.retried_at,
        cancelled_with_id=job.cancelled_with_id,
    )


_AVAILABLE = JobAction(available=True, reason=None)


def _unavailable(reason: str) -> JobAction:
    return JobAction(available=False, reason=reason)


def _actions(status: str) -> tuple[JobAction, JobAction]:
    """*Retry* and *Cancel* for a job in ``status`` (ACT-6)."""
    match status:
        case JobStatus.QUEUED | JobStatus.RUNNING:
            return _unavailable("The job has not finished."), _AVAILABLE
        case JobStatus.CANCELLING:
            being_cancelled = "The job is being cancelled."
            return _unavailable(being_cancelled), _unavailable(being_cancelled)
        case JobStatus.SUCCEEDED:
            return _unavailable("The job succeeded."), _unavailable("The job has finished.")
        case JobStatus.FAILED:
            return _AVAILABLE, _unavailable("The job has finished.")
        case JobStatus.CANCELLED:
            return _AVAILABLE, _unavailable("The job was cancelled.")
        case _:
            unknown = f"This version of Boardtape does not know the status {status!r}."
            return _unavailable(unknown), _unavailable(unknown)


async def _detail(db: AsyncSession, job: JobRecord) -> JobDetail:
    waits_on = None
    if job.depends_on_id is not None:
        other = (
            await db.execute(
                select(Job.id, Job.kind, Job.status).where(Job.id == job.depends_on_id)
            )
        ).first()
        if other is not None:
            waits_on = JobWaitsOn(id=other.id, kind=other.kind, status=other.status)
    warnings = await db.scalar(
        select(func.count())
        .select_from(JobLog)
        .where(JobLog.job_id == job.id, JobLog.level == "warning")
    )
    retry, cancel = _actions(job.status)
    summary: dict[str, Any] = JobSummary.of(job).model_dump()
    return JobDetail(
        **summary, waits_on=waits_on, warnings=warnings or 0, retry=retry, cancel=cancel
    )


# ------------------------------------------------------------------ the routes


@router.get("", operation_id="jobs_list", dependencies=[require(JOBS_LIST)])
async def list_jobs(
    db: DbSession,
    page: PageQuery,
    status: Annotated[
        list[JobStatus] | None,
        Query(description="Only jobs in these statuses. Repeat it for more than one."),
    ] = None,
    library_id: Annotated[int | None, Query(description="Only this library's jobs.")] = None,
) -> Page[JobSummary]:
    """Jobs, newest first (ACT-1, ACT-2)."""
    statement = select(Job)
    if status:
        statement = statement.where(Job.status.in_([str(s) for s in status]))
    if library_id is not None:
        statement = statement.where(Job.library_id == library_id)
    rows, next_cursor = await fetch_page(
        db,
        statement,
        [Sort(Job.created_at, descending=True), Sort(Job.id, descending=True)],
        page,
    )
    return Page(items=[JobSummary.of(record_of(job)) for job in rows], next_cursor=next_cursor)


@router.get("/{job_id}", operation_id="jobs_get", dependencies=[require(JOBS_READ, job_resource)])
async def get_job(job_id: JobId, db: DbSession) -> JobDetail:
    """One job, with what its detail view needs (ACT-3, ACT-6)."""
    job = await db.get(Job, job_id)
    if job is None:
        raise _no_job(job_id)
    return await _detail(db, record_of(job))


@router.get(
    "/{job_id}/log", operation_id="jobs_log", dependencies=[require(JOBS_READ, job_resource)]
)
async def get_job_log(
    job_id: JobId,
    db: DbSession,
    page: PageQuery,
    attempt: Annotated[int | None, Query(ge=1, description="Only this attempt's lines.")] = None,
    level: Annotated[
        list[str] | None,
        Query(description="Only lines at these levels: debug, info, warning, error."),
    ] = None,
    after_id: Annotated[
        int | None, Query(description="Only lines after this one: to fetch what is new.")
    ] = None,
) -> Page[JobLogLine]:
    """A job's log, oldest first (ACT-3). Its text was redacted before it was stored (SEC-7)."""
    statement = select(JobLog).where(JobLog.job_id == job_id)
    if attempt is not None:
        statement = statement.where(JobLog.attempt == attempt)
    if level:
        statement = statement.where(JobLog.level.in_(level))
    if after_id is not None:
        statement = statement.where(JobLog.id > after_id)
    rows, next_cursor = await fetch_page(db, statement, [Sort(JobLog.id)], page)
    return Page(
        items=[
            JobLogLine(
                id=row.id,
                attempt=row.attempt,
                logged_at=row.logged_at,
                level=row.level,
                message=row.message,
                code=row.code,
                hint=row.hint,
            )
            for row in rows
        ],
        next_cursor=next_cursor,
    )


@router.post(
    "/{job_id}/retry",
    operation_id="jobs_retry",
    dependencies=[require(JOBS_RETRY, job_resource)],
)
async def retry_job(
    job_id: JobId, request: Request, db: DbSession, backend: JobBackendDep
) -> JobDetail:
    """Queue a failed or cancelled job again (ACT-6). Idempotent.

    The answer is the job queued, which is another job when one with the same
    work was already active. A pipeline step that waits on a step that was
    cancelled or failed is retried from the earliest such step, and the answer
    is that job (``retry_target``). A pipeline step's followers, which a cancel
    cancelled with it, are queued again behind it, and the steps the operator
    cancelled themselves stay cancelled (``after_retry``, PIPE-1).
    """
    await db.commit()  # end the read, so the detail below sees the backend's write
    current = await backend.get(job_id)
    if current is None:
        raise _no_job(job_id)
    target = await retry_target(backend, current)
    job = await backend.retry(target.id)
    if job is None:
        raise _no_job(job_id)
    if job.id == target.id and job.status == JobStatus.SUCCEEDED:
        raise JobNotRetryable()
    await after_retry(backend, request.app.state.engine, job, asked=current)
    return await _detail(db, job)


@router.post(
    "/{job_id}/cancel",
    operation_id="jobs_cancel",
    dependencies=[require(JOBS_CANCEL, job_resource)],
)
async def cancel_job(
    job_id: JobId, request: Request, db: DbSession, backend: JobBackendDep
) -> JobDetail:
    """Cancel a queued or running job (ACT-6). Idempotent.

    A running job is ``cancelling`` until its worker has stopped it, then
    ``cancelled``; the event stream reports both. A cancelled pipeline step
    makes its performance *needs attention* (``after_cancel``, PIPE-1).
    """
    await db.commit()  # end the read, so the detail below sees the backend's write
    job = await backend.cancel(job_id)
    if job is None:
        raise _no_job(job_id)
    if job.status in (JobStatus.SUCCEEDED, JobStatus.FAILED):
        raise JobNotCancellable()
    await after_cancel(request.app.state.engine, job)
    return await _detail(db, job)
