# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``JobBackend`` over the ``jobs`` table, on SQLite and PostgreSQL (ADR-0002).

Every write runs in one transaction that first takes the lock it needs:

- On SQLite, the transaction begins with ``BEGIN IMMEDIATE``
  (``boardtape.db.engine.immediate``), which takes the database's write lock
  before anything is read. Its own connection is used, and closed afterwards,
  because the mark sticks to a connection.
- On PostgreSQL, a write for one job first locks that job's row
  (``SELECT ... FOR UPDATE``), and a lease picks its job with ``FOR UPDATE SKIP
  LOCKED``, so two leasers never wait for, or take, the same job.

Only then is the clock read. A write that waited for the lock therefore
compares the lease's expiry with the time it got the lock, not the time it
asked: it can never extend, or write under, a lease that ran out while it
waited. The fence itself is ADR-0002's ``UPDATE ... WHERE lease_owner = me AND
status = 'running' AND lease_expires_at >= now``, with two refinements:

- ``lease_owner`` holds the lease's token, which is new on every lease, so a
  worker's earlier attempt at a job can never write under its later one;
- ``cancelling`` counts as running: it is a running job that has been asked to
  stop, and its worker must still be able to heartbeat and finish it.

The dedupe key relies on the partial unique index ``uq_jobs_active_dedupe_key``. On
SQLite the write lock already serialises two enqueues; on PostgreSQL the second
of two concurrent inserts fails on the index, and ``enqueue`` returns the job
that won.

**Change hook.** ``on_change``, when given, is called with a job's new state
after each transaction that changed it has committed, once per job, in the
order the jobs were written; ``boardtape.jobs.events.EventBus.job_changed`` is
the hook the event stream uses (work package 3.3). A lease, a progress report,
an ending, a cancel (with each queued job it cancelled behind it), a retry
and an enqueue that created a job each call it; a heartbeat, an enqueue that
found its dedupe key taken, and a write that changed nothing do not. A write
that raises, ``LeaseLostError`` included, rolled back and calls nothing. The
hook runs on the caller's event loop, so it must not block; an exception from
it is logged and does not undo the write.

