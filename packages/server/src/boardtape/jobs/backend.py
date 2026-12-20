# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The ``JobBackend`` protocol: the one way the core queues and runs jobs (ADR-0002).

Phase 1 has one implementation, ``boardtape.jobs.db_backend.DatabaseJobBackend``,
over the ``jobs`` table. Phase 2's HTTP leasing for remote workers will be a
second. Everything here is plain data, so either can stand behind it.

**A job's life.** ``enqueue`` creates a queued job. A worker ``lease``s it,
which makes it running and returns a ``Lease``. While it runs, the worker calls
``heartbeat`` to keep the lease and ``progress`` to report; it ends the attempt
with ``complete``, ``fail`` or ``release``. Anyone may ``cancel`` a job, and
``retry`` one that failed or was cancelled.

**Fencing.** A lease is held by its ``token``, which is new on every lease, even
when the same worker leases the same job again. ``heartbeat``, ``progress``,
``complete``, ``fail`` and ``release`` each land only while the token still holds
an unexpired lease on a running (or cancelling) job; otherwise they change
nothing and raise ``LeaseLostError``. A worker that gets one stops the attempt
at once and writes nothing more for it: someone else may already be running
the job. A worker that outlives its lease can therefore never extend it, report
progress for it or finish it (REL-1).

**Active jobs and dedupe keys.** A job is active while it is queued, running or
cancelling. At most one active job has a given ``dedupe_key``: enqueueing with
the key of an active job returns that job instead (PIPE-3). The key is the
caller's to compose, and global, so it names everything that makes two pieces
of work the same: the kind, the library and the item.

**Dependencies.** A job with ``depends_on`` stays queued until that job has
succeeded. One that waits on a failed job keeps waiting, until the operator
retries the failed job and it succeeds. Cancelling a job cancels every queued
job that waits on it, and every job waiting on those.

**Cancellation.** Cancelling a queued job cancels it. Cancelling a running job
makes it cancelling: the worker learns it from ``Lease.cancel_requested``, which
``heartbeat`` and ``progress`` return, and stops. Its ``complete`` then still
records success, because the work was done; ``fail`` and ``release`` record it
as cancelled.

**The clock.** Every lease and every fenced write reads the clock only once it
holds the job's lock, so a write that waited for the lock can never extend a
lease that ran out while it waited.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from boardtape.db.models import JobStatus
from boardtape.errors import BoardtapeError, CodedError, ErrorFields

#: The statuses of a job that has not finished. ``finished_at`` is NULL exactly then.
ACTIVE_STATUSES = frozenset({JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.CANCELLING})
#: The statuses of a job that holds a lease.
LEASED_STATUSES = frozenset({JobStatus.RUNNING, JobStatus.CANCELLING})

#: How long a lease lasts when the caller does not say.
DEFAULT_LEASE = dt.timedelta(seconds=60)


class LeaseLostError(BoardtapeError):
    """The lease this write needed has ended: it expired, was taken over, or the job finished.

    Nothing was written. The worker must end the attempt without another write.
    """

    code = "job.lease_lost"


class LeaseExpiredError(BoardtapeError):
    """Stored on a job whose worker stopped heartbeating on its last allowed attempt."""

    code = "job.lease_expired"
    retryable = True


class JobNotFoundError(BoardtapeError):
    """A job named by id does not exist (for example ``depends_on``)."""

    code = "job.not_found"


@dataclass(frozen=True, slots=True)
class JobSpec:
    """What to queue. Only ``kind`` is required.

    ``run_after`` defaults to now and must be aware. ``dedupe_key``, when given,
    makes ``enqueue`` return the active job with that key, if there is one,
    instead of creating another; that job keeps its own payload. ``depends_on``
    is the id of the job this one waits for.
    """

    kind: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    library_id: int | None = None
    priority: int = 0
    max_attempts: int = 5
    run_after: dt.datetime | None = None
    dedupe_key: str | None = None
    depends_on: int | None = None
    performance_id: int | None = None
    subscription_id: int | None = None
    created_by: int | None = None


@dataclass(frozen=True, slots=True)
class JobRecord:
    """A job as it stood when it was read. ``lease_owner`` holds the lease's token."""

    id: int
    kind: str
    status: str
    priority: int
    attempts: int
    max_attempts: int
    run_after: dt.datetime
    dedupe_key: str | None
    depends_on_id: int | None
    payload: dict[str, Any]
    progress: dict[str, Any] | None
    result: dict[str, Any] | None
    error: ErrorFields | None
    lease_owner: str | None
    lease_expires_at: dt.datetime | None
    heartbeat_at: dt.datetime | None
    library_id: int | None
    performance_id: int | None
    subscription_id: int | None
    created_by: int | None
    created_at: dt.datetime
    started_at: dt.datetime | None
    finished_at: dt.datetime | None
    updated_at: dt.datetime
    #: When ``retry`` last queued it again; None if it never has.
    retried_at: dt.datetime | None = None
    #: The job whose cancel took this one along, as one queued behind it; None
    #: for a job that was cancelled itself, or is not cancelled.
    cancelled_with_id: int | None = None

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATUSES


