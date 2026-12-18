# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Job retention: finished jobs go, with their logs, 90 days after they finished (ACT-7).

``remove_expired_jobs`` deletes every job that finished more than
``JOB_RETENTION`` ago, and its ``job_logs`` rows, except:

- **a job that an active job waits on.** ``jobs.depends_on_id`` is ``ON
  DELETE SET NULL``, so deleting it would let its dependent run as if it had
  nothing to wait for;
- **a performance's most recent job of each kind,** which the performance
  keeps a link to for as long as it exists (ACT-7). Once the performance is
  deleted, ``jobs.performance_id`` becomes NULL and the job goes in its turn.

An active job (queued, running or cancelling) has no ``finished_at`` and is
never removed. The 90 days is not a setting in v0.1 (PRD section 14).

It deletes in batches of ``BATCH`` jobs, one short transaction each, so the
worker's writes are never held up for long on SQLite.

``JobRetention`` runs it in the background: once when started, then every
``RUN_EVERY``. ``serve`` starts it from the app's lifespan, after the worker
(work package 3.6); nothing else needs to.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
from typing import Final, cast

from sqlalchemy import ColumnElement, Table, and_, delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import aliased

from ..db.engine import immediate
from ..db.models import Job, JobLog
from .worker import SYSTEM_CLOCK, Clock

__all__ = [
    "BATCH",
    "JOB_RETENTION",
    "RUN_EVERY",
    "JobRetention",
    "remove_expired_jobs",
]

log = logging.getLogger(__name__)

#: How long a finished job and its log are kept (ACT-7). Not a setting in v0.1.
JOB_RETENTION: Final = dt.timedelta(days=90)
#: How often ``JobRetention`` looks for expired jobs.
RUN_EVERY: Final = dt.timedelta(hours=6)
#: The most jobs one transaction deletes.
BATCH: Final = 500

_jobs = cast(Table, Job.__table__)
_logs = cast(Table, JobLog.__table__)


def _expired(cutoff: dt.datetime) -> ColumnElement[bool]:
    """The jobs ``remove_expired_jobs`` may delete, as a condition on ``jobs``."""
    dependent = aliased(_jobs, name="dependent")
    newer = aliased(_jobs, name="newer")
    waited_on = exists().where(
        dependent.c.depends_on_id == _jobs.c.id, dependent.c.finished_at.is_(None)
    )
    superseded = exists().where(
        newer.c.performance_id == _jobs.c.performance_id,
        newer.c.kind == _jobs.c.kind,
        or_(
            newer.c.created_at > _jobs.c.created_at,
            and_(newer.c.created_at == _jobs.c.created_at, newer.c.id > _jobs.c.id),
        ),
    )
    return and_(
        _jobs.c.finished_at.is_not(None),
        _jobs.c.finished_at < cutoff,
        ~waited_on,
        or_(_jobs.c.performance_id.is_(None), superseded),
    )


async def remove_expired_jobs(
    engine: AsyncEngine,
    *,
    now: dt.datetime,
    keep_for: dt.timedelta = JOB_RETENTION,
    batch: int = BATCH,
) -> int:
    """Delete the jobs that finished more than ``keep_for`` before ``now``; return how many.

    Their log goes with them. See the module docstring for the jobs that stay.
    """
    if now.tzinfo is None:
        raise ValueError("now must be an aware datetime")
    if batch < 1:
        raise ValueError("batch must be at least 1")
    cutoff = now - keep_for
    removed = 0
    while True:
        async with engine.connect() as conn:
            await immediate(conn)
            async with conn.begin():
                # On PostgreSQL the rows are locked, so a job queued meanwhile
                # cannot come to depend on one of them before it goes.
                ids = list(
                    (
                        await conn.execute(
                            select(_jobs.c.id)
                            .where(_expired(cutoff))
                            .order_by(_jobs.c.id)
                            .limit(batch)
                            .with_for_update(skip_locked=True, of=_jobs)
                        )
                    ).scalars()
                )
                if ids:
                    await conn.execute(delete(_logs).where(_logs.c.job_id.in_(ids)))
                    await conn.execute(delete(_jobs).where(_jobs.c.id.in_(ids)))
        removed += len(ids)
        if len(ids) < batch:
            return removed


class JobRetention:
    """Runs ``remove_expired_jobs`` once when started, then every ``every``.

    A failed run is logged and tried again at the next interval; it never
    stops the loop.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        clock: Clock = SYSTEM_CLOCK,
        every: dt.timedelta = RUN_EVERY,
        keep_for: dt.timedelta = JOB_RETENTION,
    ) -> None:
        if every <= dt.timedelta(0):
            raise ValueError("every must be positive")
        self._engine = engine
        self._clock = clock
        self._every = every
        self._keep_for = keep_for
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def run_once(self) -> int:
        """Remove the expired jobs now; return how many went."""
        removed = await remove_expired_jobs(
            self._engine, now=self._clock(), keep_for=self._keep_for
        )
        if removed:
            log.info("Removed %d finished jobs older than %d days.", removed, self._keep_for.days)
        return removed

    async def start(self) -> None:
        """Start the loop in the background. Once only."""
        if self._task is not None:
            raise RuntimeError("job retention has already been started")
        self._task = asyncio.create_task(self._loop(), name="boardtape-job-retention")

    async def stop(self) -> None:
        """Stop the loop, and wait for a run in progress to end."""
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_once()
            except Exception:
                log.exception("Removing expired jobs failed; trying again later.")
            await self._clock.sleep(self._every.total_seconds())