**Lease-expiry hook.** A job whose lease runs out and that must not run again
ends without its handler: no attempt is left to report the outcome. Whoever
the job is for may need to know. ``on_lease_expired``, when given, is called
with each job that a lease expiry ended (failed with ``job.lease_expired``, or
cancelled), as the job now is. It runs inside the transaction that ended the
job, with its connection, so what it writes commits with the job's ending or
not at all: a crash between the two cannot leave one without the other. On
SQLite that transaction holds the write lock (``BEGIN IMMEDIATE``); on
PostgreSQL it holds the job's row lock. The hook writes only its own rows and
never a job's. It runs in a savepoint: if it raises, only what it wrote is
rolled back, the error is logged, and the job still ends, so a broken hook
cannot stop leasing. The backend knows nothing of what the hook does;
``boardtape.pipeline.core.after_lease_expired`` is the pipeline's (bug #167).
Once that transaction has committed, a job it failed gets its line in the
server log (``jobs.failures``), as one its handler failed does.
"""

from __future__ import annotations

import datetime as dt
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, cast

from sqlalchemy import Row, Table, and_, exists, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.sql.elements import ColumnElement

from boardtape.db.engine import immediate
from boardtape.db.models import Job, JobStatus
from boardtape.errors import CodedError, ErrorFields, error_fields

from .backend import (
    DEFAULT_LEASE,
    LEASED_STATUSES,
    Enqueued,
    JobNotFoundError,
    JobRecord,
    JobSpec,
    Lease,
    LeasedJob,
    LeaseExpiredError,
    LeaseLostError,
)
from .context import logging_as_job
from .failures import log_failed
from .redact import REDACTOR

_log = logging.getLogger(__name__)

#: ``Job.__table__`` is typed as any ``FromClause``; it is this ``Table``.
_table = cast(Table, Job.__table__)
jobs = _table.c

#: How often ``enqueue`` and ``retry`` look again after losing a race for a dedupe key.
_DEDUPE_TRIES = 3


#: ``on_lease_expired``: given the transaction's connection and the job as it now is.
LeaseExpiredHook = Callable[[AsyncConnection, JobRecord], Awaitable[None]]


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _record(row: Row[Any]) -> JobRecord:
    return JobRecord(**row._asdict())


def _fence(lease: Lease, now: dt.datetime) -> ColumnElement[bool]:
    """True only for the job ``lease`` names, while ``lease`` still holds it at ``now``."""
    return and_(
        jobs.id == lease.job_id,
        jobs.lease_owner == lease.token,
        jobs.status.in_(LEASED_STATUSES),
        jobs.lease_expires_at >= now,
    )


def _finished(status: str, now: dt.datetime, **values: Any) -> dict[str, Any]:
    """The values that end a job: a final status, no lease, ``finished_at``."""
    return {
        "status": status,
        "finished_at": now,
        "lease_owner": None,
        "lease_expires_at": None,
        "updated_at": now,
        **values,
    }


def _lost(lease: Lease) -> LeaseLostError:
    return LeaseLostError(
        f"job {lease.job_id}: attempt {lease.attempt} no longer holds its lease",
        hint="Stop this attempt without writing anything more for the job.",
    )


class DatabaseJobBackend:
    """The jobs table as a ``JobBackend``.

    ``clock`` returns the current time, aware; tests pass a fake one. ``lease_for``
    is the lease length when ``lease`` or ``heartbeat`` is not given one.
    ``on_change`` and ``on_lease_expired`` are the hooks the module docstring
    describes.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        clock: Callable[[], dt.datetime] = _utcnow,
        lease_for: dt.timedelta = DEFAULT_LEASE,
        on_change: Callable[[JobRecord], object] | None = None,
        on_lease_expired: LeaseExpiredHook | None = None,
    ) -> None:
        if lease_for <= dt.timedelta(0):
            raise ValueError("lease_for must be positive")
        self._engine = engine
        self._clock = clock
        self._lease_for = lease_for
        self._on_change = on_change
        self._on_lease_expired = on_lease_expired

    # ------------------------------------------------------------- transactions

    def _now(self) -> dt.datetime:
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("the clock returned a naive datetime: give it a time zone (UTC)")
        return now

    @asynccontextmanager
    async def _write(
        self, lock_job: int | None = None
    ) -> AsyncIterator[tuple[AsyncConnection, dt.datetime, list[Row[Any]]]]:
        """One write transaction, holding its lock, the time read once it was held,
        and the list the transaction appends each job row it changed to.

        On SQLite the lock is the database's write lock, taken by ``BEGIN
        IMMEDIATE``. On PostgreSQL it is the row lock on ``lock_job``, when one
        is named; a lease takes its row lock itself, with ``SKIP LOCKED``. Once
        the transaction has committed, the change hook gets the changed jobs.
        """
        changed: list[Row[Any]] = []
        async with self._engine.connect() as conn:
            await immediate(conn)
            async with conn.begin():
                if lock_job is not None:
                    await conn.execute(select(jobs.id).where(jobs.id == lock_job).with_for_update())
                yield conn, self._now(), changed
        self._notify(changed)

    def _notify(self, rows: Iterable[Row[Any]]) -> None:
        """Call the change hook with each job's last state, in the order first written."""
        if self._on_change is None:
            return
        latest: dict[int, Row[Any]] = {}
        for row in rows:
            latest[row.id] = row
        for row in latest.values():
            with logging_as_job(row.id):
                try:
                    self._on_change(_record(row))
                except Exception:
                    _log.exception("the job change hook failed for job %s", row.id)

    async def _fenced(self, conn: AsyncConnection, lease: Lease, now: dt.datetime) -> Row[Any]:
        """The job's row, if ``lease`` still holds it at ``now``; otherwise ``LeaseLostError``."""
        row = (await conn.execute(select(*_table.c).where(_fence(lease, now)))).first()
        if row is None:
            raise _lost(lease)
        return row

    @staticmethod
    async def _set(conn: AsyncConnection, job_id: int, values: Mapping[str, Any]) -> Row[Any]:
        result = await conn.execute(
            update(_table).where(jobs.id == job_id).values(**values).returning(*_table.c)
        )
        return result.one()

    @staticmethod
    async def _get(conn: AsyncConnection, job_id: int) -> Row[Any] | None:
        return (await conn.execute(select(*_table.c).where(jobs.id == job_id))).first()

    @staticmethod
    async def _active_with_key(conn: AsyncConnection, key: str) -> Row[Any] | None:
        stmt = select(*_table.c).where(jobs.dedupe_key == key, jobs.finished_at.is_(None))
        return (await conn.execute(stmt)).first()

    @staticmethod
    async def _cancel_waiting(
        conn: AsyncConnection, job_id: int, now: dt.datetime, changed: list[Row[Any]]
    ) -> None:
        """Cancel every queued job that waits on ``job_id``, and on those, and so on.

        Each records ``job_id`` as ``cancelled_with_id``: the job whose cancel
        took it along. ``depends_on`` names an existing, older job, so the
        chain always ends.
        """
        frontier = [job_id]
        while frontier:
            result = await conn.execute(
                update(_table)
                .where(jobs.depends_on_id.in_(frontier), jobs.status == JobStatus.QUEUED)
                .values(**_finished(JobStatus.CANCELLED, now, cancelled_with_id=job_id))
                .returning(*_table.c)
            )
            rows = list(result.all())
            changed.extend(rows)
            frontier = [row.id for row in rows]

    async def _settle_expired(
        self, conn: AsyncConnection, now: dt.datetime, changed: list[Row[Any]]
    ) -> list[Row[Any]]:
        """End the expired leases that must not be leased again, and return their rows.

        A cancelling job whose worker went away is cancelled. A running job on
        its last attempt fails with ``job.lease_expired``. Rows another
        transaction holds are skipped: the next lease settles them. Each job
        ended here then goes to the lease-expiry hook.
        """
        stmt = (
            select(jobs.id, jobs.status)
            .where(
                jobs.status.in_(LEASED_STATUSES),
                jobs.lease_expires_at < now,
                or_(jobs.status == JobStatus.CANCELLING, jobs.attempts >= jobs.max_attempts),
            )
            .with_for_update(skip_locked=True)
        )
        cancelled: list[int] = []
        ended: list[Row[Any]] = []
        for job_id, status in (await conn.execute(stmt)).all():
            if status == JobStatus.CANCELLING:
                ended.append(await self._set(conn, job_id, _finished(JobStatus.CANCELLED, now)))
                cancelled.append(job_id)
            else:
                error = LeaseExpiredError(
                    "The job's worker stopped responding during its last allowed attempt.",
                    hint="Retry the job. If it stops again, check the server's log for a crash.",
                )
                failed = _finished(JobStatus.FAILED, now, error=error_fields(error))
                ended.append(await self._set(conn, job_id, failed))
        changed.extend(ended)
        for job_id in cancelled:
            await self._cancel_waiting(conn, job_id, now, changed)
        for row in ended:
            await self._lease_expired(conn, row)
        return ended

    async def _lease_expired(self, conn: AsyncConnection, row: Row[Any]) -> None:
        """Call the lease-expiry hook for ``row``, in a savepoint of this transaction."""
        if self._on_lease_expired is None:
            return
        with logging_as_job(row.id):
            try:
                async with conn.begin_nested():
                    await self._on_lease_expired(conn, _record(row))
            except Exception:
                _log.exception("the lease-expiry hook failed for job %s", row.id)

    # ------------------------------------------------------------- queueing

    async def enqueue(self, spec: JobSpec) -> Enqueued:
        if spec.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        async with self._write() as (conn, now, changed):
            if spec.depends_on is not None and await self._get(conn, spec.depends_on) is None:
                raise JobNotFoundError(f"job {spec.depends_on} does not exist")
            values = {
                "kind": spec.kind,
                "status": JobStatus.QUEUED,
                "priority": spec.priority,
                "attempts": 0,
                "max_attempts": spec.max_attempts,
                "run_after": spec.run_after or now,
                "dedupe_key": spec.dedupe_key,
                "depends_on_id": spec.depends_on,
                "payload": dict(spec.payload),
                "library_id": spec.library_id,
                "performance_id": spec.performance_id,
                "subscription_id": spec.subscription_id,
                "created_by": spec.created_by,
                "created_at": now,
                "updated_at": now,
            }
            for tries_left in reversed(range(_DEDUPE_TRIES)):
                if spec.dedupe_key is not None:
                    existing = await self._active_with_key(conn, spec.dedupe_key)
                    if existing is not None:
                        return Enqueued(_record(existing), created=False)
                try:
                    async with conn.begin_nested():
                        result = await conn.execute(
                            insert(_table).values(**values).returning(*_table.c)
                        )
                        row = result.one()
                except IntegrityError:
                    # PostgreSQL: a concurrent enqueue took the key first. Read it.
                    if spec.dedupe_key is None or not tries_left:
                        raise
                    continue
                changed.append(row)
                return Enqueued(_record(row), created=True)
        raise AssertionError("unreachable")  # pragma: no cover

    async def get(self, job_id: int) -> JobRecord | None:
        async with self._engine.connect() as conn:
            row = await self._get(conn, job_id)
        return None if row is None else _record(row)

    # ------------------------------------------------------------- leasing

    async def lease(
        self,
        owner: str,
        *,
        kinds: Collection[str] | None = None,
        lease_for: dt.timedelta | None = None,
    ) -> LeasedJob | None:
        if kinds is not None and not kinds:
            return None
        if not await self._may_lease(kinds):
            return None
        lease_for = lease_for or self._lease_for
        leased, ended = await self._lease(owner, kinds, lease_for)
        # The server log hears of a job a lease expiry failed once that has committed (OPS-2).
        for row in ended:
            if row.status == JobStatus.FAILED and row.error is not None:
                log_failed(row.id, row.kind, row.error["code"], row.error["message"])
        return leased

    async def _lease(
        self, owner: str, kinds: Collection[str] | None, lease_for: dt.timedelta
    ) -> tuple[LeasedJob | None, list[Row[Any]]]:
        """``lease``'s transaction: the job leased, and each job a lease expiry ended."""
        row: Row[Any] | None = None
        async with self._write() as (conn, now, changed):
            ended = await self._settle_expired(conn, now, changed)
            dependency = _table.alias("dependency")
            dependency_done = exists().where(
                dependency.c.id == jobs.depends_on_id,
                dependency.c.status == JobStatus.SUCCEEDED,
            )
            due = or_(
                and_(
                    jobs.status == JobStatus.QUEUED,
                    jobs.run_after <= now,
                    or_(jobs.depends_on_id.is_(None), dependency_done),
                ),
                and_(jobs.status == JobStatus.RUNNING, jobs.lease_expires_at < now),
            )
            if kinds is not None:
                due = and_(due, jobs.kind.in_(list(kinds)))
            stmt = (
                select(jobs.id)
                .where(due)
                .order_by(jobs.priority.desc(), jobs.run_after, jobs.id)
                .limit(1)
                .with_for_update(skip_locked=True, of=_table)
            )
            job_id = (await conn.execute(stmt)).scalar()
            token = f"{owner}:{secrets.token_hex(8)}"
            if job_id is not None:
                row = await self._set(
                    conn,
                    job_id,
                    {
                        "status": JobStatus.RUNNING,
                        "lease_owner": token,
                        "lease_expires_at": now + lease_for,
                        "heartbeat_at": now,
                        "started_at": now,
                        "attempts": jobs.attempts + 1,
                        "updated_at": now,
                    },
                )
                changed.append(row)
        if row is None:
            return None, ended
        job = _record(row)
        assert job.lease_expires_at is not None
        lease = Lease(
            job_id=job.id, token=token, attempt=job.attempts, expires_at=job.lease_expires_at
        )
        return LeasedJob(lease=lease, job=job), ended

    async def _may_lease(self, kinds: Collection[str] | None) -> bool:
        """Whether a lease could do anything: a job of ``kinds`` is due, or a lease ran out.

        A plain read, which never takes or waits for the write lock, so an idle
        worker polling for work does not take SQLite's write lock once a poll.
        A request that has read in a deferred transaction and then writes fails
        at once with ``database is locked``, without waiting for the busy timeout,
        when another connection holds that lock. The lease itself still selects
        under the lock (ADR-0002); this only skips it when it would find nothing.
        """
        now = self._now()
        dependency = _table.alias("dependency")
        queued = and_(
            jobs.status == JobStatus.QUEUED,
            jobs.run_after <= now,
            or_(
                jobs.depends_on_id.is_(None),
                exists().where(
                    dependency.c.id == jobs.depends_on_id,
                    dependency.c.status == JobStatus.SUCCEEDED,
                ),
            ),
        )
        if kinds is not None:
            queued = and_(queued, jobs.kind.in_(list(kinds)))
        # Every kind's: the lease settles expired leases whatever their kind.
        expired = and_(jobs.status.in_(LEASED_STATUSES), jobs.lease_expires_at < now)
        async with self._engine.connect() as conn:
            return bool((await conn.execute(select(exists().where(or_(queued, expired))))).scalar())

    async def heartbeat(self, lease: Lease, *, lease_for: dt.timedelta | None = None) -> Lease:
        lease_for = lease_for or self._lease_for
        # Not a change anyone watches: the hook is not called.
        async with self._write(lock_job=lease.job_id) as (conn, now, _):
            result = await conn.execute(
                update(_table)
                .where(_fence(lease, now))
                .values(lease_expires_at=now + lease_for, heartbeat_at=now, updated_at=now)
                .returning(jobs.status, jobs.lease_expires_at)
            )
            row = result.first()
        if row is None:
            raise _lost(lease)
        return replace(
            lease,
            expires_at=row.lease_expires_at,
            cancel_requested=row.status == JobStatus.CANCELLING,
        )

    async def progress(self, lease: Lease, progress: Mapping[str, Any]) -> Lease:
        async with self._write(lock_job=lease.job_id) as (conn, now, changed):
            result = await conn.execute(
                update(_table)
                .where(_fence(lease, now))
                .values(progress=dict(progress), updated_at=now)
                .returning(*_table.c)
            )
            row = result.first()
            if row is None:
                raise _lost(lease)
            changed.append(row)
        return replace(lease, cancel_requested=row.status == JobStatus.CANCELLING)

    async def complete(self, lease: Lease, result: Mapping[str, Any] | None = None) -> str:
        async with self._write(lock_job=lease.job_id) as (conn, now, changed):
            await self._fenced(conn, lease, now)
            values = _finished(
                JobStatus.SUCCEEDED,
                now,
                result=None if result is None else dict(result),
                error=None,
            )
            row = await self._set(conn, lease.job_id, values)
            changed.append(row)
        return row.status

    async def fail(
        self, lease: Lease, error: CodedError, *, retry_at: dt.datetime | None = None
    ) -> str:
        fields: ErrorFields = error_fields(error)
        # A plugin's message may quote a URL or a command line: redact it as the
        # job log is, since the API and the event stream show it (SEC-7).
        fields["message"] = REDACTOR(fields["message"])
        if fields["hint"] is not None:
            fields["hint"] = REDACTOR(fields["hint"])
        async with self._write(lock_job=lease.job_id) as (conn, now, changed):
            job = await self._fenced(conn, lease, now)
            if job.status == JobStatus.CANCELLING:
                values = _finished(JobStatus.CANCELLED, now, error=fields)
            elif retry_at is not None and error.retryable and job.attempts < job.max_attempts:
                values = {
                    "status": JobStatus.QUEUED,
                    "run_after": retry_at,
                    "error": fields,
                    "lease_owner": None,
                    "lease_expires_at": None,
                    "updated_at": now,
                }
            else:
                values = _finished(JobStatus.FAILED, now, error=fields)
            row = await self._set(conn, lease.job_id, values)
            changed.append(row)
            if row.status == JobStatus.CANCELLED:
                await self._cancel_waiting(conn, lease.job_id, now, changed)
        return row.status

    async def release(self, lease: Lease) -> str:
        async with self._write(lock_job=lease.job_id) as (conn, now, changed):
            job = await self._fenced(conn, lease, now)
            if job.status == JobStatus.CANCELLING:
                row = await self._set(conn, lease.job_id, _finished(JobStatus.CANCELLED, now))
                changed.append(row)
                await self._cancel_waiting(conn, lease.job_id, now, changed)
            else:
                values = {
                    "status": JobStatus.QUEUED,
                    "attempts": jobs.attempts - 1,
                    "run_after": now,
                    "lease_owner": None,
                    "lease_expires_at": None,
                    "updated_at": now,
                }
                row = await self._set(conn, lease.job_id, values)
                changed.append(row)
        return row.status

    # ------------------------------------------------------------- operator actions

    async def cancel(self, job_id: int) -> JobRecord | None:
        async with self._write(lock_job=job_id) as (conn, now, changed):
            row = await self._get(conn, job_id)
            if row is None:
                return None
            if row.status == JobStatus.QUEUED:
                row = await self._set(conn, job_id, _finished(JobStatus.CANCELLED, now))
                changed.append(row)
                await self._cancel_waiting(conn, job_id, now, changed)
            elif row.status == JobStatus.RUNNING:
                row = await self._set(
                    conn, job_id, {"status": JobStatus.CANCELLING, "updated_at": now}
                )
                changed.append(row)
        return _record(row)

    async def retry(self, job_id: int) -> JobRecord | None:
        async with self._write(lock_job=job_id) as (conn, now, changed):
            row = await self._get(conn, job_id)
            if row is None:
                return None
            if row.status not in (JobStatus.FAILED, JobStatus.CANCELLED):
                return _record(row)
            values = {
                "status": JobStatus.QUEUED,
                "attempts": 0,
                "run_after": now,
                "progress": None,
                "result": None,
                "error": None,
                "finished_at": None,
                "lease_owner": None,
                "lease_expires_at": None,
                "retried_at": now,
                "cancelled_with_id": None,
                "updated_at": now,
            }
            for tries_left in reversed(range(_DEDUPE_TRIES)):
                if row.dedupe_key is not None:
                    other = await self._active_with_key(conn, row.dedupe_key)
                    if other is not None:
                        return _record(other)
                try:
                    async with conn.begin_nested():
                        retried = await self._set(conn, job_id, values)
                except IntegrityError:
                    if row.dedupe_key is None or not tries_left:
                        raise
                    continue
                changed.append(retried)
                return _record(retried)
        raise AssertionError("unreachable")  # pragma: no cover


__all__ = ["DatabaseJobBackend", "LeaseExpiredHook"]
