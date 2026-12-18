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

The dedupe key relies on ``uq_jobs_active_dedupe_key`` (revision 0002). On
SQLite the write lock already serialises two enqueues; on PostgreSQL the second
of two concurrent inserts fails on the index, and ``enqueue`` returns the job
that won.
"""

from __future__ import annotations

import datetime as dt
import secrets
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Mapping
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

#: ``Job.__table__`` is typed as any ``FromClause``; it is this ``Table``.
_table = cast(Table, Job.__table__)
jobs = _table.c

#: How often ``enqueue`` and ``retry`` look again after losing a race for a dedupe key.
_DEDUPE_TRIES = 3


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
    """

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        clock: Callable[[], dt.datetime] = _utcnow,
        lease_for: dt.timedelta = DEFAULT_LEASE,
    ) -> None:
        if lease_for <= dt.timedelta(0):
            raise ValueError("lease_for must be positive")
        self._engine = engine
        self._clock = clock
        self._lease_for = lease_for

    # ------------------------------------------------------------- transactions

    def _now(self) -> dt.datetime:
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("the clock returned a naive datetime: give it a time zone (UTC)")
        return now

    @asynccontextmanager
    async def _write(
        self, lock_job: int | None = None
    ) -> AsyncIterator[tuple[AsyncConnection, dt.datetime]]:
        """One write transaction, holding its lock, and the time read once it was held.

        On SQLite the lock is the database's write lock, taken by ``BEGIN
        IMMEDIATE``. On PostgreSQL it is the row lock on ``lock_job``, when one
        is named; a lease takes its row lock itself, with ``SKIP LOCKED``.
        """
        async with self._engine.connect() as conn:
            await immediate(conn)
            async with conn.begin():
                if lock_job is not None:
                    await conn.execute(select(jobs.id).where(jobs.id == lock_job).with_for_update())
                yield conn, self._now()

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
        conn: AsyncConnection, job_ids: Iterable[int], now: dt.datetime
    ) -> None:
        """Cancel every queued job that waits on one of ``job_ids``, and on those, and so on.

        ``depends_on`` names an existing, older job, so the chain always ends.
        """
        frontier = list(job_ids)
        while frontier:
            result = await conn.execute(
                update(_table)
                .where(jobs.depends_on_id.in_(frontier), jobs.status == JobStatus.QUEUED)
                .values(**_finished(JobStatus.CANCELLED, now))
                .returning(jobs.id)
            )
            frontier = list(result.scalars())

    async def _settle_expired(self, conn: AsyncConnection, now: dt.datetime) -> None:
        """End the expired leases that must not be leased again.

        A cancelling job whose worker went away is cancelled. A running job on
        its last attempt fails with ``job.lease_expired``. Rows another
        transaction holds are skipped: the next lease settles them.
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
        for job_id, status in (await conn.execute(stmt)).all():
            if status == JobStatus.CANCELLING:
                await self._set(conn, job_id, _finished(JobStatus.CANCELLED, now))
                cancelled.append(job_id)
            else:
                error = LeaseExpiredError(
                    "The job's worker stopped responding during its last allowed attempt.",
                    hint="Retry the job. If it stops again, check the server's log for a crash.",
                )
                await self._set(
                    conn, job_id, _finished(JobStatus.FAILED, now, error=error_fields(error))
                )
        await self._cancel_waiting(conn, cancelled, now)

    # ------------------------------------------------------------- queueing

    async def enqueue(self, spec: JobSpec) -> Enqueued:
        if spec.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        async with self._write() as (conn, now):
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
        lease_for = lease_for or self._lease_for
        async with self._write() as (conn, now):
            await self._settle_expired(conn, now)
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
            if job_id is None:
                return None
            token = f"{owner}:{secrets.token_hex(8)}"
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
        job = _record(row)
        assert job.lease_expires_at is not None
        lease = Lease(
            job_id=job.id, token=token, attempt=job.attempts, expires_at=job.lease_expires_at
        )
        return LeasedJob(lease=lease, job=job)

    async def heartbeat(self, lease: Lease, *, lease_for: dt.timedelta | None = None) -> Lease:
        lease_for = lease_for or self._lease_for
        async with self._write(lock_job=lease.job_id) as (conn, now):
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
        async with self._write(lock_job=lease.job_id) as (conn, now):
            result = await conn.execute(
                update(_table)
                .where(_fence(lease, now))
                .values(progress=dict(progress), updated_at=now)
                .returning(jobs.status)
            )
            status = result.scalar()
        if status is None:
            raise _lost(lease)
        return replace(lease, cancel_requested=status == JobStatus.CANCELLING)

    async def complete(self, lease: Lease, result: Mapping[str, Any] | None = None) -> str:
        async with self._write(lock_job=lease.job_id) as (conn, now):
            await self._fenced(conn, lease, now)
            values = _finished(
                JobStatus.SUCCEEDED,
                now,
                result=None if result is None else dict(result),
                error=None,
            )
            row = await self._set(conn, lease.job_id, values)
        return row.status

    async def fail(
        self, lease: Lease, error: CodedError, *, retry_at: dt.datetime | None = None
    ) -> str:
        fields: ErrorFields = error_fields(error)
        async with self._write(lock_job=lease.job_id) as (conn, now):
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
            if row.status == JobStatus.CANCELLED:
                await self._cancel_waiting(conn, [lease.job_id], now)
        return row.status

    async def release(self, lease: Lease) -> str:
        async with self._write(lock_job=lease.job_id) as (conn, now):
            job = await self._fenced(conn, lease, now)
            if job.status == JobStatus.CANCELLING:
                row = await self._set(conn, lease.job_id, _finished(JobStatus.CANCELLED, now))
                await self._cancel_waiting(conn, [lease.job_id], now)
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
        return row.status

    # ------------------------------------------------------------- operator actions

    async def cancel(self, job_id: int) -> JobRecord | None:
        async with self._write(lock_job=job_id) as (conn, now):
            row = await self._get(conn, job_id)
            if row is None:
                return None
            if row.status == JobStatus.QUEUED:
                row = await self._set(conn, job_id, _finished(JobStatus.CANCELLED, now))
                await self._cancel_waiting(conn, [job_id], now)
            elif row.status == JobStatus.RUNNING:
                row = await self._set(
                    conn, job_id, {"status": JobStatus.CANCELLING, "updated_at": now}
                )
        return _record(row)

    async def retry(self, job_id: int) -> JobRecord | None:
        async with self._write(lock_job=job_id) as (conn, now):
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
                return _record(retried)
        raise AssertionError("unreachable")  # pragma: no cover


__all__ = ["DatabaseJobBackend"]