@dataclass(frozen=True, slots=True)
class Lease:
    """The fencing token for one attempt at one job.

    ``token`` is ``"<owner>:<random>"``, stored in ``jobs.lease_owner``, and new
    on every lease. ``attempt`` is the job's ``attempts`` after this lease took
    it, for the job log. ``expires_at`` is when the lease runs out unless a
    heartbeat extends it. ``cancel_requested`` is true once someone has asked
    for the job to be cancelled; ``heartbeat`` and ``progress`` refresh it.
    """

    job_id: int
    token: str
    attempt: int
    expires_at: dt.datetime
    cancel_requested: bool = False

    @property
    def staging_tag(self) -> str:
        """The owner this attempt's temp files carry in their names (:func:`staging_tag`)."""
        return staging_tag(self.job_id, self.token)


def staging_tag(job_id: int, token: str) -> str:
    """``<job id>-<12 hex digits>``: names one lease in a temp file's name (PUB-10).

    The digits are the start of the token's SHA-256, so the name says which
    lease made the file without showing the token. The worker stages each
    attempt's files under it (``boardtape.storage.atomic.staging_as``), and the
    staging sweep compares it with the leases the ``jobs`` table holds: a file
    whose lease is gone belongs to a dead attempt. Tokens are new on every
    lease, so a lease that is gone never holds again.
    """
    digest = hashlib.sha256(token.encode("utf-8", "surrogateescape")).hexdigest()
    return f"{int(job_id)}-{digest[:12]}"


@dataclass(frozen=True, slots=True)
class LeasedJob:
    """What ``lease`` returns: the lease, and the job as it stood once leased."""

    lease: Lease
    job: JobRecord


@dataclass(frozen=True, slots=True)
class Enqueued:
    """What ``enqueue`` returns. ``created`` is false when an active job had the dedupe key."""

    job: JobRecord
    created: bool


class JobBackend(Protocol):
    """Queue, lease and finish jobs. See the module docstring for the rules."""

    async def enqueue(self, spec: JobSpec) -> Enqueued:
        """Queue a job, or return the active job with ``spec.dedupe_key``.

        Raises ``JobNotFoundError`` if ``spec.depends_on`` names no job.
        """
        ...

    async def get(self, job_id: int) -> JobRecord | None:
        """The job with this id, or None."""
        ...

    async def lease(
        self,
        owner: str,
        *,
        kinds: Collection[str] | None = None,
        lease_for: dt.timedelta | None = None,
    ) -> LeasedJob | None:
        """Lease the next job that is due, or return None if there is none.

        Due means: queued with ``run_after`` passed and its dependency, if any,
        succeeded; or running with its lease expired, which a crashed worker
        leaves behind (REL-1). Higher ``priority`` first, then earlier
        ``run_after``, then lower id. ``kinds`` limits the kinds considered.

        Before it looks, it settles every job whose lease has expired and that
        must not run again: a cancelling job becomes cancelled, and a running
        job on its last attempt fails with ``job.lease_expired``.
        """
        ...

    async def heartbeat(self, lease: Lease, *, lease_for: dt.timedelta | None = None) -> Lease:
        """Extend the lease to ``lease_for`` from now. Raises ``LeaseLostError``."""
        ...

    async def progress(self, lease: Lease, progress: Mapping[str, Any]) -> Lease:
        """Store ``progress`` as the job's latest report. Raises ``LeaseLostError``.

        Does not extend the lease.
        """
        ...

    async def complete(self, lease: Lease, result: Mapping[str, Any] | None = None) -> str:
        """Record success, with ``result``. Returns the job's new status.

        Raises ``LeaseLostError``.
        """
        ...

    async def fail(
        self, lease: Lease, error: CodedError, *, retry_at: dt.datetime | None = None
    ) -> str:
        """Record ``error`` (as ``ErrorFields``). Returns the job's new status.

        The job is queued again, to run after ``retry_at``, only when
        ``retry_at`` is given, ``error.retryable`` is true and the job has
        attempts left; otherwise it fails. A cancelling job is cancelled.
        Raises ``LeaseLostError``.
        """
        ...

    async def release(self, lease: Lease) -> str:
        """Give the lease back without a result, for a clean shutdown (REL-3).

        The job is queued again at once, and this attempt does not count
        against ``max_attempts``. A cancelling job is cancelled. Returns the
        job's new status. Raises ``LeaseLostError``.
        """
        ...

    async def cancel(self, job_id: int) -> JobRecord | None:
        """Cancel a queued job, or ask a running one to stop. None if there is no such job.

        A queued job is cancelled with every queued job that waits on it, and on
        those; a running one, with them, once its worker has stopped it. Each
        job taken along records this one as ``cancelled_with_id``. A job that
        has already finished is returned unchanged.
        """
        ...

    async def retry(self, job_id: int) -> JobRecord | None:
        """Queue a failed or cancelled job again, with its attempts reset.

        The job records when: ``retried_at`` is the time of its latest retry.
        Its ``cancelled_with_id`` is cleared: it is no longer cancelled.

        Returns the job that will run: this one, or, if another active job now
        has its dedupe key, that one, leaving this one as it was. An active job
        is returned unchanged. None if there is no such job.
        """
        ...
